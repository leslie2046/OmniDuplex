import os
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi import WebSocket
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.access import bootstrap
from app.config import Settings
from app.main import create_app
from app.models import Base
from app.realtime import consume_ticket
from tests import provider


@pytest.fixture
def setup(tmp_path, monkeypatch):
    # Existing routing/credential integration tests exercise the Console, not
    # external vendors. Discovery-specific tests replace this fixture with the
    # real adapter and a MockTransport.
    async def fixture_catalog(preset, base_url, key):
        result = {name: "llm" for name in ("first", "second", "test-model", "thinking-model", "chat", "chat-model", "alpha", "beta")}
        result.update({name: "asr" for name in ("speech", "asr", "asr-renamed", "audio-model", "audio-inherited", "unsupported")})
        return result
    monkeypatch.setattr("app.providers.discover_models", fixture_catalog)
    url = os.environ["OD_TEST_DATABASE_URL"]
    schema = "test_" + uuid4().hex
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("CREATE SCHEMA " + schema))
    scoped = make_url(url).update_query_dict({"options": "-csearch_path=" + schema})
    cfg = Settings(_env_file=None, database_url=scoped.render_as_string(hide_password=False),
                   origin="https://console.test", oidc_issuer=provider.issuer, allow_local_http=True,
                   oidc_client_id="test", oidc_client_secret="test-only", auto_approve=False,
                   provider_key_dir=str(tmp_path / "keys"))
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


def legacy_app(cfg, client, value):
    """Seed the pre-upgrade app JSON, preserving the original version and auth."""
    from app.models import Application
    result = client.post("/api/me/apps", json=value)
    assert result.is_success, result.text
    engine = create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            app = db.get(Application, result.json()["id"])
            app.session_defaults = {k: v for k, v in app.session_defaults.items() if k != "overlap_policy"}
    finally:
        engine.dispose()
    return result


def signin(cfg, sub, invalid=None, *, claims=None, userinfo=None):
    params = {}

    def endpoint(req):
        if req.url.path == "/userinfo":
            assert req.headers['authorization'] == 'Bearer test-only'
            return httpx.Response(200, json=userinfo)
        if req.url.path == "/keys":
            return httpx.Response(200, json=provider.keys())
        if req.url.path == "/token":
            provider.verify(params["code_challenge"][0], parse_qs(req.content.decode()))
            token = provider.signed(sub, params["nonce"][0], **(claims or {}))
            if invalid == "signature":
                token = ".".join(token.split(".")[:2]) + ".AAAA"
            elif invalid == "nonce":
                token = provider.signed(sub, "incorrect")
            elif invalid:
                token = provider.signed(sub, params["nonce"][0], **{invalid: 0 if invalid == "exp" else "wrong"})
            return httpx.Response(200, json=provider.tokens(token))
        metadata = provider.discovery()
        if userinfo is not None:
            metadata['userinfo_endpoint'] = provider.issuer + '/userinfo'
        return httpx.Response(200, json=metadata)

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


def test_verified_username_roundtrip_and_relogin(setup):
    old = profile(signin(setup, "owner"))
    assert old["username"] is None
    signed = profile(signin(setup, "owner", claims={
        "name": "Display Name", "preferred_username": "gitlab_demo"
    }, userinfo={"sub": "owner", "preferred_username": "ignored_when_signed"}))
    assert signed["id"] == old["id"]
    assert signed["name"] == "Display Name"
    assert signed["username"] == "gitlab_demo"
    assert signed["role"] == "admin"
    updated = profile(signin(setup, "owner", userinfo={
        "sub": "owner", "preferred_username": "renamed_demo"
    }))
    assert updated["id"] == old["id"]
    assert updated["username"] == "renamed_demo"
    assert updated["role"] == "admin"
    wrong_subject = profile(signin(setup, "owner", userinfo={
        "sub": "member", "preferred_username": "other_user"
    }))
    assert wrong_subject["id"] == old["id"]
    assert wrong_subject["username"] is None
    assert wrong_subject["email"] == old["email"]


