import json
import pytest
from datetime import datetime, timezone, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import stage_operations as operations, native_probes as probes
from app.gateway_routing import persist_samples,sample_time
from app.config import InferenceMonitor, StageControlConnection
from app.inference_runtime import MonitorView, Snapshot
from app.models import Audit, StageOperation, RealtimeSession
from tests.test_access import setup, signin


@pytest.mark.parametrize('scope',['service','instance','pool'])
def test_stage_operations(setup, monkeypatch,scope):
    endpoint='ws://head.internal:8090/v1/realtime'
    if scope in ('instance','pool'):
        setup.aura_upstream=endpoint
    setup.inference_monitors={"host-a":InferenceMonitor(service="aura",profile="aura",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48,
        gateway_upstream=endpoint if scope in ("instance","pool") else None)}
    peer="ws://peer.internal:8090/v1/realtime"
    if scope=="pool":
        setup.inference_monitors["host-b"]=InferenceMonitor(service="aura",profile="aura",
            endpoint="https://peer-monitor.internal/v1/monitor/snapshot",token="m"*48,gateway_upstream=peer)
        setup.gateway_route_pools={"aura":["host-a","host-b"]}
        setup.validate_urls()
    setup.stage_controls={"host-a":StageControlConnection(
        endpoint="https://control.internal/v1/control",token="c"*48)}
    started=datetime.now(timezone.utc)-timedelta(minutes=2)
    raw=dict(version=1,profile="aura",sampled_at=datetime.now(timezone.utc).isoformat(),
        docker_status="ok",gpu_status="unavailable",gpus=[],
        stages=[dict(service=name,replicas=[dict(id="a"*12,state="running",health=None,
            restarts=0,started_at=started.isoformat())] if name=="asr" else [])
            for name in ("head","asr","llm","talker","code2wav")])
    async def probe(*args):
        return MonitorView(id="host-a",service="aura",profile="aura",status="ok",
            snapshot=Snapshot.model_validate_json(json.dumps(raw)))
    monkeypatch.setattr(operations,"probe",probe)
    engine=create_engine(setup.database_url.get_secret_value())
    calls=[]
    phase=["running"]
    async def remote(connection,method,path,body=None):
        calls.append(method)
        with Session(engine) as db:
            row=db.scalar(select(StageOperation))
            assert row is not None
            assert db.scalar(select(Audit).where(Audit.action=="inference.stage_restart.request"))
            if phase[0]=="offline":
                return None
            return operations.AgentResult(id=row.id,service=row.service,replica=row.replica,
                state=phase[0],code=None,created_at=row.created_at,updated_at=datetime.now(timezone.utc),
                readiness_verified=phase[0]=="service_routable")
    monkeypatch.setattr(operations,"remote",remote)
    admin,member=signin(setup,"owner"),signin(setup,"member")
    root=operations.ROOT
    body=dict(id="1"*32,monitor_id="host-a",service="asr",replica="a"*12,
              started_at=started.isoformat(),confirm=True)
    try:
        assert member.get(root).status_code==403
        assert member.post(root,json=body).status_code==403
        assert admin.post(root,json=body,headers={"x-csrf-token":"bad"}).status_code==403
        assert admin.get(root+"/targets").json()==["host-a"]
        assert admin.post(root,json={**body,"confirm":False}).status_code==422
        assert admin.post(root,json={**body,"service":"head"}).status_code==422
        maintenance="/api/admin/inference/maintenance/"+("aura" if scope=="service" else "instances/host-a")
        assert admin.post(root,json=body).json()["detail"]=="maintenance_required"
        assert admin.patch(maintenance,json={"paused":True,"version":0,"confirm":True}).status_code==200
        uid=admin.get("/api/me").json()["user"]["id"]
        with Session(engine) as db, db.begin():
            db.add(RealtimeSession(id="ses_drain",user_id=uid,
                app_id="test",app_version=1,source="browser",model="aura",
                lease_until=datetime.now(timezone.utc)+timedelta(minutes=5)))
        if scope in ("instance","pool"):
            row=admin.get("/api/admin/inference/maintenance/instances/list").json()[0]
            assert row["unknown_sessions"]==1 and row["active_sessions"]==0 and row["state"]=="draining"
        assert admin.post(root,json=body).json()["detail"]=="maintenance_draining"
        with Session(engine) as db, db.begin():
            row=db.get(RealtimeSession,"ses_drain")
            row.ended_at=datetime.now(timezone.utc)
            row.lease_until=None
        if scope=="pool":
            assert admin.post(root,json=body).json()["detail"]=="rolling_peer_required"
            stamp=sample_time(engine)
            persist_samples(engine,setup,stamp-timedelta(seconds=6),{peer:True})
            persist_samples(engine,setup,stamp,{peer:True})
        assert admin.post(root,json={**body,"replica":"b"*12}).status_code==409
        assert calls==[]
        result=admin.post(root,json=body)
        assert result.status_code==202,result.text
        assert result.json()["state"]=="running"
        assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).json()["detail"]=="maintenance_operation_unresolved"
        assert admin.post(root,json=body).status_code==202
        assert admin.post(root,json={**body,"id":"2"*32}).status_code==409
        assert admin.post(root,json={**body,"replica":"b"*12}).status_code==409
        assert calls==["POST"]
        phase[0]="offline"
        assert admin.get(root+"/"+body["id"]).json()["state"]=="running"
        phase[0]="service_routable"
        assert admin.get(root+"/"+body["id"]).json()["readiness_verified"]
        assert admin.get(root+"/"+body["id"]).json()["state"]=="service_routable"
        assert calls==["POST","GET","GET"]
        if scope=="pool":
            resume={"paused":False,"version":1,"confirm":True}
            assert admin.patch(maintenance,json=resume).json()["detail"]=="rolling_health_required"
            stamp=sample_time(engine)
            persist_samples(engine,setup,stamp-timedelta(seconds=6),{endpoint:True})
            persist_samples(engine,setup,stamp,{endpoint:True})
            assert admin.patch(maintenance,json=resume).json()["detail"]=="rolling_probe_required"
            async def generate(*args):
                return probes.Result("ok",12,34,56)
            monkeypatch.setattr(probes,"generate",generate)
            result=admin.post(probes.ROOT+"/host-a",json={"id":"8"*32,"mode":"text_audio","confirm":True})
            assert result.status_code==200,result.text
            assert result.json()["state"]=="passed"
        assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).json()["state"]=="accepting"
        data=admin.get(root)
        assert len(data.json())==1
        assert "control.internal" not in data.text and "c"*48 not in data.text
        with Session(engine) as db:
            assert db.scalar(select(Audit).where(Audit.action=="inference.stage_restart.observe").limit(1))
    finally:
        engine.dispose()


