import json
import pytest
from datetime import datetime, timezone, timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import stage_operations as operations, native_probes as probes, service_maintenance as maintenance_api
from app.gateway_routing import persist_samples,sample_time
from app.config import InferenceMonitor, StageControlConnection
from app.inference_runtime import MonitorView, Snapshot
from app.models import Audit, StageOperation, RealtimeSession
from tests.test_access import setup, signin


def ready_snapshot(raw, old_start, services):
    """Fresh Monitor observation of these targets after their verified restart."""
    stamp=datetime.now(timezone.utc)
    raw["sampled_at"]=stamp.isoformat()
    new_start=(old_start+timedelta(seconds=30)).isoformat()
    head=next(s for s in raw["stages"] if s["service"]=="head")
    head["replicas"]=[dict(id="f"*12,state="running",health="healthy",restarts=0,started_at=old_start.isoformat())]
    for stage in raw["stages"]:
        if stage["service"] in services:
            stage["replicas"][0]["started_at"]=new_start
    for service,field in operations.API_WORKER_FIELDS.items():
        if service in services:
            raw[field][0]["started_at"]=new_start
    raw["native_readiness"]=dict(version=1,sampled_at=stamp.timestamp(),warmup_pending=False,
        stages=[dict(stage_id=i,mode="coordinator",attached=1,routable=1)
                for i in range(len(raw["stages"])-1)])


