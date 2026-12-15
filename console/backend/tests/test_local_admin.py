from datetime import timedelta
from urllib.parse import urlsplit

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.access import bootstrap, digest, now
from app.local_admin import initialize, MAX_ATTEMPTS, verify_password
from app.main import create_app
from app.models import LocalAdmin, LoginFlow, User
from app.oidc import IdentityProvider
from tests.test_access import setup, signin, profile

PASSWORD = "fixture-only-strong-passphrase-123"
ROTATED = "fixture-only-rotated-passphrase-456"


def configure(cfg, password=PASSWORD):
    cfg.admin_username = "admin"
    cfg.admin_password = SecretStr(password)


def login(client, cfg, password=PASSWORD, name="admin"):
    return client.post("/auth/local/login", json={"username":name,"password":password},
                       headers={"origin":cfg.origin})


def test_startup_local_admin_and_protection(setup, monkeypatch):
    configure(setup)
    engine = create_engine(setup.database_url.get_secret_value(), hide_parameters=True)
    try:
        with TestClient(create_app(setup), base_url=setup.origin, follow_redirects=False) as client:
            assert client.get("/auth/local/status").json() == {"enabled":True}
            assert client.post("/auth/local/login",json={"username":"admin","password":PASSWORD},
                headers={"origin":"https://untrusted.test"}).status_code == 403
            assert client.post("/auth/local/login",content="x",headers={"origin":setup.origin}).status_code == 400
            assert login(client,setup,"invalid").status_code == 401
            result = login(client,setup)
            assert result.status_code == 204
            cookie = result.headers["set-cookie"]
            assert "HttpOnly" in cookie and "Secure" in cookie
            me = client.get("/api/me").json()
            user = me["user"]
            assert user["username"] == "admin"
            assert (user["name"],user["role"],user["status"],user["auth_source"]) == ("admin","admin","active","local")
            assert client.get("/api/admin/users").is_success
            assert client.get("/api/admin/settings").is_success
            owner = signin(setup,"owner")
            for action in ("disable","demote"):
                assert owner.patch("/api/admin/users/"+str(user["id"]),json={
                    "version":user["version"],"action":action}).status_code == 409
            assert profile(signin(setup,"admin"))["auth_source"] == "oidc"
            with Session(engine) as db:
                credential = db.get(LocalAdmin,setup.oidc_issuer)
                original = credential.password_hash
                subject = db.get(User,user["id"]).subject
                assert credential.user_id == user["id"]
                assert PASSWORD not in original and verify_password(PASSWORD,original)
            configure(setup,ROTATED)
            assert not initialize(engine,setup)
            with Session(engine) as db:
                assert db.get(LocalAdmin,setup.oidc_issuer).password_hash == original

            # A valid OIDC response cannot claim the internal subject of the local account.
            with Session(engine) as db, db.begin():
                db.add(LoginFlow(digest=digest("browser:state"),nonce="nonce",verifier="verifier",
                                 expires=now()+timedelta(minutes=1)))
            monkeypatch.setattr(IdentityProvider,"exchange",lambda *args: {"sub":subject,"name":"Impersonation"})
            other = TestClient(create_app(setup),base_url=setup.origin,follow_redirects=False)
            other.cookies.set(setup.cookie("flow"),"browser")
            callback = other.get("/auth/callback?state=state&code=code")
            assert urlsplit(callback.headers["location"]).query == "auth=failed"
            assert other.get("/api/me").status_code == 401

            assert initialize(engine,setup,rotate=True)
            assert client.get("/api/me").status_code == 401
            assert login(client,setup).status_code == 401
            assert login(client,setup,ROTATED).status_code == 204
            assert client.get("/api/me").json()["user"]["id"] == user["id"]
            assert client.get("/api/me").json()["user"]["username"] == "admin"
            assert client.get("/api/admin/audit",params={"action":"local_admin.rotate"}).json()["total"] == 1
            audit = client.get("/api/admin/audit-events").text
            assert PASSWORD not in audit and ROTATED not in audit and original not in audit
            assert client.post("/auth/logout",headers={"origin":setup.origin,
                "x-csrf-token":client.get("/api/me").json()["csrf"]}).is_success
            assert client.get("/api/me").status_code == 401
    finally:
        engine.dispose()


def test_local_login_rate_limit_and_optional_bootstrap(setup):
    engine = create_engine(setup.database_url.get_secret_value(),hide_parameters=True)
    try:
        assert not initialize(engine,setup)
        setup.admin_username = "admin"
        with pytest.raises(RuntimeError):
            initialize(engine,setup)
        configure(setup)
        assert initialize(engine,setup)
        a = TestClient(create_app(setup),base_url=setup.origin)
        b = TestClient(create_app(setup),base_url=setup.origin)
        for i in range(MAX_ATTEMPTS):
            assert login(a if i%2 else b,setup,"wrong-password",name="unknown").status_code == 401
        blocked = login(a,setup)
        assert blocked.status_code == 429 and blocked.headers["retry-after"] == "60"
        with Session(engine) as db, db.begin():
            db.get(LocalAdmin,setup.oidc_issuer).window_started = now()-timedelta(minutes=2)
        assert login(b,setup).status_code == 204
    finally:
        engine.dispose()