def test_manual_recovery(setup):
    setup.inference_monitors={"host-a":InferenceMonitor(service="aura",profile="aura",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48)}
    setup.stage_controls={"host-a":StageControlConnection(
        endpoint="https://control.internal/v1/control",token="c"*48)}
    admin,member=signin(setup,"owner"),signin(setup,"member")
    uid=admin.get("/api/me").json()["user"]["id"]
    engine=create_engine(setup.database_url.get_secret_value())
    stamp=datetime.now(timezone.utc)-timedelta(minutes=30)
    op_id="9"*32
    root=operations.ROOT+"/"+op_id+"/resolve"
    maintenance="/api/admin/inference/maintenance/aura"
    body=dict(confirm=True,expected_updated_at=stamp.isoformat(),reason="agent_stopped_and_host_verified")
    try:
        with Session(engine) as db,db.begin():
            db.add(StageOperation(issuer_ref=operations.digest(setup.oidc_issuer),id=op_id,
                actor_id=uid,monitor_id="host-a",target_ref=operations.target_ref(setup,"host-a"),
                service="asr",replica="a"*12,started_at=stamp,state="unknown",
                code="agent_interrupted",created_at=stamp,updated_at=stamp))
        assert member.post(root,json=body).status_code==403
        assert admin.post(root,json=body,headers={"x-csrf-token":"bad"}).status_code==403
        assert admin.post(root,json=body).json()["detail"]=="maintenance_required"
        assert admin.patch(maintenance,json={"paused":True,"version":0,"confirm":True}).is_success
        assert admin.post(root,json={**body,"confirm":False}).status_code==422
        assert admin.post(root,json={**body,"expected_updated_at":datetime.now(timezone.utc).isoformat()}).json()["detail"]=="operation_stale"
        with Session(engine) as db,db.begin():
            row=db.get(StageOperation,(operations.digest(setup.oidc_issuer),op_id))
            recent=datetime.now(timezone.utc)
            row.updated_at=recent
        assert admin.post(root,json={**body,"expected_updated_at":recent.isoformat()}).json()["detail"]=="recovery_cooldown"
        with Session(engine) as db,db.begin():
            db.get(StageOperation,(operations.digest(setup.oidc_issuer),op_id)).updated_at=stamp
        response=admin.post(root,json=body)
        assert response.status_code==200,response.text
        assert response.json()["state"]=="manually_resolved"
        assert response.json()["readiness_verified"] is False
        assert admin.post(root,json=body).status_code==200
        assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).is_success
        assert admin.get(operations.ROOT+"/"+op_id).json()["state"]=="manually_resolved"
        with Session(engine) as db:
            records=list(db.scalars(select(Audit).where(Audit.action=="inference.stage_restart.resolve")))
            assert len(records)==1 and records[0].actor_id==uid
            assert records[0].before=="unknown"
    finally:
        engine.dispose()


