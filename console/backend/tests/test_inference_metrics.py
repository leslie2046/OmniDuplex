from datetime import timedelta

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.access import now
from app.models import RealtimeSession, RealtimeResponse, User
from tests.test_access import setup, signin, profile


def test_actual_gateway_metrics_window_and_issuer_scope(setup):
    admin = signin(setup, "owner")
    stamp = now()
    uid = profile(admin)["id"]
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            other = User(issuer="https://other.test",subject="other",name="Outside",status="active",role="admin")
            db.add(other)
            db.flush()
            for sid,user_id,deadline in (("current",uid,stamp+timedelta(seconds=30)),
                    ("expired",uid,stamp-timedelta(seconds=1)),("foreign",other.id,stamp+timedelta(seconds=30))):
                db.add(RealtimeSession(id=sid,user_id=user_id,app_id="historical",
                    app_version=1,source="browser",model="cascade-local",
                    started_at=stamp-timedelta(days=2),lease_until=deadline))
            db.flush()
            for i,(sid,status,ttfa,end) in enumerate([
                ("current","completed",100,stamp),("current","completed",300,stamp),
                ("current","completed",None,stamp),("current","failed",999,stamp),
                ("current","cancelled",999,stamp),("current","incomplete",999,stamp),
                ("expired","completed",999,stamp-timedelta(hours=25)),
                ("foreign","completed",999,stamp)]):
                db.add(RealtimeResponse(id=str(i),session_id=sid,started_at=end-timedelta(seconds=1),
                    ended_at=end,status=status,ttfa_ms=ttfa,stages={}))
        response = admin.get("/api/admin/inference/services")
        assert response.is_success,response.text
        local = next(s for s in response.json()["services"] if s["id"]=="cascade-local")
        assert local["active_sessions"] == 1
        assert (local["avg_ttfa_ms"],local["p95_ttfa_ms"],local["ttfa_samples"]) == (200,290,2)
        assert (local["failed_responses"],local["measured_responses"]) == (1,4)
        aura = next(s for s in response.json()["services"] if s["id"]=="aura")
        assert aura["active_sessions"] == 0 and aura["avg_ttfa_ms"] is None
    finally:
        engine.dispose()
