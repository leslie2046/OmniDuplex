import asyncio
import json
from datetime import timedelta
from http.server import HTTPServer
from threading import Thread
from types import SimpleNamespace

from sqlalchemy import create_engine,select,func
from sqlalchemy.orm import Session

from app.access import now
from app.config import InferenceMonitor
from app.gpu_history import collect_once,digest,history,minute,monitor_ref,persist,RETENTION_DAYS
from app.inference_runtime import Snapshot,MonitorView
from app.models import GpuHistorySample
from tests.test_access import setup,signin
from tests.test_monitor_agent import agent,sample,TOKEN,PROFILE

A="a"*64
B="b"*64

def config(endpoint="https://monitor.internal/v1/monitor/snapshot",token=TOKEN,allow_http=False):
    return InferenceMonitor(service="cascade-api",profile=PROFILE,endpoint=endpoint,token=token,allow_http=allow_http)


def view(stamp, *, used=25000, ref=A, status="ok", index=0):
    raw={"version":1,"profile":PROFILE,"sampled_at":stamp.isoformat(),"docker_status":"unavailable",
         "gpu_status":"ok","stages":[],"gpus":[{"index":index,"device_ref":ref,"name":"NVIDIA L20",
         "memory_total_mib":46068,"memory_used_mib":used,"utilization_percent":72,
         "temperature_c":None,"power_w":103.5}]}
    return MonitorView(id="host-a",service="cascade-api",profile=PROFILE,status=status,
        snapshot=Snapshot.model_validate_json(json.dumps(raw)) if status=="ok" else None)


def test_history_dedup_retention_and_scope(setup):
    setup.inference_monitors={"host-a":config()}
    engine=create_engine(setup.database_url.get_secret_value())
    admin,member=signin(setup,"owner"),signin(setup,"member")
    try:
        # All fixture observations share a past minute independent of CI timing.
        stamp=minute(now())-timedelta(minutes=1)+timedelta(seconds=10)
        ref=monitor_ref("host-a",setup.inference_monitors["host-a"])
        def save(v):
            return persist(engine,setup,[("host-a",ref,v)])
        assert save(view(stamp))[0]==1
        assert save(view(stamp))[0]==0
        assert save(view(stamp-timedelta(seconds=1),used=1))[0]==0
        assert save(view(stamp+timedelta(seconds=5),used=30000,index=1))[0]==1
        assert save(view(now(),status="unreachable"))[0]==0
        assert save(view(now(),ref=None))[0]==0
        assert save(view(now()-timedelta(minutes=3)))[0]==0
        with Session(engine) as db,db.begin():
            row=db.scalar(select(GpuHistorySample))
            assert row.gpus[A]["memory_used_mib"]==30000
            devices=dict(row.gpus)
            for issuer,mref,bucket in [
                (digest(setup.oidc_issuer),ref,minute(now())-timedelta(days=8)),
                (digest("foreign"),ref,minute(now())-timedelta(minutes=3)),
                (digest(setup.oidc_issuer),digest("different-host"),minute(now())-timedelta(minutes=3))]:
                db.add(GpuHistorySample(issuer_ref=issuer,monitor_ref=mref,bucket=bucket,
                       sampled_at=bucket,gpus=devices))
        assert persist(engine,setup,[])==(0,1)
        path="/api/admin/inference/gpu-history"
        params={"monitor_id":"host-a","hours":1}
        response=admin.get(path,params=params)
        assert response.is_success,response.text
        data=response.json()
        assert data["retention_days"]==RETENTION_DAYS and data["selected_device_ref"]==A
        assert len(data["points"])==1 and data["points"][0]["memory_used_mib"]==30000
        assert data["points"][0]["index"]==1 and data["points"][0]["temperature_c"] is None
        assert TOKEN not in response.text and "monitor.internal" not in response.text
        assert member.get(path,params=params).status_code==403
        assert admin.get(path,params={**params,"monitor_id":"unknown"}).status_code==404
        assert admin.get(path,params={**params,"device_ref":B}).status_code==404
        assert admin.get(path,params={**params,"hours":2}).status_code==422
        assert admin.get(path,params={**params,"device_ref":"bad"}).status_code==422
        # Token rotation keeps history; reusing a slot for another host does not.
        setup.inference_monitors["host-a"]=config(token="b"*32)
        assert len(admin.get(path,params=params).json()["points"])==1
        setup.inference_monitors["host-a"]=config(endpoint="https://other.internal/v1/monitor/snapshot")
        assert admin.get(path,params=params).json()["points"]==[]
        setup.inference_monitors["host-a"]=config()
        setup.gpu_history_enabled=False
        assert save(view(now(),ref=B))[0]==0
        data=admin.get(path,params=params).json()
        assert not data["enabled"] and len(data["points"])==1
    finally:
        engine.dispose()