def test_legacy_gitlab_nickname_sync(setup):
    original = profile(signin(setup, "owner"))
    # Legacy GitLab can advertise nickname without preferred_username.
    signed = profile(signin(setup, "owner", claims={"nickname": "legacy_gitlab"}))
    assert signed["username"] == "legacy_gitlab"
    assert signed["id"] == original["id"]
    assert signed["role"] == original["role"]
    # Some GitLab versions expose profile information only via UserInfo.
    updated = profile(signin(setup, "owner", claims={"name": None}, userinfo={
        "sub": "owner", "nickname": "renamed_gitlab", "name": "GitLab Display Name",
    }))
    assert updated["username"] == "renamed_gitlab"
    assert updated["name"] == "GitLab Display Name"
    assert updated["id"] == original["id"]
    assert updated["role"] == original["role"]
    assert updated["email"] == original["email"]
    # A valid signed nickname is not overridden by optional UserInfo.
    signed_again = profile(signin(setup, "owner", claims={"nickname": "signed_gitlab", "name": None},
        userinfo={"sub": "owner", "nickname": "different", "name": "Supplemental Name"}))
    assert signed_again["username"] == "signed_gitlab"
    assert signed_again["name"] == "Supplemental Name"


def test_legacy_gitlab_userinfo_rejects_wrong_subject(setup):
    current = profile(signin(setup, "owner", claims={"name": None}, userinfo={
        "sub": "different", "nickname": "wrong", "name": "Wrong Name",
    }))
    assert current["username"] is None
    assert current["name"] != "Wrong Name"
    assert current["role"] == "admin"


def test_realtime_tickets(setup):
    endpoint = "/v1/realtime/tickets"
    admin = signin(setup, "owner")
    user = signin(setup, "member")
    spec = {"name": "试通话", "model": "cascade"}
    app_id = admin.post("/api/me/apps", json=spec).json()["id"]
    payload = {"app_id": app_id}
    assert user.post(endpoint, json=payload).status_code == 403
    assert change(admin, profile(user), "approve").status_code == 200
    assert user.post(endpoint, json=payload).status_code == 204
    assert admin.post(endpoint, json=payload, headers={"x-csrf-token": "bad"}).status_code == 403
    other = admin.post("/api/me/apps", json={"name": "端到端", "model": "minicpm-o"}).json()
    assert admin.post(endpoint, json={"app_id": other["id"]}).status_code == 503

    engine = create_engine(setup.database_url.get_secret_value())
    sid = setup.cookie("session")
    ticket = setup.cookie("realtime")

    def issue():
        response = admin.post(endpoint, json=payload)
        assert response.status_code == 204 and not response.content
        cookie = response.headers["set-cookie"]
        assert all(flag in cookie for flag in ("Secure", "HttpOnly", "SameSite=strict", "Max-Age=30"))
        return admin.cookies[ticket], admin.cookies[sid]

    def consume(pair, origin=setup.origin):
        cookies = f"{ticket}={pair[0]}; {sid}={pair[1]}"
        socket = WebSocket({"type": "websocket", "headers": [
            (b"origin", origin.encode()), (b"cookie", cookies.encode())]}, None, None)
        with Session(engine) as db, db.begin():
            item = consume_ticket(db, setup, socket)
            return item.app.id if item else None

    try:
        old, fresh = issue(), issue()
        assert consume(old) is None
        assert consume(fresh, "https://other.test") is None
        assert consume((fresh[0], user.cookies[sid])) is None
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(consume, [fresh, fresh]))
        assert results.count(app_id) == results.count(None) == 1
        assert consume(fresh) is None

        expired = issue()
        with engine.begin() as conn:
            conn.execute(text("UPDATE realtime_tickets SET expires = now() - interval '1 minute'"))
        assert consume(expired) is None
        stale = issue()
        url = "/api/me/apps/" + app_id
        assert admin.patch(url, json=dict(spec, enabled=False, version=1)).status_code == 200
        assert admin.post(endpoint, json=payload).status_code == 409
        assert admin.patch(url, json=dict(spec, enabled=True, version=2)).status_code == 200
        assert consume(stale) is None
        logged_out = issue()
        assert admin.post("/auth/logout").is_success
        assert consume(logged_out) is None
    finally:
        engine.dispose()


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
    spec = {"name": "客服", "model": "cascade"}
    assert user.post(root, json=spec).status_code == 403
    assert change(admin, profile(user), "approve").status_code == 200
    app = user.post(root, json=spec).json()
    url = root + "/" + app["id"]
    assert user.post(root, json=spec).status_code == 409
    assert admin.get(root).json()[0]["id"] == app["id"]
    edit = dict(spec, enabled=False, version=1)
    keys = url + "/keys"
    payload = {"name": "sdk"}
    assert user.post(keys, json=dict(payload, expires_at="2020-01-01T00:00:00Z")).status_code == 422
    issued = user.post(keys, json=payload).json()
    assert issued["secret"].startswith(issued["key"]["prefix"])
    assert issued["secret"] not in user.get(keys).text
    assert issued["secret"] not in admin.get("/api/admin/audit-events").text
    assert "digest" not in user.get(keys).text
    assert admin.get(keys).json() == user.get(keys).json()
    key = keys + "/" + issued["key"]["id"]
    assert admin.patch(url, json=edit).status_code == 200
    assert user.patch(url, json=edit).status_code == 409
    assert user.post(keys, json=payload).status_code == 409
    assert user.post(key + "/rotate", json=payload).status_code == 409
    assert user.patch(url, json=dict(edit, enabled=True, version=2)).status_code == 200
    with ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(client.post, key + "/rotate", json=payload) for client in (user, admin)]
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
    assert user.get(root).json()[0]["active_keys"] == 1
    assert admin.delete(url + "?version=3").status_code == 204
    assert user.get(keys).status_code == 404
    assert user.get(root).json() == []