@pytest.mark.parametrize('scope',['service','instance','pool'])
def test_stage_operations(setup, monkeypatch,scope):
    endpoint='ws://head.internal:8090/v1/realtime'
    if scope in ('instance','pool'):
        setup.cascade_upstream=endpoint
    setup.inference_monitors={"host-a":InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48,
        gateway_upstream=endpoint if scope in ("instance","pool") else None)}
    peer="ws://peer.internal:8090/v1/realtime"
    if scope=="pool":
        setup.inference_monitors["host-b"]=InferenceMonitor(service="cascade",profile="cascade_judge_9b",
            endpoint="https://peer-monitor.internal/v1/monitor/snapshot",token="m"*48,gateway_upstream=peer)
        setup.gateway_route_pools={"cascade":["host-a","host-b"]}
        setup.validate_urls()
    setup.stage_controls={"host-a":StageControlConnection(
        endpoint="https://control.internal/v1/control",token="c"*48)}
    started=datetime.now(timezone.utc)-timedelta(minutes=2)
    raw=dict(version=1,profile="cascade_judge_9b",sampled_at=datetime.now(timezone.utc).isoformat(),
        docker_status="ok",gpu_status="unavailable",gpus=[],
        stages=[dict(service=name,replicas=[dict(id="a"*12,state="running",health=None,
            restarts=0,started_at=started.isoformat())] if name=="asr" else [])
            for name in ("head","asr","judge","llm","talker","code2wav")])
    async def probe(*args):
        return MonitorView(id="host-a",service="cascade",profile="cascade_judge_9b",status="ok",
            snapshot=Snapshot.model_validate_json(json.dumps(raw)))
    monkeypatch.setattr(operations,"probe",probe)
    monkeypatch.setattr(maintenance_api,"probe",probe)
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
                state=phase[0],code=None,created_at=row.created_at-timedelta(seconds=5),
                updated_at=datetime.now(timezone.utc)-timedelta(seconds=5),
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
        maintenance="/api/admin/inference/maintenance/"+("cascade" if scope=="service" else "instances/host-a")
        assert admin.post(root,json=body).json()["detail"]=="maintenance_required"
        assert admin.patch(maintenance,json={"paused":True,"version":0,"confirm":True}).status_code==200
        uid=admin.get("/api/me").json()["user"]["id"]
        with Session(engine) as db, db.begin():
            db.add(RealtimeSession(id="ses_drain",user_id=uid,
                app_id="test",app_version=1,source="browser",model="cascade",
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
        else:
            # A terminal restart result alone is not current readiness. A
            # stale observation, failed registration or later Docker generation
            # must leave the admission gate closed until safely reverified.
            resume={"paused":False,"version":1,"confirm":True}
            assert admin.patch(maintenance,json=resume).json()["detail"]=="maintenance_readiness_unverified"
            ready_snapshot(raw,started,{"asr"})
            raw["native_readiness"]["stages"][0]["routable"]=0
            assert admin.patch(maintenance,json=resume).json()["detail"]=="maintenance_readiness_unverified"
            raw["native_readiness"]["stages"][0]["routable"]=1
            target=next(s for s in raw["stages"] if s["service"]=="asr")["replicas"][0]
            verified_start=target["started_at"]
            with Session(engine) as db:
                terminal=db.get(StageOperation,(operations.digest(setup.oidc_issuer),body["id"]))
                agent_terminal=maintenance_api.terminal_time(db,terminal)
                assert agent_terminal<terminal.updated_at-timedelta(seconds=1)
            # A second start after the actual Agent terminal but before the
            # Console-observed terminal must not inherit the previous proof.
            target["started_at"]=(agent_terminal+timedelta(seconds=1)).isoformat()
            assert admin.patch(maintenance,json=resume).json()["detail"]=="maintenance_readiness_unverified"
            target["started_at"]=verified_start
            original=setup.inference_monitors["host-a"].endpoint
            setup.inference_monitors["host-a"].endpoint="https://changed-monitor.internal/v1/monitor/snapshot"
            assert admin.patch(maintenance,json=resume).json()["detail"]=="maintenance_operation_target_changed"
            setup.inference_monitors["host-a"].endpoint=original
        assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).json()["state"]=="accepting"
        data=admin.get(root)
        assert len(data.json())==1
        assert "control.internal" not in data.text and "c"*48 not in data.text
        with Session(engine) as db:
            assert db.scalar(select(Audit).where(Audit.action=="inference.stage_restart.observe").limit(1))
    finally:
        engine.dispose()


def test_manual_recovery(setup):
    setup.inference_monitors={"host-a":InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48)}
    setup.stage_controls={"host-a":StageControlConnection(
        endpoint="https://control.internal/v1/control",token="c"*48)}
    setup.inference_monitors["host-b"]=InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://other-monitor.internal/v1/monitor/snapshot",token="m"*48)
    setup.stage_controls["host-b"]=StageControlConnection(
        endpoint="https://control.internal/projects/other/v1/control",token="c"*48)
    admin,member=signin(setup,"owner"),signin(setup,"member")
    uid=admin.get("/api/me").json()["user"]["id"]
    engine=create_engine(setup.database_url.get_secret_value())
    stamp=datetime.now(timezone.utc)-timedelta(minutes=30)
    op_id="9"*32
    root=operations.ROOT+"/"+op_id+"/resolve"
    maintenance="/api/admin/inference/maintenance/cascade"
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
            now=datetime.now(timezone.utc)
            for id_,monitor_id,state in (("8"*32,"host-b","running"),("7"*32,"host-a","service_routable")):
                db.add(StageOperation(issuer_ref=operations.digest(setup.oidc_issuer),id=id_,
                    actor_id=uid,monitor_id=monitor_id,target_ref=operations.target_ref(setup,monitor_id),
                    service="asr",replica="a"*12,started_at=stamp,state=state,code=None,
                    created_at=now,updated_at=now))
        # The same Agent can own multiple projects: a manual stop must not
        # overlap a live peer, including another project path/origin.
        assert admin.post(root,json=body).json()["detail"]=="operation_in_progress"
        with Session(engine) as db,db.begin():
            db.get(StageOperation,(operations.digest(setup.oidc_issuer),"8"*32)).state="rejected"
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
    monkeypatch.setattr(maintenance_api,"probe",probe)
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
    ready_snapshot(raw,started,{"asr-api"})
    head=next(stage for stage in raw["stages"] if stage["service"]=="head")["replicas"][0]
    head["health"]=None
    native=raw.pop("native_readiness")
    gate="/api/admin/inference/maintenance/"+("cascade" if scope=="service" else "instances/api")
    resume={"paused":False,"version":1,"confirm":True}
    # A healthy Worker alone cannot prove a merely running Head is ready.
    assert admin.patch(gate,json=resume).json()["detail"]=="maintenance_readiness_unverified"
    raw["native_readiness"]=native
    assert admin.patch(gate,json=resume).is_success