def test_seven_day_sampling_uses_last_real_sample_in_each_slot(setup):
    setup.inference_monitors={"host-a":config()}
    engine=create_engine(setup.database_url.get_secret_value())
    try:
        ref=monitor_ref("host-a",setup.inference_monitors["host-a"])
        base=minute(now())-timedelta(hours=2)
        base=base.replace(minute=base.minute//5*5)
        with Session(engine) as db,db.begin():
            for offset,used in [(0,100),(1,200),(4,300),(10,500)]:
                stamp=base+timedelta(minutes=offset)
                db.add(GpuHistorySample(issuer_ref=digest(setup.oidc_issuer),monitor_ref=ref,
                    bucket=stamp,sampled_at=stamp,gpus={A:view(stamp,used=used).snapshot.gpus[0].model_dump(mode="json")}))
        with Session(engine) as db:
            data=history(db,setup,setup.oidc_issuer,"host-a",168)
            assert data.step_minutes==5
            assert [p.memory_used_mib for p in data.points]==[300,500]
            assert data.points[1].bucket-data.points[0].bucket==timedelta(minutes=6)
    finally:
        engine.dispose()


def test_background_collection_real_private_http_without_browser_or_otel(setup,monkeypatch):
    monkeypatch.setenv("OMNI_OTEL_ENABLED","0")
    snap=sample()
    sampler=SimpleNamespace(payload=json.dumps(snap).encode())
    server=HTTPServer(("127.0.0.1",0),agent.handler_for(sampler,TOKEN))
    thread=Thread(target=server.serve_forever,daemon=True)
    thread.start()
    setup.inference_monitors={"host-a":config(f"http://127.0.0.1:{server.server_port}"+agent.ENDPOINT,allow_http=True)}
    engine=create_engine(setup.database_url.get_secret_value())
    try:
        assert asyncio.run(collect_once(engine,setup))[0]==1
        assert asyncio.run(collect_once(engine,setup))[0]==0
        with Session(engine) as db:
            assert db.scalar(select(func.count(GpuHistorySample.bucket)))==1
            assert len(db.scalar(select(GpuHistorySample)).gpus)==2
        sampler.payload=b"{}"
        assert asyncio.run(collect_once(engine,setup))[0]==0
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
        engine.dispose()


def test_history_exposes_replaced_devices_without_changing_default(setup):
    setup.inference_monitors={"host-a":config()}
    engine=create_engine(setup.database_url.get_secret_value())
    try:
        ref=monitor_ref("host-a",setup.inference_monitors["host-a"])
        base=minute(now())-timedelta(minutes=10)
        with Session(engine) as db,db.begin():
            for offset,device in [(0,B),(1,A)]:
                stamp=base+timedelta(minutes=offset)
                gpu=view(stamp,ref=device).snapshot.gpus[0]
                db.add(GpuHistorySample(issuer_ref=digest(setup.oidc_issuer),monitor_ref=ref,
                    bucket=stamp,sampled_at=stamp,gpus={device:gpu.model_dump(mode="json")}))
        with Session(engine) as db:
            data=history(db,setup,setup.oidc_issuer,"host-a",1)
            assert data.selected_device_ref==A
            assert [d.device_ref for d in data.devices]==[A,B]
            old=history(db,setup,setup.oidc_issuer,"host-a",1,B)
            assert old.selected_device_ref==B and len(old.points)==1
            assert old.points[0].bucket==base
    finally:
        engine.dispose()