def test_shared_mcp_grants(setup, monkeypatch):
    from app import mcp_catalog

    async def discovery(connection, label):
        assert label == "test"
        assert connection.endpoint.get_secret_value() == "https://mcp.test/mcp?token=private-test-token"
        assert connection.authorization.get_secret_value() == "Bearer private-test-secret"
        return {"lookup": ("Lookup", '{"type":"object"}'), "search": ("Search", None)}, None

    monkeypatch.setattr(mcp_catalog, "discover_tools", discovery)
    admin = signin(setup, "owner")
    user = signin(setup, "member")
    assert change(admin, profile(user), "approve").status_code == 200
    root = "/api/admin/mcp"
    assert user.get(root).status_code == 403
    spec = {"name": "Tools", "label": "test", "endpoint": "https://mcp.test/mcp?token=private-test-token",
            "authorization": "Bearer private-test-secret", "enabled": True}
    invalid = admin.post(root, json={**spec, "endpoint": "ftp://mcp.test/private-test-token"})
    assert invalid.status_code == 422 and "private-test" not in invalid.text
    invalid = admin.post(root, json={**spec, "authorization": ["private-test-secret"]})
    assert invalid.status_code == 422 and "private-test" not in invalid.text
    created = admin.post(root, json=spec)
    assert created.status_code == 201
    server = created.json()
    url = root + "/" + server["id"]
    assert "private-test" not in created.text and "private-test" not in admin.get(root).text
    assert server["endpoint_host"] == "mcp.test" and server["has_authorization"]
    assert server["endpoint_preview"] == "https://mcp.test/******?token=********"
    assert server["authorization_preview"] == "Bearer ********"
    assert admin.patch(url, json={"name": "Tools", "label": "test", "version": server["version"],
                                  "endpoint": server["endpoint_preview"]}).status_code == 422
    assert "connections" not in admin.get(root).json()
    from app.models import McpServer
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db:
            stored = db.get(McpServer, server["id"])
            assert stored.connection_ciphertext.startswith("v1:")
            assert "private-test" not in stored.connection_ciphertext
            assert mcp_catalog.stored_connection(setup, stored).endpoint.get_secret_value() == spec["endpoint"]
            assert mcp_catalog.stored_connection(setup, stored).authorization.get_secret_value() == spec["authorization"]
    finally:
        engine.dispose()
    found = admin.post(url + "/discover")
    assert found.status_code == 200
    server = found.json()
    assert len(server["tools"]) == 2
    assert all(t["enabled"] for t in server["tools"])
    assert server["discovered_at"] and server["tools"][0]["description"] == "Lookup"
    assert server["tools"][0]["schema_json"] == '{"type":"object"}'
    tid = server["tools"][0]["id"]
    server = admin.patch(url + "/tools", json={"version": server["version"], "tool_ids": [tid]}).json()
    app = user.post("/api/me/apps", json={"name": "voice", "model": "cascade"}).json()
    grants = "/api/me/apps/" + app["id"] + "/mcp"
    assert admin.get(grants).json() == user.get(grants).json()
    assert not user.get(grants).json()["tools"][0]["selected"]
    assert user.patch(grants, json={"version": app["version"], "tool_ids": ["bad"]}).status_code == 422
    saved = user.patch(grants, json={"version": app["version"], "tool_ids": [tid]})
    assert saved.status_code == 200
    assert saved.json()["tools"][0]["selected"]
    assert user.patch(grants, json={"version": app["version"], "tool_ids": []}).status_code == 409
    metadata = {"name": "Tools", "label": "test", "enabled": True}
    server = admin.patch(url, json={**metadata, "enabled": False, "version": server["version"]}).json()
    assert server["has_authorization"]
    assert user.get(grants).json()["tools"][0]["selected"]
    assert not user.get(grants).json()["tools"][0]["available"]
    server = admin.patch(url, json={**metadata, "version": server["version"]}).json()
    assert server["has_authorization"]
    assert user.get(grants).json()["tools"][0]["available"]
    cleared = admin.patch(url + "/tools", json={"version": server["version"], "tool_ids": []})
    assert cleared.status_code == 200
    assert user.get(grants).json()["tools"] == []
    # Re-authorize then rotate the connection: old tools and grants must disappear.
    server = admin.patch(url + "/tools", json={"version": cleared.json()["version"], "tool_ids": [tid]}).json()
    assert user.patch(grants, json={"version": user.get(grants).json()["version"], "tool_ids": [tid]}).is_success
    assert admin.patch(url, json={**metadata, "version": server["version"],
                                  "endpoint": "https://replacement.test/mcp"}).status_code == 422
    changed = admin.patch(url, json={**metadata, "version": server["version"],
                                    "endpoint": "https://replacement.test/mcp", "authorization": ""})
    assert changed.is_success and changed.json()["tools"] == []
    assert changed.json()["endpoint_host"] == "replacement.test" and not changed.json()["has_authorization"]
    assert user.get(grants).json()["tools"] == []
    assert "private-test" not in admin.get("/api/admin/audit-events").text


