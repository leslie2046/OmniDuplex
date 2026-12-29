"""Exercise pooled routing against PostgreSQL and validated monitor responses."""
import asyncio
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import json
from threading import Thread

import httpx
import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app.config import InferenceMonitor
from app.gateway_routing import choose, health_status, persist_samples, probe_member, sample_time
from app.main import create_app
from app.route_identity import monitor_leases
from tests.test_access import setup, signin, legacy_app
from tests.test_gateway import verify_stream


def configure(cfg,endpoints):
    cfg.inference_monitors={
        name:InferenceMonitor(service="cascade",profile="cascade_judge_9b",
            endpoint=f"https://monitor-{name}.internal/v1/monitor/snapshot",
            token="m"*48,gateway_upstream=endpoint)
        for name,endpoint in endpoints.items()
    }
    cfg.gateway_route_pools={"cascade":list(endpoints)}
    cfg.cascade_upstream=None
    cfg.validate_urls()


def healthy_samples(engine,cfg,endpoints):
    stamp=sample_time(engine)
    persist_samples(engine,cfg,stamp-timedelta(seconds=6),dict.fromkeys(endpoints,True))
    persist_samples(engine,cfg,stamp,dict.fromkeys(endpoints,True))
    return stamp


def test_pool_configuration(setup):
    endpoints={"a":"ws://a.internal:8090/v1/realtime","b":"ws://b.internal:8090/v1/realtime"}
    configure(setup,endpoints)
    assert setup.upstreams_for("cascade")==tuple(endpoints.values())
    for names in ([],["missing"],["a","a"]):
        setup.gateway_route_pools={"cascade":names}
        with pytest.raises(ValueError):
            setup.validate_urls()
    setup.gateway_route_pools={"cascade":["a"]}
    setup.inference_monitors["a"]=setup.inference_monitors["a"].model_copy(update={"service":"minicpm-o","profile":"e2e"})
    with pytest.raises(ValueError):
        setup.validate_urls()
    setup.inference_monitors["a"]=setup.inference_monitors["a"].model_copy(update={"service":"cascade","profile":"cascade_judge_9b"})
    setup.gateway_route_pools={"cascade":["a","b"]}
    setup.cascade_upstream="ws://unmapped.internal:8090/v1/realtime"
    with pytest.raises(ValueError):
        setup.validate_urls()


def test_health_expiry_and_ordering(setup):
    endpoints={"a":"ws://a.internal:8090/v1/realtime","b":"ws://b.internal:8090/v1/realtime"}
    configure(setup,endpoints)
    engine=create_engine(setup.database_url.get_secret_value())
    a,b=endpoints.values()
    def status(endpoint,stamp=None):
        with Session(engine) as db:
            return health_status(db,setup,endpoint,stamp)
    try:
        with Session(engine) as db:
            assert choose(db,setup,"cascade")== (None,"no_healthy_instance")
        stamp=sample_time(engine)-timedelta(seconds=7)
        persist_samples(engine,setup,stamp,{a:True,b:False})
        assert status(a)=="warming"
        assert status(b)=="unavailable"
        persist_samples(engine,setup,stamp+timedelta(seconds=6),{a:True,b:False})
        assert status(a)=="healthy"
        # An older result must not overwrite a newer observation.
        persist_samples(engine,setup,stamp+timedelta(seconds=1),{a:False,b:True})
        assert status(a)=="healthy"
        assert status(b)=="unavailable"
        with Session(engine) as db:
            assert choose(db,setup,"cascade")== (a,None)
        assert status(a,stamp+timedelta(seconds=27))=="unknown"
        # Repointing a monitor must not reuse a healthy observation.
        setup.inference_monitors["a"]=setup.inference_monitors["a"].model_copy(
            update={"endpoint":"https://replacement.internal/v1/monitor/snapshot"})
        assert status(a)=="unknown"
    finally:
        engine.dispose()


@pytest.mark.parametrize("case",["ok","http_fail","redirect","monitor_fail","no_native","warming","unroutable","stopped","stale"])
def test_pool_member_requires_http_and_native_readiness(case):
    endpoint="wss://head.internal:8090/v1/realtime"
    monitor=InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48,gateway_upstream=endpoint)
    stamp=datetime.now(timezone.utc)-timedelta(seconds=180 if case=="stale" else 0)
    stages=["head","asr","judge","llm","talker","code2wav"]
    snapshot=dict(version=1,profile="cascade_judge_9b",sampled_at=stamp.isoformat(),
        docker_status="ok",gpu_status="unavailable",gpus=[],
        stages=[dict(service=name,replicas=[dict(id=f"{i+1:012x}",
            state="exited" if case=="stopped" and i==1 else "running",health=None,
            restarts=0,started_at=stamp.isoformat())]) for i,name in enumerate(stages)],
        native_readiness=None if case=="no_native" else dict(version=1,sampled_at=stamp.timestamp(),
            warmup_pending=case=="warming",
            stages=[dict(stage_id=i,mode="coordinator",attached=1,
                routable=0 if case=="unroutable" and i==0 else 1) for i in range(5)]))
    seen=[]
    async def handler(request):
        seen.append(str(request.url))
        if request.url.host=="head.internal":
            assert request.url.path=="/health" and "authorization" not in request.headers
            return httpx.Response(503 if case=="http_fail" else 302 if case=="redirect" else 200,
                headers={"location":"https://external.invalid/"})
        assert request.url.host=="monitor.internal"
        assert request.headers["authorization"]=="Bearer "+"m"*48
        return httpx.Response(503 if case=="monitor_fail" else 200,json=snapshot)
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),
                trust_env=False,follow_redirects=False) as client:
            return await probe_member(client,endpoint,"a",monitor)
    assert asyncio.run(run()) is (case=="ok")
    assert set(seen)=={"https://head.internal:8090/health",monitor.endpoint}


