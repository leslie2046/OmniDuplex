from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Audit, User
from tests.test_access import change, profile, setup, signin


def test_admission_settings_and_audit(setup):
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert profile(member)["status"] == "pending"
    endpoint = "/api/admin/settings"
    initial = admin.get(endpoint)
    assert initial.is_success
    assert initial.json()["version"] == 0
    assert initial.json()["auto_approve"] is False
    assert "database_url" not in initial.json()
    assert "oidc_client_secret" not in initial.json()
    assert member.get(endpoint).status_code == 403
    assert member.get(endpoint).status_code == 403
    assert member.patch(endpoint, json={"version":0,"site_name":"unauthorized","auto_approve":True}).status_code == 403
    assert admin.patch(endpoint, json={"version":0,"site_name":"Demo","auto_approve":True},
                       headers={"x-csrf-token":"wrong"}).status_code == 403
    assert admin.patch(endpoint, json={"version":0,"site_name":"Demo","auto_approve":"true"}).status_code == 422
    saved = admin.patch(endpoint, json={"version":0,"site_name":"Voice Lab","auto_approve":True})
    assert saved.status_code == 200, saved.text
    assert saved.json()["version"] == 1
    assert admin.get("/api/branding").json() == {"site_name":"Voice Lab"}
    assert admin.get("/api/me").json()["auto_approve"] is True
    assert profile(member)["status"] == "pending"
    fresh = signin(setup, "fresh")
    assert profile(fresh)["status"] == "active"
    assert profile(fresh)["role"] == "user"
    assert fresh.get("/api/me").json()["site_name"] == "Voice Lab"
    assert fresh.get("/api/admin/audit").status_code == 403
    assert admin.patch(endpoint, json={"version":0,"site_name":"stale","auto_approve":False}).status_code == 409
    restored = admin.patch(endpoint, json={"version":1,"site_name":"OmniDuplex","auto_approve":False})
    assert restored.status_code == 200
    assert profile(signin(setup, "later"))["status"] == "pending"
    assert profile(fresh)["status"] == "active"

    audit = admin.get("/api/admin/audit", params={"action":"settings.update","result":"success"})
    assert audit.status_code == 200, audit.text
    assert audit.json()["total"] == 2
    row = audit.json()["items"][0]
    assert row["target"] == "平台设置" and row["actor_id"] == profile(admin)["id"]
    assert row["before"] == "auto_approve=true"
    assert "Voice Lab" not in audit.text
    denied = admin.get("/api/admin/audit", params={"result":"denied","action":"admin.access"})
    assert denied.json()["total"] == 2  # member rate-limited plus fresh
    assert all(r["result"] == "denied" for r in denied.json()["items"])
    assert admin.get("/api/admin/audit", params={"q":row["request_id"]}).json()["total"] == 1
    assert admin.get("/api/admin/audit", params={"start":"2020-01-01","end":"2020-12-31"}).status_code == 422


def test_audit_issuer_scope(setup):
    admin = signin(setup, "owner")
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            outsider = User(issuer="https://other.test", subject="outsider", name="outside", role="admin", status="active")
            db.add(outsider)
            db.flush()
            db.add(Audit(actor_id=outsider.id,user_id=outsider.id,action="register",after="active/admin",request_id="outside-record"))
        page = admin.get("/api/admin/audit", params={"q":"outside-record"})
        assert page.status_code == 200
        assert page.json()["total"] == 0
    finally:
        engine.dispose()


def test_username_search_and_audit_identity(setup):
    admin = signin(setup, "owner", claims={"nickname": "gitlab_admin", "name": "Owner Display"})
    member = signin(setup, "member", claims={"nickname": "gitlab_member", "name": "Member Display",
                                            "email": "member@example.org"})
    uid = profile(member)["id"]
    for q in ("GITLAB_MEMBER", "Member Display", "member@example.org"):
        rows = admin.get("/api/admin/users", params={"q": q}).json()["items"]
        assert [r["id"] for r in rows] == [uid]
        assert rows[0]["username"] == "gitlab_member"
    assert admin.get("/api/admin/users", params={"q": "%"}).json()["total"] == 0
    assert change(admin, profile(member), "approve").is_success
    for q in ("gitlab_admin", "gitlab_member", "Owner Display", "Member Display"):
        row = admin.get("/api/admin/audit", params={"q": q, "action": "approve"}).json()["items"][0]
        assert row["actor_name"] == "Owner Display"
        assert row["actor_username"] == "gitlab_admin"
        assert row["user_name"] == "Member Display"
        assert row["user_username"] == row["target"] == "gitlab_member"
    history = admin.get("/api/admin/audit-events", params={"user_id": uid}).json()
    assert history[0]["actor_username"] == "gitlab_admin"
    assert history[0]["actor_id"] == profile(admin)["id"]
    # Resource ownership and permissions still use stable database IDs.
    app = member.post("/api/me/apps", json={"name": "Username test", "model": "cascade-local"})
    assert app.is_success, app.text
    dashboard = admin.get("/api/me/dashboard").json()
    assert next(a for a in dashboard["apps"] if a["id"] == app.json()["id"])["owner"] == "gitlab_member"
