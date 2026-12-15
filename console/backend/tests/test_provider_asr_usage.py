import asyncio
import base64
import hashlib
import hmac
import json
import struct
from datetime import timedelta

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import provider_probes as probes
from app.access import now
from app.api_binding import Binding
from app.asr_probe_client import DOMAIN, PATH, run_asr_probe
from app.models import Audit, ProviderAsrSample, ProviderModelProbe, RealtimeResponse, RealtimeSession, User
from app.performance import ASR_OBSERVATION_EVENT, Collector, persist
from tests.test_access import change, profile, setup, signin
from tests.test_api_asr_binding import asr_settings
from tests.test_managed_api_routes import descriptor, SIGNING

AUDIO = base64.b64encode(struct.pack("<h",1000)*4000).decode()
EXPECTED = "fixture private reference"
ROOT = "/api/admin/providers"


def observation(attempt, status, duration=None, item="input-private"):
    return {"type":ASR_OBSERVATION_EVENT,"event":{"type":"omniduplex.api_asr.observed",
        "attempt_id":attempt,"status":status,"total_ms":duration,"input_item_id":item,
        "audio":"private audio","transcript":"private transcript"}}


def test_collector_asr_without_response_and_invalid_observations():
    output=[]
    c=Collector("session",output.append,provider_asr=True)
    for status, duration in (("unknown",None),("succeeded",250),("failed",120),("empty",90),("cancelled",12)):
        c.observe(observation("a"*32,status,duration))
    assert [row["status"] for _,row in output]==["unknown","succeeded","failed","empty","cancelled"]
    assert len({row["id"] for _,row in output})==1
    assert all(row["input_ref"]==c.ref("input","input-private") for _,row in output)
    assert "private" not in repr(output)
    for bad in (observation("x","failed",12),observation("b"*32,"invalid",12),
                observation("b"*32,"unknown",12),observation("b"*32,"failed",True),
                observation("b"*32,"failed",60001)):
        c.observe(bad)
    assert len(output)==5
    Collector("local",output.append).observe(observation("a"*32,"succeeded",1))
    assert len(output)==5


def test_asr_usage_scope_deduplication_and_no_response_trace(setup):
    admin,member=signin(setup,"owner"),signin(setup,"member")
    assert change(admin,profile(member),"approve").is_success
    result=admin.post(ROOT,json={"name":"vllm","base_url":"http://router/v1","api_key":"fixture"})
    assert result.is_success,result.text
    pid=result.json()["id"]
    path=ROOT+"/"+pid+"/asr-usage"
    engine=create_engine(setup.database_url.get_secret_value())
    stamp=now()
    uid,owner=profile(member)["id"],profile(admin)["id"]
    try:
        with Session(engine) as db,db.begin():
            foreign=User(issuer="https://foreign.example/",subject="foreign",name="Foreign",status="active")
            db.add(foreign)
            db.flush()
            for sid,user,model,upstream,app,ended in (
                ("s1",uid,"asr1","first","app1",stamp),("s2",uid,"asr1","renamed","app2",None),
                ("s3",owner,"asr2","second","app3",stamp),("foreign",foreign.id,"asr1","first","app1",stamp)):
                db.add(RealtimeSession(id=sid,user_id=user,app_id=app,app_version=1,source="browser",
                    started_at=stamp-timedelta(seconds=1),ended_at=ended,model="cascade-api",
                    asr_provider_id=pid,asr_provider_model_id=model,asr_upstream_model=upstream))
        def write(sid,idx,status,duration=None,item=None,at=stamp):
            sample={"id":f"{idx:064x}","session_id":sid,"observed_at":at,
                    "input_ref":item,"status":status,"total_ms":duration}
            batch=[("provider_asr",sample)]
            persist(engine,sid,batch)
            persist(engine,sid,batch)
        link="a"*64
        with Session(engine) as db,db.begin():
            db.add(RealtimeResponse(id="b"*64,session_id="s1",input_ref=link,origin="asr",
                started_at=stamp,ended_at=stamp,status="completed",stages={}))
        write("s1",1,"unknown",item=link)
        write("s1",1,"succeeded",100,item=link)
        write("s1",1,"failed",100,item=link) # terminal immutable
        write("s1",2,"empty",200,item="c"*64)
        write("s1",3,"failed",150,item="d"*64)
        write("s1",4,"cancelled",50,item="e"*64)
        write("s1",5,"unknown",item=None)
        write("s2",6,"succeeded",300,item="f"*64)
        write("s3",7,"succeeded",None)
        write("s3",8,"failed",10,at=stamp-timedelta(days=1))
        write("foreign",9,"succeeded",900)
        assert member.get(path).status_code==403
        assert admin.get(ROOT+"/unknown/asr-usage").status_code==404
        response=admin.get(path)
        assert response.is_success,response.text
        data=response.json()
        assert (data["observed_requests"],data["succeeded_requests"],data["empty_requests"],
                data["failed_requests"],data["cancelled_requests"],data["unknown_requests"])==(7,3,1,1,1,1)
        assert data["measured_successes"]==2 and data["average_success_ms"]==200
        assert data["ended_without_response_trace"]==3
        assert {(m["model_id"],m["upstream_model"]) for m in data["models"]}=={
            ("asr1","first"),("asr1","renamed"),("asr2","second")}
        filtered=admin.get(path,params={"model_id":"asr1","app_id":"app1"}).json()
        assert filtered["observed_requests"]==5 and filtered["average_success_ms"]==100
        empty=admin.get(path,params={"app_id":"absent"}).json()
        assert empty["observed_requests"]==0 and empty["average_success_ms"] is None
        endpoint="/api/me/sessions/s1/asr-calls"
        result=member.get(endpoint)
        assert result.is_success,result.text
        data=result.json()
        assert data["asr_model"]=="first" and data["total"]==5
        items={row["id"]:row for row in data["items"]}
        assert items[f"{1:064x}"]["status"]=="succeeded" and items[f"{1:064x}"]["response_trace_observed"] is True
        assert items[f"{2:064x}"]["response_trace_observed"] is False
        assert items[f"{5:064x}"]["response_trace_observed"] is None
        assert member.get("/api/me/sessions/s3/asr-calls").status_code==404
        assert admin.get("/api/me/sessions/foreign/asr-calls").status_code==404
        with Session(engine) as db,db.begin():
            db.delete(db.get(RealtimeSession,"s1"))
        assert admin.get(path).json()["observed_requests"]==2
        with Session(engine) as db:
            assert db.scalar(select(ProviderAsrSample.id).where(ProviderAsrSample.session_id=="s1")) is None
    finally:
        engine.dispose()


