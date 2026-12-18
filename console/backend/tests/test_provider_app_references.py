"""Reference list and read-only navigation do not widen app owner privileges."""
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Application, User
from tests.test_access import change, profile, setup, signin
from tests.test_api_asr_binding import asr_settings

ROOT = "/api/admin/providers"


def test_model_app_references_and_read_only_detail(setup):
    cfg = asr_settings(setup, "ws://api-head:8090/v1/realtime")
    admin, member = signin(cfg, "owner"), signin(cfg, "member")
    assert change(admin, profile(member), "approve").is_success
    result = admin.post(ROOT, json={"name":"vllm", "base_url":"http://router:8099/v1"})
    assert result.is_success, result.text
    p = result.json()
    models = ROOT + "/" + p["id"] + "/models"
    llm = admin.post(models, json={"model_id":"chat", "kind":"llm"}).json()
    asr = admin.post(models, json={"model_id":"speech", "kind":"asr"}).json()
    app = member.post("/api/me/apps", json={"name":"客服","model":"cascade-api",
        "provider_model_id":llm["id"],"asr_model_id":asr["id"]})
    assert app.is_success, app.text
    for model in (llm, asr):
        blocked = admin.post(models + "/remove-batch", json={"models": [
            {"id": model["id"], "version": model["version"]}]})
        assert blocked.status_code == 409 and blocked.json()["detail"] == "provider_model_in_use"
    app = app.json()
    own = admin.post("/api/me/apps", json={"name":"测试","model":"cascade-api",
        "provider_model_id":llm["id"]}).json()
    unrelated = member.post("/api/me/apps", json={"name":"本地","model":"cascade-local"}).json()
    edit = member.patch("/api/me/apps/"+app["id"], json={"name":app["name"],
        "version":app["version"],"model":"cascade-api","enabled":False})
    assert edit.is_success, edit.text
    engine = create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            foreign = User(issuer="https://foreign.example/",subject="outside",name="Foreign",status="active")
            db.add(foreign)
            db.flush()
            db.add(Application(id="app_foreign",owner_id=foreign.id,name="foreign",description="",
                model="cascade-api",provider_model_id=llm["id"],asr_model_id=asr["id"],enabled=True))
        for m, ids in ((llm,{app["id"],own["id"]}), (asr,{app["id"]})):
            path = models+"/"+m["id"]+"/apps"
            assert member.get(path).status_code == 403
            response = admin.get(path)
            assert response.is_success,response.text
            data=response.json()
            assert data["total"]==len(ids)
            assert {x["id"] for x in data["items"]}==ids
            assert all(set(x)=={"id","name","model","enabled"} for x in data["items"])
            assert next(x for x in data["items"] if x["id"]==app["id"])["enabled"] is False
            assert admin.get(path,params={"page":2}).json()=={"total":len(ids),"items":[]}
        assert admin.get(models+"/unknown/apps").status_code==404
        detail=ROOT+"/referenced-apps/"+app["id"]
        response=admin.get(detail)
        assert response.is_success,response.text
        data=response.json()
        assert data["llm_model"]==p["name"]+" / chat" and data["asr_model"]==p["name"]+" / speech"
        assert set(data)=={"id","name","model","enabled","version","llm_model","asr_model"}
        assert member.get(detail).status_code==403
        assert admin.get(ROOT+"/referenced-apps/"+unrelated["id"]).status_code==404
        assert admin.get(ROOT+"/referenced-apps/app_foreign").status_code==404
        assert admin.get("/api/me/apps/"+app["id"]+"/keys").status_code==404
        denied=admin.patch("/api/me/apps/"+app["id"],json={"name":"不允许","model":"cascade-api",
            "enabled":True,"version":edit.json()["version"]})
        assert denied.status_code==403 and denied.json()["detail"]=="owner_required"
    finally:
        engine.dispose()
