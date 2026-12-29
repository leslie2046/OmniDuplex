"""Durable rolling jobs, real PostgreSQL; fixed remote calls are mocked."""
import json
from datetime import datetime,timedelta,timezone

import pytest
from sqlalchemy import create_engine,select,text
from sqlalchemy.orm import Session

from app import native_probes,rolling,stage_operations
from app.release_control import ReleaseStatus,release_ref
from app.config import StageControlConnection
from app.gateway_routing import persist_samples,sample_time
from app.inference_runtime import MonitorView,Snapshot
from app.models import Audit,RollingJob,StageOperation,RealtimeSession
from app.route_identity import route_paused
from tests.test_access import setup,signin
from tests.test_gateway_routing import configure,healthy_samples


@pytest.mark.parametrize("case",["success","failed_probe","stop","config_changed","drain_timeout","release_success","release_unprepared","release_drift","release_wrong_image","release_head_mismatch"])
def test_rolling_job(setup,monkeypatch,case):
    endpoints={"a":"ws://a.internal:8090/v1/realtime","b":"ws://b.internal:8090/v1/realtime"}
    configure(setup,endpoints)
    setup.stage_controls={name:StageControlConnection(
        endpoint=f"https://control-{name}.internal/v1/control",token="c"*48)
        for name in endpoints}
    is_release=case.startswith("release_")
    release_image="registry.internal/omniduplex@sha256:"+"1"*64
    approved=release_ref(release_image)
    if is_release:
        setup.stage_controls={name:connection.model_copy(update={"allow_release":True}) for name,connection in setup.stage_controls.items()}
        setup.rolling_releases={"cascade":release_image}
    setup.validate_urls()
    engine=create_engine(setup.database_url.get_secret_value())
    calls=[]
    probes=[]
    started=datetime.now(timezone.utc)-timedelta(minutes=2)
    installed={name:False for name in endpoints}
    upgraded_at={}
    async def status(connection):
        # Remote read must not block another transaction's gateway admission.
        with Session(engine) as db:
            assert db.scalar(text("SELECT pg_try_advisory_xact_lock(704332109)"))
        name=next(n for n,c in setup.stage_controls.items() if c.endpoint==connection.endpoint)
        if case=='release_unprepared' and name=='b':
            return None
        ref=approved
        if case=='release_drift' and name=='b' and installed['a']:
            ref='2'*64
        return ReleaseStatus(version=1,profile='cascade_judge_9b',release_ref=ref,image_id='sha256:'+'3'*64,
            replica='b'*12 if installed[name] else 'a'*12,
            started_at=upgraded_at.get(name,started),installed=installed[name] and case!='release_wrong_image')
    async def observe(name,monitor,client):
        stamp=datetime.now(timezone.utc)
        snapshot=Snapshot.model_validate_json(json.dumps(dict(version=1,profile="cascade_judge_9b",
            sampled_at=stamp.isoformat(),docker_status="ok",gpu_status="unavailable",gpus=[],
            stages=[dict(service=stage,replicas=[dict(id=("c"*12 if case=="release_head_mismatch" else "b"*12) if installed[name] else "a"*12,
                state="running",health=None,restarts=0,started_at=upgraded_at.get(name,started).isoformat())] if stage==("head" if is_release else "asr") else [])
                for stage in ("head","asr","judge","llm","talker","code2wav")])))
        return MonitorView(id=name,service="cascade",profile="cascade_judge_9b",status="ok",snapshot=snapshot)
    async def remote(connection,method,path,body=None):
        calls.append((method,connection.endpoint))
        with Session(engine) as db:
            job=db.scalar(select(RollingJob))
            op=db.get(StageOperation,(job.issuer_ref,job.operation_id))
            assert op is not None and job.state=="restarting"
            assert route_paused(db,setup,endpoints[op.monitor_id])
            if method=="POST":
                if is_release:
                    assert path=="/upgrade" and body["service"]=="release" and body["release_ref"]==approved
                    installed[op.monitor_id]=True
                    upgraded_at[op.monitor_id]=datetime.now(timezone.utc)
                else:
                    assert path=="/restart"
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
    monkeypatch.setattr(rolling,"release_status",status)
    monkeypatch.setattr(stage_operations,"remote",remote)
    monkeypatch.setattr(rolling,"remote",remote)
    monkeypatch.setattr(native_probes,"generate",generate)
    admin=signin(setup,"owner")
    member=signin(setup,"member")
    body=dict(id="1"*32,service="cascade",stage="release" if is_release else "asr",confirm=True)
    if is_release:
        body["expected_release_ref"]=approved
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
        assert admin.get(root+"/targets").json()==[dict(service="cascade",monitors=["a","b"],stages=["asr","judge","llm","talker","code2wav"]+(["release"] if is_release else []),release_image=release_image if is_release else None,release_ref=approved if is_release else None)]
        if is_release:
            assert admin.post(root,json={**body,"expected_release_ref":"0"*64}).json()["detail"]=="release_identity_changed"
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
        if case=="release_unprepared":
            assert current()["state"]=="failed" and current()["code"]=="release_not_prepared"
            assert gates()==[False,False] and calls==[]
            return
        assert current()["state"]=="draining" and gates()==[True,False]
        if case=="drain_timeout":
            with Session(engine) as db,db.begin():
                job=db.scalar(select(RollingJob))
                db.add(RealtimeSession(id="ses_drain",user_id=job.actor_id,app_id="test",
                    app_version=1,source="browser",model="cascade",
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
        if case in ("release_wrong_image","release_head_mismatch"):
            assert current()["state"]=="failed" and current()["code"]=="release_verification_failed"
            assert gates()==[True,False] and probes==[]
        elif case=="release_drift":
            assert current()["state"]=="failed" and current()["code"]=="release_not_prepared"
            assert gates()==[False,False] and probes==[endpoints["a"]]
            assert [method for method,_ in calls]==["POST","GET"]
        elif case=="failed_probe":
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