def test_session_defaults_access_and_validation(setup):
    owner = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(owner, profile(member), "approve").is_success
    app = member.post("/api/me/apps", json={"name": "Configured", "model": "cascade"}).json()
    root = "/api/me/apps/" + app["id"]
    url = root + "/defaults"
    initial = member.get(url).json()
    assert initial["defaults"]["allow_override"] is True
    assert initial["defaults"]["instructions"] is None
    assert owner.get(url).json() == initial
    assert owner.patch(url, json={"version": app["version"] + 1, "defaults": {}}).status_code == 409
    for invalid in [{"temperature": 2.1}, {"top_k": 0}, {"max_tokens": 0},
                    {"history_turns": -1}, {"allow_override": "false"},
                    {"max_tool_rounds": 6}, {"extra_body": {"url": "https://invalid.test"}}]:
        assert member.patch(url, json={"version": app["version"], "defaults": invalid}).status_code == 422
    saved = member.patch(url, json={"version": app["version"], "defaults": {
        "instructions": "private-prompt-marker", "presence_penalty": 0.3, "temperature": 0}}).json()
    assert saved["version"] == app["version"] + 1
    assert saved["defaults"]["temperature"] == 0
    assert member.patch(url, json={"version": app["version"], "defaults": {}}).status_code == 409
    assert "private-prompt-marker" not in owner.get("/api/admin/audit-events").text
    changed = member.patch(root, json={"name": app["name"], "description": "", "enabled": True,
                                      "model": "aura", "version": saved["version"]})
    assert changed.status_code == 422
    current = member.get(url).json()
    assert current["defaults"]["presence_penalty"] == 0.3
    assert current["defaults"]["instructions"] == "private-prompt-marker"
    reset = member.patch(url, json={"version": current["version"], "defaults": {}})
    assert reset.status_code == 200
    assert reset.json()["defaults"]["instructions"] is None
    assert reset.json()["defaults"]["allow_override"] is True


