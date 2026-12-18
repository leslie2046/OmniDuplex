from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.config import InferenceMonitor
from app.models import RealtimeSession
from app.route_identity import monitor_leases, route_ref, unknown_leases
from tests.test_access import setup, signin


def test_route_attribution_counts(setup):
    admin=signin(setup,"owner")
    uid=admin.get("/api/me").json()["user"]["id"]
    endpoint="ws://node-a:8090/v1/realtime"
    monitor=InferenceMonitor(service="aura",profile="aura",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48,
        gateway_upstream=endpoint)
    setup.inference_monitors={"node-a":monitor}
    engine=create_engine(setup.database_url.get_secret_value())
    stamp=datetime.now(timezone.utc)
    try:
        with Session(engine) as db,db.begin():
            for i,ref,deadline,model in [
                (1,route_ref(endpoint),stamp+timedelta(minutes=2),"aura"),
                (2,None,stamp+timedelta(minutes=2),"aura"),
                (3,route_ref("ws://other:8090/v1/realtime"),stamp+timedelta(minutes=2),"aura"),
                (4,route_ref(endpoint),stamp-timedelta(minutes=2),"aura"),
                (5,None,stamp+timedelta(minutes=2),"cascade-local")]:
                db.add(RealtimeSession(id=f"ses_route_{i}",user_id=uid,app_id="test",
                    app_version=1,source="browser",model=model,route_ref=ref,lease_until=deadline))
        with Session(engine) as db:
            assert monitor_leases(db,setup,monitor)==1
            assert unknown_leases(db,setup,"aura")==2
            assert unknown_leases(db,setup,"cascade-local")==1
            assert monitor_leases(db,setup,monitor.model_copy(update={"gateway_upstream":None})) is None
    finally:
        engine.dispose()


def test_shared_route_attribution_counts_both_entry_points(setup):
    setup.shared_cascade=True
    endpoint="ws://node-a:8090/v1/realtime"
    setup.cascade_upstream=setup.cascade_api_dynamic_upstream=endpoint
    monitor=InferenceMonitor(service="cascade-local",profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48,
        gateway_upstream=endpoint)
    setup.inference_monitors={"node-a":monitor}
    admin=signin(setup,"owner")
    uid=admin.get("/api/me").json()["user"]["id"]
    engine=create_engine(setup.database_url.get_secret_value())
    stamp=datetime.now(timezone.utc)
    try:
        with Session(engine) as db,db.begin():
            for i,model,ref in [
                (1,"cascade-local",route_ref(endpoint)),
                (2,"cascade-api",route_ref(endpoint)),
                (3,"cascade-api",None),
                (4,"cascade-local",route_ref("ws://other:8090/v1/realtime")),
                (5,"aura",None)]:
                db.add(RealtimeSession(id=f"ses_shared_{i}",user_id=uid,app_id="test",
                    app_version=1,source="browser",model=model,route_ref=ref,
                    lease_until=stamp+timedelta(minutes=2)))
        with Session(engine) as db:
            assert monitor_leases(db,setup,monitor)==2
            assert unknown_leases(db,setup,"cascade-local")==2
            assert unknown_leases(db,setup,"cascade-api")==2
            assert unknown_leases(db,setup,"aura")==1
    finally:
        engine.dispose()
