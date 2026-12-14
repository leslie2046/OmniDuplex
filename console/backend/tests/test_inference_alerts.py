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
        assert "foreign" not in response.text
    finally:
        engine.dispose()
