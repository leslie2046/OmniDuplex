from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.access import now
from app.gpu_history import digest
from app.inference_alerts import apply, observe
from app.models import InferenceAlertEvent, InferenceAlertState
from tests.test_access import setup, signin


def test_alert_transitions(setup):
    admin, member = signin(setup, "owner"), signin(setup, "member")
    engine = create_engine(setup.database_url.get_secret_value())
    issuer = digest(setup.oidc_issuer)
    start = now()-timedelta(minutes=20)
    def step(minutes, bad, observed=None):
        stamp = start+timedelta(minutes=minutes)
        observation = observe("fixture","cascade-local","node:talker","no_routable_replica",
                              "critical",bad,stamp if observed is None else start+timedelta(minutes=observed))
        with Session(engine) as db, db.begin():
            apply(db,issuer,[observation],stamp)
        with Session(engine) as db:
            return [e.transition for e in db.scalars(select(InferenceAlertEvent)
                       .where(InferenceAlertEvent.issuer_ref==issuer).order_by(InferenceAlertEvent.id))]
    try:
        assert step(0,True)==[]
        assert step(1,True,0)==[]
        assert step(2,True)==["firing"]
        active=admin.get("/api/admin/inference/alerts").json()
        assert len(active["active"])==1
        assert active["active"][0]["alert_key"]==active["events"][0]["alert_key"]
        assert step(3,True)==["firing"]
        assert step(4,False)==["firing"]
        assert step(5,None)==["firing"]
        assert step(6,False)==["firing"]
        assert step(7,False)==["firing","resolved"]
        assert step(8,False)==["firing","resolved"]
        with Session(engine) as db,db.begin():
            db.add(InferenceAlertEvent(issuer_ref=digest("other"),alert_key="a"*64,
                service="aura",subject="foreign",rule="gpu_memory_high",severity="warning",
                transition="firing",created_at=now()))
        path="/api/admin/inference/alerts"
        assert member.get(path).status_code==403
        response=admin.get(path)
        assert response.is_success,response.text
        assert response.json()["active"]==[]
        assert [e["transition"] for e in response.json()["events"]]==["resolved","firing"]
        assert response.json()["events"][0]["alert_key"]==response.json()["events"][1]["alert_key"]
        assert "foreign" not in response.text
    finally:
        engine.dispose()


def test_engine_heartbeat_commits_only_on_success(setup,monkeypatch):
    import pytest
    from app import inference_alerts as alerts
    from app.models import InferenceAlertHeartbeat
    admin, member=signin(setup,"owner"),signin(setup,"member")
    engine=create_engine(setup.database_url.get_secret_value())
    issuer=digest(setup.oidc_issuer)
    path="/api/admin/inference/alerts"
    try:
        assert admin.get(path).json()["engine"]["status"]=="unknown"
        assert member.get(path).status_code==403
        stamp=now()-timedelta(seconds=10)
        alerts.persist(engine,setup,[],stamp)
        result=admin.get(path).json()["engine"]
        assert result["status"]=="running" and result["observations"]==0
        alerts.persist(engine,setup,[],stamp-timedelta(seconds=1))
        assert admin.get(path).json()["engine"]["last_success"]==result["last_success"]
        def fail(*args,**kwargs):
            raise RuntimeError("fixture evaluation failure")
        monkeypatch.setattr(alerts,"apply",fail)
        with pytest.raises(RuntimeError):
            alerts.persist(engine,setup,[],now())
        assert admin.get(path).json()["engine"]["last_success"]==result["last_success"]
        with Session(engine) as db,db.begin():
            row=db.get(InferenceAlertHeartbeat,issuer)
            row.last_success=now()-timedelta(minutes=4)
            db.add(InferenceAlertHeartbeat(issuer_ref=digest("other"),last_success=now(),observations=999))
        stale=admin.get(path).json()["engine"]
        assert stale["status"]=="stale" and stale["observations"]==0
        with Session(engine) as db,db.begin():
            db.get(InferenceAlertHeartbeat,issuer).last_success=now()+timedelta(minutes=1)
        assert admin.get(path).json()["engine"]["status"]=="unknown"
    finally:
        engine.dispose()

