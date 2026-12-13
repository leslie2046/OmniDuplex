import os
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.access import bootstrap
from app.config import Settings
from app.main import create_app
from app.models import Base
from tests import provider


@pytest.fixture
def setup():
    url = os.environ["OD_TEST_DATABASE_URL"]
    schema = "test_" + uuid4().hex
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA " + schema))
    scoped = make_url(url).update_query_dict({"options": "-csearch_path=" + schema})
    cfg = Settings(_env_file=None, database_url=scoped.render_as_string(hide_password=False),
                   origin="https://console.test", oidc_issuer=provider.issuer, allow_local_http=True,
                   oidc_client_id="test", oidc_client_secret="test-only", auto_approve=False)
    db = create_engine(scoped)
    try:
        Base.metadata.create_all(db)
        with Session(db) as s, s.begin():
            assert bootstrap(s, cfg.oidc_issuer, "owner")
            assert not bootstrap(s, cfg.oidc_issuer, "other")
        yield cfg
    finally:
        db.dispose()
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        engine.dispose()


def signin(cfg, sub, invalid=None):
    params = {}

    def endpoint(req):
        if req.url.path == "/keys":
            return httpx.Response(200, json=provider.keys())
        if req.url.path == "/token":
            provider.verify(params["code_challenge"][0], parse_qs(req.content.decode()))
            token = provider.signed(sub, params["nonce"][0])
            if invalid == "signature":
                token = ".".join(token.split(".")[:2]) + ".AAAA"
            elif invalid == "nonce":
                token = provider.signed(sub, "incorrect")
            elif invalid:
                token = provider.signed(sub, params["nonce"][0], **{invalid: 0 if invalid == "exp" else "wrong"})
            return httpx.Response(200, json=provider.tokens(token))
        return httpx.Response(200, json=provider.discovery())

    app = create_app(cfg, transport=httpx.MockTransport(endpoint))
    client = TestClient(app, base_url=cfg.origin, follow_redirects=False)
    start = client.get("/auth/login")
    params.update(parse_qs(urlsplit(start.headers["location"]).query))
    assert params["code_challenge_method"] == ["S256"]
    callback = "/auth/callback?code=fixture&state=" + params["state"][0]
    result = client.get(callback + ("wrong" if invalid == "state" else ""))
    if invalid:
        assert client.get("/api/me").status_code == 401
        return
    if result.headers["location"].endswith("disabled"):
        assert client.get("/api/me").status_code == 401
        return None
    assert result.headers["location"] == cfg.origin + "/"
    assert "HttpOnly" in result.headers["set-cookie"] and "Secure" in result.headers["set-cookie"]
    assert client.get(callback).headers["location"].endswith("expired")
    me = client.get("/api/me").json()
    client.headers.update({"origin":cfg.origin, "x-csrf-token":me["csrf"]})
    return client


def profile(client):
    return client.get("/api/me").json()["user"]


def change(client, user, action):
    return client.patch("/api/admin/users/" + str(user["id"]),
                        json={"action":action, "version":user["version"]})


@pytest.mark.parametrize("bad", ["iss", "aud", "exp", "signature", "nonce", "state"])
def test_invalid(setup, bad):
    signin(setup, "owner", bad)


def test_approval(setup):
    member = signin(setup, "member")
    owner = signin(setup, "owner")
    pending = profile(member)
    assert pending["status"] == "pending"
    assert pending["id"] != profile(owner)["id"]
    assert member.get("/api/admin/users").status_code == 403
    assert change(member, pending, "approve").status_code == 403
    assert owner.get("/api/admin/users?status=pending&role=user").json()["total"] == 1
    assert change(owner, profile(owner), "demote").status_code == 409
    assert owner.post("/auth/logout", headers={"origin":"https://other.test"}).status_code == 403
    assert owner.post("/auth/logout", headers={"x-csrf-token":"bad"}).status_code == 403
    assert change(owner, pending, "approve").status_code == 200
    assert profile(member)["status"] == "active"
    assert change(owner, pending, "disable").status_code == 409
    assert member.get("/api/admin/audit-events").status_code == 403
    disabled = change(owner, profile(member), "disable").json()
    assert member.get("/api/me").status_code == 401
    assert signin(setup, "member") is None
    assert change(owner, disabled, "restore").status_code == 200
    assert member.get("/api/me").status_code == 401
    assert profile(signin(setup, "member"))["status"] == "active"
    assert owner.get("/api/admin/audit-events").json()[0]["action"] == "restore"
    assert owner.post("/auth/logout").status_code == 204
    assert owner.get("/api/me").status_code == 401


def test_two_admins(setup):
    setup.auto_approve = True
    owner = signin(setup, "owner")
    other = signin(setup, "other")
    assert profile(other)["role"] == "user"
    assert change(owner, profile(other), "promote").status_code == 200
    assert other.get("/api/me").status_code == 401
    other = signin(setup, "other")
    with ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(change, c, profile(c), "demote") for c in (owner, other)]
        assert sorted(t.result().status_code for t in tasks) == [200,409]


def test_app_key_lifecycle(setup):
    root = "/api/me/apps"
    admin = signin(setup, "owner")
    user = signin(setup, "member")
    spec = {"name": "客服", "model": "cascade-local"}
    assert user.post(root, json=spec).status_code == 403
    assert change(admin, profile(user), "approve").status_code == 200
    app = user.post(root, json=spec).json()
    url = root + "/" + app["id"]
    assert user.post(root, json=spec).status_code == 409
    assert admin.get(root).json() == []
    edit = dict(spec, enabled=False, version=1)
    assert admin.patch(url, json=edit).status_code == 404
    keys = url + "/keys"
    payload = {"name": "sdk"}
    assert user.post(keys, json=dict(payload, expires_at="2020-01-01T00:00:00Z")).status_code == 422
    issued = user.post(keys, json=payload).json()
    assert issued["secret"].startswith(issued["key"]["prefix"])
    assert issued["secret"] not in user.get(keys).text
    assert issued["secret"] not in admin.get("/api/admin/audit-events").text
    assert "digest" not in user.get(keys).text
    assert admin.get(keys).status_code == 404
    key = keys + "/" + issued["key"]["id"]
    assert admin.post(key + "/revoke").status_code == 404
    assert user.patch(url, json=edit).status_code == 200
    assert user.patch(url, json=edit).status_code == 409
    assert user.post(keys, json=payload).status_code == 409
    assert user.post(key + "/rotate", json=payload).status_code == 409
    assert user.patch(url, json=dict(edit, enabled=True, version=2)).status_code == 200
    with ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(user.post, key + "/rotate", json=payload) for _ in range(2)]
        results = [t.result() for t in tasks]
    assert sorted(r.status_code for r in results) == [201,409]
    rotated = next(r.json() for r in results if r.status_code == 201)
    assert rotated["replaced"]["status"] == "revoked"
    assert rotated["secret"] != issued["secret"]
    assert user.get(root).json()[0]["active_keys"] == 1
    assert user.post(keys + "/" + rotated["key"]["id"] + "/revoke").json()["status"] == "revoked"
    assert user.post(keys, json=payload).status_code == 201
    disabled = change(admin, profile(user), "disable").json()
    assert user.get(root).status_code == 401
    assert change(admin, disabled, "restore").status_code == 200
    user = signin(setup, "member")
    assert user.get(root).json()[0]["active_keys"] == 0
    assert admin.delete(url + "?version=3").status_code == 404
    assert user.delete(url + "?version=3").status_code == 204
    assert user.get(keys).status_code == 404
    assert user.get(root).json() == []
