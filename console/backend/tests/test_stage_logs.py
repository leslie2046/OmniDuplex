import asyncio
import json
from datetime import datetime, timezone

import httpx
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import stage_logs
from app.config import InferenceMonitor, StageControlConnection
from app.inference_runtime import MonitorView, Snapshot
from app.models import Audit
from tests.test_access import setup, signin

ROOT=stage_logs.ROOT
PRIVATE="diagnostic fixture not stored in audit"


def test_admin_log_preview(setup,monkeypatch):
    setup.inference_monitors={"host-a":InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48)}
    setup.stage_controls={"host-a":StageControlConnection(
        endpoint="https://control.internal/v1/control",token="c"*48)}
    now=datetime.now(timezone.utc)
    snapshot=Snapshot.model_validate_json(json.dumps(dict(version=1,profile="cascade_judge_9b",sampled_at=now.isoformat(),
        docker_status="ok",gpu_status="unavailable",gpus=[],
        stages=[dict(service=name,replicas=[dict(id="a"*12,state="exited",health=None,
            restarts=0,started_at=now.isoformat())] if name=="asr" else [])
            for name in ("head","asr","judge","llm","talker","code2wav")])))
    async def probe(*args):
        return MonitorView(id="host-a",service="cascade",profile="cascade_judge_9b",status="ok",snapshot=snapshot)
    monkeypatch.setattr(stage_logs,"probe",probe)
    engine=create_engine(setup.database_url.get_secret_value())
    calls=[]
    async def fetch(connection,value,client):
        calls.append(value)
        with Session(engine) as db:
            assert db.scalar(select(Audit).where(Audit.action=="inference.stage_logs.request").limit(1))
        return stage_logs.LogPreview(version=1,service=value.service,replica=value.replica,
            lines=[PRIVATE],truncated=False,sampled_at=datetime.now(timezone.utc))
    monkeypatch.setattr(stage_logs,"fetch_logs",fetch)
    admin,member=signin(setup,"owner"),signin(setup,"member")
    body=dict(monitor_id="host-a",service="asr",replica="a"*12,lines=50)
    try:
        assert admin.get(ROOT+"/targets").json()==[]
        assert admin.post(ROOT,json=body).status_code==409
        setup.stage_controls["host-a"].allow_logs=True
        assert admin.get(ROOT+"/targets").json()==["host-a"]
        assert member.get(ROOT+"/targets").status_code==403
        assert member.post(ROOT,json=body).status_code==403
        assert admin.post(ROOT,json=body,headers={"x-csrf-token":"bad"}).status_code==403
        assert admin.post(ROOT,json={**body,"lines":1000}).status_code==422
        assert admin.post(ROOT,json={**body,"endpoint":"https://other.invalid"}).status_code==422
        assert admin.post(ROOT,json={**body,"replica":"b"*12}).status_code==409
        assert calls==[]
        response=admin.post(ROOT,json=body)
        assert response.status_code==200,response.text
        assert response.headers["cache-control"]=="no-store"
        assert response.json()["lines"]==[PRIVATE]
        assert len(calls)==1
        with Session(engine) as db:
            records=list(db.scalars(select(Audit).where(Audit.action.like("inference.stage_logs.%"))))
            assert len(records)==4
            assert all(PRIVATE not in row.after and "c"*48 not in row.after
                       and "control.internal" not in row.after for row in records)
    finally:
        engine.dispose()


def test_remote_log_validation_and_limits():
    connection=StageControlConnection(endpoint="https://control.internal/v1/control",token="c"*48,allow_logs=True)
    request=stage_logs.LogRequest(monitor_id="host-a",service="asr",replica="a"*12,lines=50)
    base=dict(version=1,service="asr",replica="a"*12,lines=["safe"],truncated=False,
              sampled_at=datetime.now(timezone.utc).isoformat())
    async def check():
        for status,body,valid in [(200,base,True),(200,{**base,"replica":"b"*12},False),
                (200,{**base,"lines":["x"]*51},False),(200,{**base,"lines":["x"*2049]},False),
                (200,{**base,"lines":["\x1b[31m"]},False),(302,base,False),
                (200,{**base,"lines":["x"*stage_logs.MAX_RESPONSE_BYTES]},False)]:
            def handle(req):
                assert str(req.url)=="https://control.internal/v1/control/logs/asr/"+("a"*12)+"/50"
                assert req.headers["authorization"]=="Bearer "+"c"*48
                return httpx.Response(status,json=body,headers={"Location":"https://other.invalid"})
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle),follow_redirects=False,trust_env=False) as client:
                result=await stage_logs.fetch_logs(connection,request,client)
                assert (result is not None)==valid
    asyncio.run(check())