def test_capacity_rejection_reconciliation_requires_exact_result(setup, monkeypatch):
    setup.inference_monitors = {"host-a": InferenceMonitor(service="cascade", profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot", token="m"*48)}
    setup.stage_controls = {"host-a": StageControlConnection(
        endpoint="https://control.internal/v1/control", token="c"*48)}
    admin = signin(setup, "owner")
    actor = admin.get("/api/me").json()["user"]["id"]
    maintenance = "/api/admin/inference/maintenance/cascade"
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


@pytest.mark.parametrize("worker,field", [
    ("asr-api","api_asr_worker"),
    ("llm-api","api_llm_worker"),
    ("tts-api","api_tts_worker"),
])
def test_parallel_remote_worker_and_native(setup, monkeypatch, worker, field):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from app.inference_runtime import PROFILES

    setup.shared_cascade=True
    setup.cascade_upstream=setup.cascade_managed_upstream="ws://head.internal:8090/v1/realtime"
    setup.inference_monitors={"host-a":InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48)}
    setup.stage_controls={"host-a":StageControlConnection(endpoint="https://control.internal/v1/control",token="c"*48)}
    stamp=datetime.now(timezone.utc)-timedelta(minutes=1)
    def replica(id,health=None):
        return dict(id=id*12,state="running",health=health,restarts=0,started_at=stamp.isoformat())
    raw=dict(version=1,profile="cascade_judge_9b",sampled_at=datetime.now(timezone.utc).isoformat(),
        docker_status="ok",gpu_status="unavailable",gpus=[],
        stages=[dict(service=name,replicas=[replica("a")] if name=="asr" else [])
                for name in PROFILES["cascade_judge_9b"]],
        **{field:[replica("b","healthy")]})
    async def probe(*args):
        return MonitorView(id="host-a",service="cascade",profile="cascade_judge_9b",status="ok",
            snapshot=Snapshot.model_validate_json(json.dumps(raw)))
    monkeypatch.setattr(operations,"probe",probe)
    monkeypatch.setattr(maintenance_api,"probe",probe)
    first_remote=threading.Event()
    second_remote=threading.Event()
    upgraded=[False]
    health_checks=[]
    async def capabilities(connection,profile):
        health_checks.append((connection.endpoint,profile))
        return {"version":1,"profile":profile,**(
            {"parallel_restart":True,"api_worker_restart":True} if upgraded[0] else {})}
    monkeypatch.setattr(operations,"control_capabilities",capabilities)
    seen={}
    phases={}
    async def remote(connection,method,path,body=None):
        import asyncio
        if method=="POST":
            seen[body["id"]]=body
            if body["service"]=="asr":
                first_remote.set()
                assert await asyncio.to_thread(second_remote.wait,15),"Distinct target never reached Agent concurrently"
            else:
                second_remote.set()
            phases[body["id"]]="running"
        else:
            body=seen[path.rsplit("/",1)[-1]]
        state=phases[body["id"]]
        return operations.AgentResult(id=body["id"],service=body["service"],replica=body["replica"],
            state=state,code=None,created_at=stamp,updated_at=datetime.now(timezone.utc),
            readiness_verified=state=="service_routable")
    monkeypatch.setattr(operations,"remote",remote)
    admin=signin(setup,"owner")
    first=dict(id="1"*32,monitor_id="host-a",service="asr",replica="a"*12,started_at=stamp.isoformat(),confirm=True)
    second=dict(first,id="2"*32,service=worker,replica="b"*12)
    root=operations.ROOT
    maintenance="/api/admin/inference/maintenance/cascade"
    assert admin.patch(maintenance,json={"paused":True,"version":0,"confirm":True}).is_success
    # Wrong endpoint role and unhealthy Worker never reaches Agent.
    raw[field][0]["health"]="unhealthy"
    assert admin.post(root,json=second).json()["detail"]=="stale_target"
    raw[field][0]["health"]="healthy"
    assert admin.post(root,json={**second,"service":"head"}).status_code==422
    if worker in ("llm-api","tts-api"):
        # Old Agent health shape deliberately cannot receive new Worker ops.
        assert admin.post(root,json=second).json()["detail"]=="control_upgrade_required"
        assert not seen and admin.get(root).json()==[]
    health_checks.clear()
    with ThreadPoolExecutor(max_workers=2) as executor:
        future=executor.submit(admin.post,root,json=first)
        assert first_remote.wait(10)
        # First old Native operation needs no capability probe. The second
        # distinct operation on that Agent must not reach its old global lock.
        assert not health_checks
        assert admin.post(root,json=second).json()["detail"]=="control_upgrade_required"
        assert set(seen)=={first["id"]}
        assert [row["id"] for row in admin.get(root).json()]==[first["id"]]
        upgraded[0]=True
        blocked=admin.post(root,json={**first,"id":"3"*32})
        assert blocked.json()["detail"]=="operation_in_progress"
        assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).json()["detail"]=="maintenance_operation_unresolved"
        result=admin.post(root,json=second)
        assert result.status_code==202,result.text
        result2=future.result(timeout=18)
        assert result2.status_code==202,result2.text
    assert set(seen)=={first["id"],second["id"]}
    active=admin.get(root+"/active",params={"monitor_id":"host-a"}).json()
    assert len(active["items"])==2 and not active["blocked"]
    phases[first["id"]]="service_routable"
    assert admin.get(root+"/"+first["id"]).json()["readiness_verified"]
    assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).json()["detail"]=="maintenance_operation_unresolved"
    phases[second["id"]]="unknown"
    assert admin.get(root+"/"+second["id"]).json()["state"]=="unknown"
    active=admin.get(root+"/active",params={"monitor_id":"host-a"}).json()
    assert active["blocked"] and [item["id"] for item in active["items"]]==[second["id"]]
    assert admin.post(root,json={**first,"id":"4"*32}).json()["detail"]=="maintenance_operation_unresolved"
    assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).json()["detail"]=="maintenance_operation_unresolved"
    phases[second["id"]]="service_routable"
    assert admin.get(root+"/"+second["id"]).json()["readiness_verified"]
    resume={"paused":False,"version":1,"confirm":True}
    ready_snapshot(raw,stamp,{"asr",worker})
    raw[field][0]["health"]="unhealthy"
    assert admin.patch(maintenance,json=resume).json()["detail"]=="maintenance_readiness_unverified"
    raw[field][0]["health"]="healthy"
    assert admin.patch(maintenance,json=resume).is_success