@pytest.mark.parametrize("scope", ["service", "instance"])
def test_api_asr_worker_restart_requires_maintenance_and_current_healthy_inventory(setup, monkeypatch, scope):
    from app.inference_runtime import PROFILES
    setup.shared_cascade = True
    setup.cascade_managed_upstream = setup.cascade_upstream = "ws://head:8090/v1/realtime"
    setup.inference_monitors={"api":InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48,
        gateway_upstream=setup.cascade_upstream if scope=="instance" else None)}
    setup.stage_controls={"api":StageControlConnection(endpoint="https://control.internal/v1/control",token="c"*48)}
    started=datetime.now(timezone.utc)-timedelta(minutes=1)
    raw=dict(version=1,profile="cascade_judge_9b",sampled_at=datetime.now(timezone.utc).isoformat(),
        docker_status="ok",gpu_status="unavailable",gpus=[],
        stages=[dict(service=name,replicas=[]) for name in PROFILES["cascade_judge_9b"]],
        api_asr_worker=[dict(id="b"*12,state="running",health="healthy",restarts=0,started_at=started.isoformat())])
    async def probe(*args):
        return MonitorView(id="api",service="cascade",profile="cascade_judge_9b",status="ok",
                           snapshot=Snapshot.model_validate_json(json.dumps(raw)))
    calls=[]
    async def remote(connection,method,path,body=None):
        calls.append((method,path,body))
        return operations.AgentResult(id=body["id"],service=body["service"],replica=body["replica"],
            state="service_routable",code=None,created_at=started,updated_at=datetime.now(timezone.utc),
            readiness_verified=True)
    monkeypatch.setattr(operations,"probe",probe)
    monkeypatch.setattr(operations,"remote",remote)
    admin=signin(setup,"owner")
    body=dict(id="e"*32,monitor_id="api",service="asr-api",replica="b"*12,started_at=started.isoformat(),confirm=True)
    assert admin.post(operations.ROOT,json=body).json()["detail"]=="maintenance_required"
    if scope=="service":
        assert admin.patch("/api/admin/inference/maintenance/cascade",
                           json={"paused":True,"version":0,"confirm":True}).is_success
    else:
        assert admin.patch("/api/admin/inference/maintenance/instances/api",
                           json={"paused":True,"version":0,"confirm":True}).is_success
    # An unattributed lease in the consolidated service blocks a shared restart.
    uid=admin.get("/api/me").json()["user"]["id"]
    engine=create_engine(setup.database_url.get_secret_value())
    try:
        for model in ("cascade",):
            with Session(engine) as db, db.begin():
                db.add(RealtimeSession(id="ses_"+model,user_id=uid,app_id="test",
                    app_version=1,source="browser",model=model,
                    lease_until=datetime.now(timezone.utc)+timedelta(minutes=5)))
            if scope=="instance":
                row=admin.get("/api/admin/inference/maintenance/instances/list").json()[0]
                assert row["unknown_sessions"]==1 and row["state"]=="draining"
            assert admin.post(operations.ROOT,json=body).json()["detail"]=="maintenance_draining"
            with Session(engine) as db, db.begin():
                lease=db.get(RealtimeSession,"ses_"+model)
                lease.ended_at=datetime.now(timezone.utc)
                lease.lease_until=None
    finally:
        engine.dispose()
    raw["api_asr_worker"][0]["health"]="unhealthy"
    assert admin.post(operations.ROOT,json=body).json()["detail"]=="stale_target"
    raw["api_asr_worker"][0]["health"]="healthy"
    assert admin.post(operations.ROOT,json={**body,"replica":"a"*12}).json()["detail"]=="stale_target"
    assert not calls
    result=admin.post(operations.ROOT,json=body)
    assert result.status_code==202,result.text
    assert result.json()["service"]=="asr-api" and result.json()["readiness_verified"]
    assert admin.post(operations.ROOT,json=body).json()==result.json()
    assert len(calls)==1 and calls[0][2]["service"]=="asr-api"