def test_pool_gateway_routes_and_drains(setup):
    # Two real mock WebSocket backends. Health is seeded independently so
    # this test verifies admission and leases rather than monitor timing.
    def upstream(ws):
        for raw in ws:
            event=json.loads(raw)
            if event["type"]=="session.update":
                event["type"]="session.updated"
            ws.send(json.dumps(event))
    with ExitStack() as stack:
        endpoints={}
        for name in ("a","b"):
            server=stack.enter_context(serve(upstream,"127.0.0.1",0))
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            stack.callback(thread.join,3)
            stack.callback(server.shutdown)
            endpoints[name]=f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime"
        configure(setup,endpoints)
        engine=create_engine(setup.database_url.get_secret_value())
        stack.callback(engine.dispose)
        admin=signin(setup,"owner")
        app=legacy_app(setup, admin, {"name":"pool","model":"cascade"}).json()
        key=admin.post("/api/me/apps/"+app["id"]+"/keys",json={"name":"sdk"}).json()
        sdk={"authorization":"Bearer "+key["secret"]}
        root="/api/admin/inference/maintenance/instances"
        proxy=TestClient(create_app(setup))
        # Cold start fails closed, and no browser ticket is consumed.
        response=admin.post("/v1/realtime/tickets",json={"app_id":app["id"]})
        assert response.status_code==503 and response.json()["detail"]=="no_healthy_instance"
        with proxy.websocket_connect("/v1/realtime",headers=sdk) as blocked:
            assert blocked.receive_json()["error"]["code"]=="no_healthy_instance"
            with pytest.raises(WebSocketDisconnect) as closed:
                blocked.receive_text()
            assert closed.value.code==1013
        healthy_samples(engine,setup,endpoints.values())
        def leases():
            with Session(engine) as db:
                return {name:monitor_leases(db,setup,m) for name,m in setup.inference_monitors.items()}
        with proxy.websocket_connect("/v1/realtime",headers=sdk) as first:
            verify_stream(first,"cascade")
            counts=leases()
            first_name=next(n for n,v in counts.items() if v==1)
            second_name=next(n for n in counts if n!=first_name)
            assert counts=={first_name:1,second_name:0}
            with proxy.websocket_connect("/v1/realtime",headers=sdk) as second:
                verify_stream(second,"cascade")
                assert leases()=={"a":1,"b":1}
                result=admin.patch(root+"/"+first_name,json={"paused":True,"version":0,"confirm":True})
                assert result.status_code==200,result.text
                assert result.json()["state"]=="draining"
                assert result.json()["route_health"]=="healthy"
                # Admission must avoid the paused route even with lower load.
                with proxy.websocket_connect("/v1/realtime",headers=sdk) as third:
                    verify_stream(third,"cascade")
                    assert leases()=={first_name:1,second_name:2}
                    third.close(code=1000)
                    with pytest.raises(WebSocketDisconnect):
                        third.receive_text()
                persist_samples(engine,setup,sample_time(engine),{endpoints[second_name]:False})
                response=admin.post("/v1/realtime/tickets",json={"app_id":app["id"]})
                assert response.status_code==503 and response.json()["detail"]=="no_healthy_instance"
                # Health loss does not replay or terminate an existing session.
                first.send_json({"type":"response.create"})
                assert first.receive_json()["type"]=="response.create"
                second.send_json({"type":"response.create"})
                assert second.receive_json()["type"]=="response.create"
                second.close(code=1000)
                with pytest.raises(WebSocketDisconnect):
                    second.receive_text()
            first.close(code=1000)
            with pytest.raises(WebSocketDisconnect):
                first.receive_text()
        rows=admin.get(root+"/list").json()
        assert next(r for r in rows if r["monitor_id"]==first_name)["state"]=="gateway_drained"
        assert next(r for r in rows if r["monitor_id"]==second_name)["route_health"]=="unavailable"
        # Recover the healthy paused route explicitly.
        response=admin.patch(root+"/"+first_name,json={"paused":False,"version":1,"confirm":True})
        assert response.status_code==200,response.text
        # Fresh observations again, including recovery hysteresis.
        stamp=sample_time(engine)
        persist_samples(engine,setup,stamp,{endpoints[first_name]:True})
        assert admin.post("/v1/realtime/tickets",json={"app_id":app["id"]}).status_code==204