def test_parallel_native_targets_and_instance_isolation(setup, monkeypatch):
    from app.inference_runtime import PROFILES
    setup.cascade_upstream="ws://head-a.internal:8090/v1/realtime"
    setup.inference_monitors={
        name:InferenceMonitor(service="cascade",profile="cascade_judge_9b",
            endpoint=f"https://{name}-monitor.internal/v1/monitor/snapshot",token="m"*48,
            gateway_upstream=f"ws://head-{suffix}.internal:8090/v1/realtime")
        for name,suffix in (("host-a","a"),("host-b","b"))}
    setup.gateway_route_pools={"cascade":["host-a","host-b"]}
    setup.stage_controls={name:StageControlConnection(endpoint=f"https://{name}-control.internal/v1/control",token="c"*48)
                          for name in setup.inference_monitors}
    setup.validate_urls()
    stamp=datetime.now(timezone.utc)-timedelta(minutes=1)
    calls=[]
    async def probe(name,monitor,client):
        values={"asr":"a","llm":"b"} if name=="host-a" else {"asr":"c","llm":"d"}
        raw=dict(version=1,profile="cascade_judge_9b",sampled_at=datetime.now(timezone.utc).isoformat(),
            docker_status="ok",gpu_status="unavailable",gpus=[],
            stages=[dict(service=service,replicas=[dict(id=values[service]*12,state="running",health=None,
                restarts=0,started_at=stamp.isoformat())] if service in values else [])
                for service in PROFILES["cascade_judge_9b"]])
        return MonitorView(id=name,service="cascade",profile="cascade_judge_9b",status="ok",snapshot=Snapshot.model_validate_json(json.dumps(raw)))
    async def remote(connection,method,path,body=None):
        calls.append((connection.endpoint,body))
        return operations.AgentResult(id=body["id"],service=body["service"],replica=body["replica"],
            state="running",code=None,created_at=stamp,updated_at=stamp,readiness_verified=False)
    monkeypatch.setattr(operations,"probe",probe)
    monkeypatch.setattr(operations,"remote",remote)
    upgrades={"host-a":True,"host-b":True}
    checks=[]
    async def capabilities(connection,profile):
        name=next(name for name,c in setup.stage_controls.items() if c.endpoint==connection.endpoint)
        checks.append(name)
        return {"version":1,"profile":profile,"parallel_restart":upgrades[name],"api_worker_restart":False}
    monkeypatch.setattr(operations,"control_capabilities",capabilities)
    admin=signin(setup,"owner")
    root=operations.ROOT
    assert admin.patch("/api/admin/inference/maintenance/cascade",json={"paused":True,"version":0,"confirm":True}).is_success
    body=dict(id="1"*32,monitor_id="host-a",service="asr",replica="a"*12,started_at=stamp.isoformat(),confirm=True)
    assert admin.post(root,json=body).is_success
    # Another model Stage in the same instance, and the same service name on
    # a distinct explicitly mapped instance, are distinct execution targets.
    assert admin.post(root,json=dict(body,id="2"*32,service="llm",replica="b"*12)).is_success
    upgrades["host-a"]=False
    assert admin.post(root,json=dict(body,id="3"*32,monitor_id="host-b",replica="c"*12)).json()["detail"]=="control_upgrade_required"
    assert len(calls)==2
    assert "host-a" in checks and "host-b" in checks
    upgrades["host-a"]=True
    assert admin.post(root,json=dict(body,id="3"*32,monitor_id="host-b",replica="c"*12)).is_success
    assert admin.post(root,json=dict(body,id="4"*32)).json()["detail"]=="operation_in_progress"
    assert len(calls)==3 and calls[2][0].startswith("https://host-b-control")
    assert len(admin.get(root+"/active",params={"monitor_id":"host-a"}).json()["items"])==2
    assert len(admin.get(root+"/active",params={"monitor_id":"host-b"}).json()["items"])==1
    engine=create_engine(setup.database_url.get_secret_value())
    try:
        for state,service in (("restart_returned","asr"),("running","release"),("unknown","asr")):
            with Session(engine) as db,db.begin():
                row=db.get(StageOperation,(operations.digest(setup.oidc_issuer),"1"*32))
                row.state,row.service=state,service
            assert admin.get(root+"/active",params={"monitor_id":"host-b"}).json()["blocked"]
            assert admin.post(root,json=dict(body,id="5"*32,monitor_id="host-b",service="llm",replica="d"*12)).json()["detail"]=="maintenance_operation_unresolved"
        with Session(engine) as db,db.begin():
            row=db.get(StageOperation,(operations.digest(setup.oidc_issuer),"1"*32))
            row.state,row.service="running","asr"
            row.target_ref="f"*64
        assert admin.get(root+"/active",params={"monitor_id":"host-b"}).json()["blocked"]
        assert admin.post(root,json=dict(body,id="5"*32,monitor_id="host-b",service="llm",replica="d"*12)).json()["detail"]=="maintenance_operation_unresolved"
    finally:
        engine.dispose()