def test_global_mcp_inspection_and_inherited_counts(setup, monkeypatch):
    from contextlib import asynccontextmanager
    from pathlib import Path
    from types import SimpleNamespace
    from app import mcp_catalog, mcp_executor
    calls = []

    async def discovery(connection, label):
        return {"lookup": ("Lookup", '{"type":"object"}')}, None

    @asynccontextmanager
    async def session(connection):
        assert connection.authorization.get_secret_value() == "Bearer fixture-secret"
        async def rpc(method, params, rid):
            if method == "tools/list":
                return {"tools": [{"name": "lookup", "description": "Lookup", "inputSchema": {"type": "object"}}]}
            assert method == "tools/call"
            calls.append(params)
            return {"content": [{"type": "text", "text": "fixture-secret"}]}
        yield rpc

    monkeypatch.setattr(mcp_catalog, "discover_tools", discovery)
    monkeypatch.setattr(mcp_catalog, "mcp_session", session)
    admin = signin(setup, "owner")
    one, two = signin(setup, "one"), signin(setup, "two")
    for user in (one, two):
        assert change(admin, profile(user), "approve").is_success
    root = "/api/admin/mcp"
    spec = {"name": "Global tools", "label": "global", "endpoint": "https://mcp.test/mcp?token=fixture-secret",
            "authorization": "Bearer fixture-secret"}
    for invalid in ("CAPS", "a" * 25):
        assert admin.post(root, json={**spec, "label": invalid}).status_code == 422
    assert one.post(root, json=spec).status_code == 403
    assert admin.post(root, json={**spec, "owner_id": profile(one)["id"]}).status_code == 422
    created = admin.post(root, json=spec)
    assert created.status_code == 201
    url = root + "/" + created.json()["id"]
    server = admin.post(url + "/discover").json()
    tid = server["tools"][0]["id"]
    assert admin.post(root, json={**spec, "name": "Different"}).status_code == 409
    shared = "/api/me/mcp/" + server["id"]
    listing = one.get("/api/me/mcp")
    assert listing.json()["servers"][0]["id"] == server["id"]
    assert "fixture-secret" not in listing.text and "mcp.test" not in listing.text
    rename = {"version": server["version"], "name": "Renamed"}
    assert one.patch(shared, json={**rename, "authorization": "forbidden"}).status_code == 422
    server = one.patch(shared, json=rename).json()
    assert two.get("/api/me/mcp").json()["servers"][0]["name"] == "Renamed"
    assert two.patch(shared, json=rename).status_code == 409
    inspect_url = url + "/tools/" + tid + "/inspect"
    assert two.post(inspect_url, json={"version": server["version"]}).status_code == 403
    inspected = admin.post(inspect_url, json={"version": server["version"]})
    assert inspected.is_success and inspected.json()["status"] == "schema" and not calls
    assert admin.post(inspect_url, json={"version": server["version"], "arguments_json": "{}"}).status_code == 422
    assert admin.post(inspect_url, json={"version": server["version"], "arguments_json": "[]", "confirm": True}).status_code == 422
    tested = admin.post(inspect_url, json={"version": server["version"], "arguments_json": "{}", "confirm": True})
    assert tested.is_success and tested.json()["status"] == "completed" and len(calls) == 1
    assert "fixture-secret" not in tested.text
    server = admin.patch(url + "/tools", json={"version": server["version"], "tool_ids": [tid]}).json()
    a, b = [user.post("/api/me/apps", json={"name": "App", "model": "cascade"}).json() for user in (one, two)]
    grants = lambda item: "/api/me/apps/" + item["id"] + "/mcp"
    for user, item in ((one, a), (two, b)):
        tools = user.get(grants(item)).json()["tools"]
        assert len(tools) == 1 and tools[0]["available"] and not tools[0]["selected"]
    assert {item["id"] for item in two.get("/api/me/apps").json()} == {a["id"], b["id"]}
    saved = two.patch(grants(a), json={"version": a["version"], "tool_ids": [tid]})
    assert saved.is_success
    assert next(item for item in one.get("/api/me/apps").json() if item["id"] == a["id"])["mcp_tool_count"] == 1
    assert admin.get(root).json()["servers"][0]["app_count"] == 1
    assert admin.get(root).json()["servers"][0]["tools"][0]["app_count"] == 1
    issued = one.post("/api/me/apps/" + a["id"] + "/keys", json={"name": "SDK"}).json()
    grant = SimpleNamespace(app_id=a["id"], version=saved.json()["version"], model="cascade",
                            user_id=profile(one)["id"], key_generation=0, key_id=issued["key"]["id"], session_digest=None)
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        assert set(mcp_executor.routes(engine, setup, grant)) == {"global__lookup"}
        assert admin.patch(url, json={"name": spec["name"], "label": spec["label"], "enabled": True,
                                      "owner_id": profile(two)["id"], "version": server["version"]}).status_code == 422
        issued_b = two.post("/api/me/apps/" + b["id"] + "/keys", json={"name": "SDK"}).json()
        grant_b = SimpleNamespace(app_id=b["id"], version=b["version"], model="cascade",
                                 user_id=profile(two)["id"], key_generation=0, key_id=issued_b["key"]["id"], session_digest=None)
        assert mcp_executor.routes(engine, setup, grant_b) == {}
        saved_b = two.patch(grants(b), json={"version": b["version"], "tool_ids": [tid]})
        assert saved_b.is_success
        grant_b.version = saved_b.json()["version"]
        assert set(mcp_executor.routes(engine, setup, grant_b)) == {"global__lookup"}
        path = f"/api/me/apps/{grant.app_id}/keys/{grant.key_id}"
        assert two.patch(path, json={"enabled": False}).json()["status"] == "disabled"
        assert mcp_executor.routes(engine, setup, grant) == {}
        assert one.patch(path, json={"enabled": True}).json()["status"] == "active"
        assert mcp_executor.routes(engine, setup, grant) == {}
        grant.key_generation += 1
        assert set(mcp_executor.routes(engine, setup, grant)) == {"global__lookup"}
        assert admin.get(root).json()["servers"][0]["app_count"] == 2
        server = two.patch(shared + "/tools", json={"version": server["version"], "tool_ids": []}).json()
        assert mcp_executor.routes(engine, setup, grant) == {}
        assert mcp_executor.routes(engine, setup, grant_b) == {}
    finally:
        engine.dispose()
    assert one.get("/api/me/apps").json()[0]["mcp_tool_count"] == 0
    assert two.get(grants(b)).json()["tools"] == []
    assert one.patch(path, json={"enabled": False}).is_success
    replacement = one.post(path + "/reset").json()
    assert replacement["key"]["status"] == "disabled"
    assert replacement["key"]["name"] == "SDK"
    assert replacement["secret"] != issued["secret"]
    assert one.patch(path, json={"enabled": True}).status_code == 409
    assert "fixture-secret" not in admin.get("/api/admin/audit-events").text
    next(Path(setup.provider_key_dir).glob("*.pem")).unlink()
    assert admin.post(url + "/discover").status_code == 503
    assert admin.post(root, json={**spec, "name": "Another", "label": "another"}).status_code == 503
    assert not list(Path(setup.provider_key_dir).glob("*.pem"))


