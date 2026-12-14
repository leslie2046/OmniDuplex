"""Durable rolling jobs, real PostgreSQL; fixed remote calls are mocked."""
import json
from datetime import datetime,timedelta,timezone

import pytest
from sqlalchemy import create_engine,select,text
from sqlalchemy.orm import Session

from app import native_probes,rolling,stage_operations
from app.config import StageControlConnection
from app.gateway_routing import persist_samples,sample_time
from app.inference_runtime import MonitorView,Snapshot
from app.models import Audit,RollingJob,StageOperation,RealtimeSession
from app.route_identity import route_paused
from tests.test_access import setup,signin
from tests.test_gateway_routing import configure,healthy_samples


@pytest.mark.parametrize("case",["success","failed_probe","stop","config_changed","drain_timeout"])
def test_rolling_job(setup,monkeypatch,case):
    endpoints={"a":"ws://a.internal:8090/v1/realtime","b":"ws://b.internal:8090/v1/realtime"}
    configure(setup,endpoints)
    setup.stage_controls={name:StageControlConnection(
        endpoint=f"https://control-{name}.internal/v1/control",token="c"*48)
        for name in endpoints}
    setup.validate_urls()
    engine=create_engine(setup.database_url.get_secret_value())
    calls=[]
    probes=[]
    async def observe(name,monitor,client):
        stamp=datetime.now(timezone.utc)
        snapshot=Snapshot.model_validate_json(json.dumps(dict(version=1,profile="aura",
            sampled_at=stamp.isoformat(),docker_status="ok",gpu_status="unavailable",gpus=[],
            stages=[dict(service=stage,replicas=[dict(id="a"*12,state="running",health=None,
                restarts=0,started_at=(stamp-timedelta(minutes=2)).isoformat())] if stage=="asr" else [])
                for stage in ("head","asr","llm","talker","code2wav")])))
        return MonitorView(id=name,service="aura",profile="aura",status="ok",snapshot=snapshot)
    async def remote(connection,method,path,body=None):
        calls.append((method,connection.endpoint))
        with Session(engine) as db:
            job=db.scalar(select(RollingJob))
            op=db.get(StageOperation,(job.issuer_ref,job.operation_id))
            assert op is not None and job.state=="restarting"
            assert route_paused(db,setup,endpoints[op.monitor_id])
            if method=="POST":
                # Simulate lost response; only GET reconciliation is permitted.
                return None
            return stage_operations.AgentResult(id=op.id,service=op.service,replica=op.replica,
                state="service_routable",code=None,created_at=op.created_at,
                updated_at=datetime.now(timezone.utc),readiness_verified=True)
    async def generate(endpoint,model,mode):
        probes.append(endpoint)
        assert mode=="text_audio"
        with Session(engine) as db:
            assert db.scalar(select(RollingJob)).state=="probing"
            assert route_paused(db,setup,endpoint)
        return native_probes.Result("missing_audio" if case=="failed_probe" else "ok",10,20,30)
    monkeypatch.setattr(rolling,"probe",observe)
    monkeypatch.setattr(stage_operations,"remote",remote)
    monkeypatch.setattr(rolling,"remote",remote)
    monkeypatch.setattr(native_probes,"generate",generate)
    admin=signin(setup,"owner")
    member=signin(setup,"member")
    body=dict(id="1"*32,service="aura",stage="asr",confirm=True)
    root=rolling.ROOT
    maintenance="/api/admin/inference/maintenance/instances/a"
    def current():
        rows=admin.get(root).json()
        return rows[0]
    def gates():
        with Session(engine) as db:
            return [route_paused(db,setup,endpoint) for endpoint in endpoints.values()]
    def tick():
        stamp=sample_time(engine)
        persist_samples(engine,setup,stamp,dict.fromkeys(endpoints.values(),True))
        rolling.tick(engine,setup)
    try:
        assert member.get(root).status_code==403
        assert member.post(root,json=body).status_code==403
        assert admin.post(root,json=body,headers={"x-csrf-token":"bad"}).status_code==403
        assert admin.post(root,json=body).json()["detail"]=="rolling_all_healthy_required"
        healthy_samples(engine,setup,endpoints.values())
        assert admin.get(root+"/targets").json()==[dict(service="aura",monitors=["a","b"],stages=["asr","llm","talker","code2wav"],release_image=None,release_ref=None)]
        created=admin.post(root,json=body)
        assert created.status_code==202,created.text
        assert created.json()["state"]=="queued"
        assert admin.post(root,json=body).json()==created.json()
        assert admin.post(root,json={**body,"id":"2"*32}).json()["detail"]=="rolling_in_progress"
        assert admin.patch(maintenance,json={"paused":True,"version":0,"confirm":True}).json()["detail"]=="rolling_in_progress"
        # A second API replica cannot run a tick while the advisory lock is held.
        with engine.connect() as conn:
            conn.execute(text("SELECT pg_advisory_lock(:key)"),{"key":rolling.WORKER_LOCK})
            conn.commit()
            tick()
            assert current()["state"]=="queued"
            conn.execute(text("SELECT pg_advisory_unlock(:key)"),{"key":rolling.WORKER_LOCK})
            conn.commit()
        tick()
        assert current()["state"]=="draining" and gates()==[True,False]
        if case=="drain_timeout":
            with Session(engine) as db,db.begin():
                job=db.scalar(select(RollingJob))
                db.add(RealtimeSession(id="ses_drain",user_id=job.actor_id,app_id="test",
                    app_version=1,source="browser",model="aura",
                    lease_until=datetime.now(timezone.utc)+timedelta(minutes=5)))
                job.deadline=sample_time(engine)-timedelta(seconds=1)
            tick()
            assert current()["code"]=="draining_timeout"
            assert gates()==[True,False] and calls==[]
            return
        if case=="config_changed":
            setup.stage_controls["a"]=setup.stage_controls["a"].model_copy(
                update={"endpoint":"https://replacement.internal/v1/control"})
            tick()
            assert current()["code"]=="configuration_changed"
            assert gates()==[True,False] and calls==[]
            return
        tick()
        assert current()["state"]=="restarting"
        assert [method for method,_ in calls]==["POST"]
        if case=="stop":
            result=admin.post(root+"/"+body["id"]+"/stop",json={"confirm":True})
            assert result.status_code==200 and result.json()["stop_requested"]
            tick()
            assert current()["state"]=="stopped" and gates()==[True,False]
            # The unresolved child operation still protects the instance.
            assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).json()["detail"]=="maintenance_operation_unresolved"
            assert len(calls)==1
            return
        # Fresh worker ticks reconcile the previously committed POST by GET.
        for _ in range(30):
            tick()
            job=current()
            if job["state"] in ("failed","completed","stopped"):
                break
            assert sum(gates())<=1
        if case=="failed_probe":
            assert current()["state"]=="failed"
            assert current()["code"]=="generation_probe_failed"
            assert gates()==[True,False]
            assert probes==[endpoints["a"]]
            assert [method for method,_ in calls]==["POST","GET"]
        else:
            assert current()["state"]=="completed"
            assert current()["cursor"]==2 and gates()==[False,False]
            assert probes==list(endpoints.values())
            assert [method for method,_ in calls]==["POST","GET","POST","GET"]
        before=len(calls)
        tick()
        assert len(calls)==before
        with Session(engine) as db:
            assert db.scalar(select(Audit).where(Audit.action=="inference.rolling.request").limit(1))
    finally:
        engine.dispose()