def test_history_real_server_pagination_and_old_unknown_lock(setup):
    setup.inference_monitors={"host-a":InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48),
        "host-b":InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://other-monitor.internal/v1/monitor/snapshot",token="m"*48)}
    setup.stage_controls={name:StageControlConnection(endpoint=f"https://{name}-control.internal/v1/control",token="c"*48)
                          for name in setup.inference_monitors}
    admin,member=signin(setup,"owner"),signin(setup,"member")
    uid=admin.get("/api/me").json()["user"]["id"]
    root=operations.ROOT
    stamp=datetime.now(timezone.utc)-timedelta(minutes=30)
    engine=create_engine(setup.database_url.get_secret_value())
    issuer=operations.digest(setup.oidc_issuer)
    try:
        with Session(engine) as db,db.begin():
            for number in range(1,119):
                state="unknown" if number==1 else "service_routable"
                db.add(StageOperation(issuer_ref=issuer,id=f"{number:032x}",actor_id=uid,
                    monitor_id="host-a",target_ref=operations.target_ref(setup,"host-a"),service="asr",
                    replica="a"*12,started_at=stamp,state=state,code=None,
                    created_at=stamp-timedelta(seconds=1) if number==1 else stamp,updated_at=stamp))
            db.add(StageOperation(issuer_ref=issuer,id="c"*32,actor_id=uid,
                monitor_id="host-b",target_ref=operations.target_ref(setup,"host-b"),service="llm",
                replica="b"*12,started_at=stamp,state="service_routable",code=None,
                created_at=stamp+timedelta(seconds=1),updated_at=stamp))
            db.add(StageOperation(issuer_ref="d"*64,id="d"*32,actor_id=uid,
                monitor_id="host-a",target_ref=operations.target_ref(setup,"host-a"),service="asr",
                replica="a"*12,started_at=stamp,state="unknown",code=None,
                created_at=stamp,updated_at=stamp))
        q={"monitor_id":"host-a","page":1}
        assert member.get(root+"/page",params=q).status_code==403
        assert member.get(root+"/active",params={"monitor_id":"host-a"}).status_code==403
        result=admin.get(root+"/page",params=q).json()
        assert (result["total"],result["page"],result["page_size"])==(118,1,10)
        assert [x["id"] for x in result["items"]]==[f"{n:032x}" for n in range(118,108,-1)]
        result2=admin.get(root+"/page",params={**q,"page":2}).json()
        assert [x["id"] for x in result2["items"]]==[f"{n:032x}" for n in range(108,98,-1)]
        last=admin.get(root+"/page",params={**q,"page":999}).json()
        assert last["page"]==12 and len(last["items"])==8 and last["items"][-1]["id"]=="0"*31+"1"
        assert all(x["id"]!="0"*31+"1" for x in admin.get(root).json())
        active=admin.get(root+"/active",params={"monitor_id":"host-a"}).json()
        assert active["blocked"] and len(active["items"])==1 and active["items"][0]["state"]=="unknown"
        peer=admin.get(root+"/page",params={"monitor_id":"host-b"}).json()
        assert peer["total"]==1 and peer["items"][0]["monitor_id"]=="host-b"
        assert admin.get(root+"/active",params={"monitor_id":"host-b"}).json()=={"items":[],"blocked":True}
        assert admin.get(root+"/page",params={**q,"page":0}).status_code==422
        maintenance="/api/admin/inference/maintenance/cascade"
        assert admin.patch(maintenance,json={"paused":True,"version":0,"confirm":True}).is_success
        assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).json()["detail"]=="maintenance_operation_unresolved"
    finally:
        engine.dispose()