def test_capacity_rejection_reconciliation_requires_exact_result(setup, monkeypatch):
    setup.inference_monitors = {"host-a": InferenceMonitor(service="aura", profile="aura",
        endpoint="https://monitor.internal/v1/monitor/snapshot", token="m"*48)}
    setup.stage_controls = {"host-a": StageControlConnection(
        endpoint="https://control.internal/v1/control", token="c"*48)}
    admin = signin(setup, "owner")
    actor = admin.get("/api/me").json()["user"]["id"]
    maintenance = "/api/admin/inference/maintenance/aura"
    assert admin.patch(maintenance, json={"paused": True, "version": 0, "confirm": True}).is_success
    engine = create_engine(setup.database_url.get_secret_value())
    stamp = datetime.now(timezone.utc)
    op_id = "7"*32
    try:
        with Session(engine) as db, db.begin():
            db.add(StageOperation(issuer_ref=operations.digest(setup.oidc_issuer), id=op_id,
                actor_id=actor, monitor_id="host-a", target_ref=operations.target_ref(setup,"host-a"),
                service="asr", replica="a"*12, started_at=stamp, state="unknown",
                code="agent_result_unavailable", created_at=stamp, updated_at=stamp))
        import httpx
        real_client = httpx.AsyncClient
        valid = dict(id=op_id, service="asr", replica="a"*12, state="rejected",
                     code="pipeline_restart_required", created_at=stamp.isoformat(),
                     updated_at=stamp.isoformat(), readiness_verified=False)
        reply = [409, {"code": "pipeline_restart_required"}]
        def handle(request):
            assert request.method == "GET"
            assert request.url.path == "/v1/control/operations/" + op_id
            return httpx.Response(reply[0], json=reply[1])
        def client(**kwargs):
            return real_client(transport=httpx.MockTransport(handle), **kwargs)
        path = operations.ROOT + "/" + op_id
        resume = {"paused": False, "version": 1, "confirm": True}
        for code, data in ((409, {"code": "pipeline_restart_required"}),
                           (404, {"code": "not_found"}),
                           (200, dict(valid, id="8"*32)),
                           (200, dict(valid, replica="b"*12)),
                           (200, dict(valid, readiness_verified=True))):
            reply[:] = [code, data]
            with monkeypatch.context() as patch:
                patch.setattr(operations.httpx, "AsyncClient", client)
                assert admin.get(path).json()["state"] == "unknown"
            assert admin.patch(maintenance, json=resume).json()["detail"] == "maintenance_operation_unresolved"
        reply[:] = [200, valid]
        with monkeypatch.context() as patch:
            patch.setattr(operations.httpx, "AsyncClient", client)
            result = admin.get(path).json()
        assert (result["state"], result["code"], result["readiness_verified"]) == (
            "rejected", "pipeline_restart_required", False)
        # Terminal refusal is not a claim of readiness and does not itself
        # resume admission. The explicit resume still follows normal guards.
        assert admin.get(path).json()["state"] == "rejected"
        assert admin.patch(maintenance, json=resume).json()["state"] == "accepting"
    finally:
        engine.dispose()
