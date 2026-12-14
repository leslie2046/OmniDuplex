from datetime import timedelta

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.access import now
from app.alert_policies import load_policies
from app.gpu_history import digest
from app.inference_alerts import apply, observe, monitor_observations
from app.models import Audit, InferenceAlertEvent, InferenceAlertPolicy, InferenceAlertState
from tests.test_access import setup, signin
from tests.test_gpu_history import view


def test_policy_edit_and_evaluation(setup):
    admin, member = signin(setup,"owner"), signin(setup,"member")
    root="/api/admin/inference/alert-policies"
    path=root+"/cascade-api"
    result=admin.get(root)
    assert result.is_success,result.text
    policies={p["service"]:p for p in result.json()}
    default=policies["cascade-api"]
    assert default["version"]==0 and default["gpu_percent"]==95
    body={k:v for k,v in default.items() if k!="service"}
    body.update(gpu_percent=60,consecutive=3)
    assert member.get(root).status_code==403
    assert member.patch(path,json=body).status_code==403
    assert admin.patch(path,json=body,headers={"x-csrf-token":"wrong"}).status_code==403
    assert admin.patch(path,json={**body,"gpu_percent":101}).status_code==422
    assert admin.patch(path,json={**body,"consecutive":1}).status_code==422
    assert admin.patch(path,json={**body,"ttfa_ms":"2000"}).status_code==422
    assert admin.patch(path,json={**body,"unknown":1}).status_code==422
    engine=create_engine(setup.database_url.get_secret_value())
    issuer=digest(setup.oidc_issuer)
    stamp=now()-timedelta(minutes=10)
    try:
        first=observe("fixture","cascade-api","node","container_abnormal","warning",True,stamp)
        with Session(engine) as db,db.begin():
            apply(db,issuer,[first],stamp)
            db.add(InferenceAlertPolicy(issuer_ref=digest("foreign"),service="cascade-api",version=1,
                gpu_percent=1,ttfa_ms=1,failure_percent=1,min_samples=1,consecutive=2))
        saved=admin.patch(path,json=body)
        assert saved.is_success,saved.text
        assert saved.json()["version"]==1 and saved.json()["gpu_percent"]==60
        assert admin.patch(path,json=body).status_code==409
        with Session(engine) as db:
            policies=load_policies(db,issuer)
            assert policies["cascade-local"].gpu_percent==95
            assert policies["cascade-api"].gpu_percent==60
            assert db.get(InferenceAlertState,(issuer,first.key)).streak==0
            assert db.scalar(select(Audit).where(Audit.action=="inference.alert_policy.update"))
            gpu=view(stamp,used=30000)
            observations=list(monitor_observations("host-a","scope",gpu,stamp,policies["cascade-api"]))
            assert next(o for o in observations if o.rule=="gpu_memory_high").bad
            assert not next(o for o in monitor_observations("host-a","scope",gpu,stamp) if o.rule=="gpu_memory_high").bad
        for i in range(1,4):
            at=stamp+timedelta(minutes=i)
            obs=observe("fixture","cascade-api","node","container_abnormal","warning",True,at)
            with Session(engine) as db,db.begin():
                apply(db,issuer,[obs],at,load_policies(db,issuer))
            with Session(engine) as db:
                assert db.get(InferenceAlertState,(issuer,first.key)).active==(i==3)
        reset=admin.patch(path,json={**body,"version":1,"gpu_percent":95,"consecutive":2})
        assert reset.is_success and reset.json()["version"]==2
        with Session(engine) as db:
            assert db.get(InferenceAlertState,(issuer,first.key)).active
            assert len(db.scalars(select(InferenceAlertEvent).where(InferenceAlertEvent.issuer_ref==issuer)).all())==1
    finally:
        engine.dispose()