def test_authenticated_control_health_capabilities_parsing(monkeypatch):
    import asyncio
    import httpx
    connection=StageControlConnection(endpoint="https://control.internal/projects/a/v1/control",token="c"*48)
    actual=httpx.AsyncClient
    old={"version":1,"profile":"cascade_judge_9b"}
    upgraded={**old,"parallel_restart":True,"api_worker_restart":True}
    cases=[
        (200,old,old),
        (200,upgraded,upgraded),
        (200,{**upgraded,"version":True},None),
        (200,{**upgraded,"profile":"e2e"},None),
        (401,upgraded,None),
        (200,{**upgraded,"padding":"x"*2048},None),
    ]
    for status,body,expected in cases:
        def respond(req):
            assert req.method=="GET" and req.url.path=="/projects/a/v1/control/health"
            assert req.headers["authorization"]=="Bearer "+"c"*48
            assert req.headers["accept-encoding"]=="identity"
            return httpx.Response(status,json=body)
        monkeypatch.setattr(operations.httpx,"AsyncClient",lambda **kwargs:actual(transport=httpx.MockTransport(respond),**kwargs))
        assert asyncio.run(operations.control_capabilities(connection,"cascade_judge_9b"))==expected
    # Exact True is mandatory, never truthy strings/numbers from an Agent.
    from types import SimpleNamespace
    cfg=SimpleNamespace(inference_monitors={"a":SimpleNamespace(service="cascade",profile="cascade_judge_9b")},
        stage_controls={"a":connection})
    async def invalid(*_):
        return {**upgraded,"api_worker_restart":"true"}
    monkeypatch.setattr(operations,"control_capabilities",invalid)
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as error:
        asyncio.run(operations.require_control_upgrade(cfg,"a","tts-api",[]))
    assert error.value.status_code==409 and error.value.detail=="control_upgrade_required"