def test_asr_probe_client_signs_exact_body_and_only_contacts_head():
    binding=Binding("pm_asr","pv_test",1,1,"asr","ASR","vLLM",
                    "wss://head.internal:8090/v1/realtime","asr:pm_asr","oda_"+"a"*60)
    def upstream(request):
        assert str(request.url)=="https://head.internal:8090"+PATH
        token=request.headers["x-omniduplex-asr-proof"]
        assert descriptor(token)["route"]==binding.worker_route
        assert hmac.compare_digest(request.headers["x-omniduplex-asr-signature"],
            hmac.new(SIGNING.encode(),DOMAIN+token.encode()+b"\0"+request.content,hashlib.sha256).hexdigest())
        assert json.loads(request.content)=={"audio_pcm16":AUDIO,"expected_text":EXPECTED}
        return httpx.Response(200,json={"code":"ok","total_ms":120})
    assert asyncio.run(run_asr_probe(binding,SIGNING,AUDIO,EXPECTED,transport=httpx.MockTransport(upstream)))==("ok",120)
    for response in (httpx.Response(302,headers={"Location":"https://wrong"}),
                     httpx.Response(200,json={"code":"ok","total_ms":True}),
                     httpx.Response(200,json={"code":EXPECTED,"total_ms":123})):
        code,ms=asyncio.run(run_asr_probe(binding,SIGNING,AUDIO,EXPECTED,
                                        transport=httpx.MockTransport(lambda _:response)))
        assert code!="ok" and EXPECTED not in code and ms is None


def test_asr_probe_admin_guard_history_and_stale_binding(setup,monkeypatch):
    cfg=asr_settings(setup,"ws://api-head:8090/v1/realtime")
    admin,member=signin(cfg,"owner"),signin(cfg,"member")
    assert change(admin,profile(member),"approve").is_success
    result=admin.post(ROOT,json={"name":"vllm","base_url":"http://router/v1","api_key":"fixture"})
    assert result.is_success,result.text
    p=result.json()
    model_path=ROOT+"/"+p["id"]+"/models"
    result=admin.post(model_path,json={"model_id":"asr","kind":"asr"})
    assert result.is_success,result.text
    model=result.json()
    path=model_path+"/"+model["id"]+"/probes"
    calls=[]
    async def run(binding,key,audio,expected):
        assert binding.id==model["id"] and binding.connection_ref.startswith("asr:")
        assert audio==AUDIO and expected==EXPECTED
        calls.append(binding)
        return "ok",123
    monkeypatch.setattr(probes,"run_asr_probe",run)
    body={"id":"a"*32,"mode":"asr","confirm":True,"audio_pcm16":AUDIO,"expected_text":EXPECTED}
    assert member.post(path,json=body).status_code==403
    for invalid in ({"audio_pcm16":"AAAA"},{"expected_text":"!!!"},{"mode":"text"},{"confirm":False}):
        result=admin.post(path,json={**body,**invalid})
        assert result.status_code==422 and EXPECTED not in result.text
    assert admin.post(path,json=body).json()["detail"]=="maintenance_draining"
    assert admin.patch("/api/admin/inference/maintenance/cascade-api",
                       json={"paused":True,"version":0,"confirm":True}).is_success
    result=admin.post(path,json=body)
    assert result.is_success,result.text
    row=result.json()
    assert row["state"]=="passed" and row["total_ms"]==123 and row["first_output_ms"] is None
    assert EXPECTED not in result.text and AUDIO not in result.text
    assert admin.post(path,json=body).json()==row and len(calls)==1
    assert admin.get(path).json()==[row]
    engine=create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db:
            assert EXPECTED not in repr(db.scalar(select(ProviderModelProbe)))
            records=db.scalars(select(Audit).where(Audit.action.like("provider.model.probe.%"))).all()
            assert len(records)==2 and all(EXPECTED not in x.after and AUDIO not in x.after for x in records)
    finally:
        engine.dispose()
    response=admin.patch(model_path+"/"+model["id"],json={"model_id":"asr-renamed","kind":"asr","version":model["version"]})
    assert response.is_success,response.text
    assert admin.get(path).json()[0]["state"]=="stale"