def test_configuration_and_key_removal(setup):
    owner = signin(setup, "owner")
    other = signin(setup, "other")
    assert change(owner, profile(other), "approve").status_code == 200
    root = "/api/me/apps"
    schema = owner.get(root + "/model-schema").json()
    assert "temperature" in schema["profiles"]["cascade"]["parameters"]
    assert "top_k" not in schema["profiles"]["hosted_llm"]["parameters"]
    row = owner.post(root, json={"name": "V6", "model": "cascade"}).json()
    url = root + "/" + row["id"]
    patch = {"version": 1, "defaults": {"temperature": 0, "vad_mode": "server_vad",
             "overlap_policy": "listen_only", "silence_ms": 600}, "tool_ids": []}
    assert owner.patch(url + "/configuration", json=dict(patch, tool_ids=["unknown"])).status_code == 422
    assert owner.get(url + "/defaults").json()["version"] == 1
    assert other.patch(url + "/configuration", json=patch).json()["version"] == 2
    assert owner.patch(url + "/configuration", json=patch).status_code == 409
    assert owner.get(url + "/defaults").json()["defaults"]["temperature"] == 0
    for revoked in (False, True):
        issued = owner.post(url + "/keys", json={"name": "demo"}).json()
        path = url + "/keys/" + issued["key"]["id"]
        if revoked:
            assert owner.post(path + "/revoke").status_code == 200
        assert other.delete(path).status_code == 204
        assert owner.delete(path).status_code == 404
        assert owner.get(url + "/keys").json() == []
        assert owner.get(root).json()[0]["active_keys"] == 0
        audit = owner.get("/api/admin/audit-events").text
        assert "key.delete" in audit and issued["secret"] not in audit


def test_v6_turn_settings():
    from app.session_defaults import SessionPolicy
    policy = SessionPolicy("cascade", {"vad_mode": "server_vad", "silence_ms": 650,
        "overlap_policy": "listen_only", "allow_override": False, "output_audio": False,
        "video_input": False})
    event = {"type": "session.update", "session": {"turn_detection": {"type": "semantic_vad"}}}
    policy.apply(event)
    assert event["session"]["turn_detection"] == {"type": "server_vad", "create_response": True,
                                                  "silence_duration_ms": 650, "interrupt_response": False}
    assert event["session"]["modalities"] == ["text"]
    with pytest.raises(ValueError, match="video_input_disabled"):
        policy.apply({"type": "input_audio_buffer.append", "video_frames": ["frame"]})
    text = {"type": "session.update", "session": {"turn_detection": None, "modalities": ["text"]}}
    policy.apply(text)
    assert text["session"]["turn_detection"] is None


def test_existing_resources_visible_after_approval(setup):
    admin = signin(setup, "owner")
    creator = signin(setup, "creator")
    assert change(admin, profile(creator), "approve").is_success
    root = "/api/me/apps"
    app = creator.post(root, json={"name": "Existing", "model": "cascade"}).json()
    url = root + "/" + app["id"]
    server = admin.post("/api/admin/mcp", json={
        "name": "Existing MCP", "label": "existing", "endpoint": "https://mcp.test/mcp",
        "authorization": "Bearer original"}).json()
    editor = signin(setup, "editor")
    assert editor.get(root).status_code == 403
    assert editor.get("/api/me/mcp").status_code == 403
    assert change(admin, profile(editor), "approve").is_success
    assert editor.get(root).json()[0]["owner_id"] == profile(creator)["id"]
    assert editor.get("/api/me/mcp").json()["servers"][0]["id"] == server["id"]
    spec = dict(name="Edited", enabled=True, model=app["model"], version=app["version"])
    assert editor.patch(url, json=spec).is_success
    assert creator.get(root).json()[0]["name"] == "Edited"
    assert editor.get(url + "/keys").json() == []
    assert editor.get(url + "/sessions").json() == {"items": [], "total": 0}
    assert editor.delete(url + "?version=2").status_code == 204
    audit = admin.get("/api/admin/audit-events").json()
    entry = next(row for row in audit if row["action"] == "app.update")
    assert entry["actor_id"] == profile(editor)["id"]


def test_peer_key_management_audit_and_foreign_app_isolation(setup):
    from app.models import Application, Audit, User
    from sqlalchemy import select
    admin, creator, peer = (signin(setup, sub) for sub in ("owner", "creator", "peer"))
    for client in (creator, peer):
        assert change(admin, profile(client), "approve").is_success
    creator_id, peer_id = profile(creator)["id"], profile(peer)["id"]
    app = creator.post("/api/me/apps", json={"name":"shared-keys", "model":"cascade"}).json()
    root = "/api/me/apps/" + app["id"]
    issued = peer.post(root+"/keys", json={"name":"fixture"}).json()
    key = root+"/keys/"+issued["key"]["id"]
    assert peer.patch(key, json={"enabled":False}).is_success
    assert peer.patch(key, json={"enabled":True}).is_success
    replaced = peer.post(key+"/reset").json()
    replacement = root+"/keys/"+replaced["key"]["id"]
    assert peer.post(replacement+"/revoke").is_success
    assert peer.delete(replacement).status_code == 204
    assert issued["secret"] not in peer.get(root+"/keys").text
    assert replaced["secret"] not in creator.get(root+"/keys").text
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            foreign = User(issuer="https://foreign.test", subject="foreign", name="Foreign", status="active")
            db.add(foreign); db.flush()
            db.add(Application(id="foreign-app", owner_id=foreign.id, name="Foreign", description="", model="cascade"))
        foreign_root = "/api/me/apps/foreign-app"
        assert peer.get(foreign_root+"/keys").status_code == 404
        assert peer.post(foreign_root+"/keys", json={"name":"not allowed"}).status_code == 404
        assert peer.delete(foreign_root+"?version=1").status_code == 404
        assert peer.get("/api/admin/users").status_code == 403
        assert peer.delete(root+"?version=1").status_code == 204
        with Session(engine) as db:
            entries = db.scalars(select(Audit).where(Audit.action.in_(("key.create","key.disable","key.enable","key.rotate","key.revoke","key.delete","app.delete")))).all()
            relevant = [e for e in entries if app["id"] in e.after]
            assert {e.action for e in relevant} == {"key.create","key.disable","key.enable","key.rotate","key.revoke","key.delete","app.delete"}
            assert all(e.actor_id == peer_id and e.user_id == creator_id for e in relevant)
            assert all(issued["secret"] not in e.after and replaced["secret"] not in e.after for e in relevant)
    finally:
        engine.dispose()
