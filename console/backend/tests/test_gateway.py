import json
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app.main import create_app
from app.models import RealtimeSession
from app.protocol import NATIVE_MODELS, to_native
from tests.test_access import change, profile, setup, signin


@pytest.fixture
def gateway(setup, monkeypatch, request):
    monkeypatch.setattr("app.gateway.CHECK_INTERVAL", 0.1)
    model = request.param
    native = NATIVE_MODELS[model]

    def upstream(ws):
        assert "authorization" not in ws.request.headers
        assert "cookie" not in ws.request.headers
        assert parse_qs(urlsplit(ws.request.path).query) == {
            "model": [native], "duplex": ["1"], "autostart": ["0"]}
        for raw in ws:
            event = json.loads(raw)
            if event["type"] == "session.update":
                assert event["session"]["model"] == native
                event["type"] = "session.updated"
            ws.send(json.dumps(event))

    with serve(upstream, "127.0.0.1", 0) as server:
        port = server.socket.getsockname()[1]
        target = f"ws://127.0.0.1:{port}/v1/realtime"
        if model == "aura":
            setup.aura_upstream = target
        else:
            setup.cascade_upstream = target
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with TestClient(create_app(setup)) as client:
                yield client, model
        finally:
            server.shutdown()
            thread.join(timeout=3)


def verify_stream(ws, model):
    session = {"model": model, "instructions": NATIVE_MODELS[model],
               "tools": [{"type": "function", "name": "clock", "parameters": {"type": "object"}}]}
    ws.send_json({"type": "session.update", "session": session})
    assert ws.receive_json() == {"type": "session.updated", "session": session}
    audio = {"type": "input_audio_buffer.append", "audio": "AAAA"}
    ws.send_json(audio)
    assert ws.receive_json() == audio
    item = {"type": "conversation.item.create", "item": {"type": "message", "role": "user",
            "content": [{"type": "input_text", "text": "你好"}]}}
    ws.send_json(item)
    assert ws.receive_json() == item
    ws.send_json({"type": "response.create"})
    assert ws.receive_json() == {"type": "response.create"}


def assert_closed(ws):
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_text()
    assert closed.value.code == 1008


def assert_record(cfg, app_id, source, key_id=None):
    engine = create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db:
            record = db.scalars(select(RealtimeSession)).one()
            assert (record.app_id, record.app_version) == (app_id, 1)
            assert (record.source, record.key_id) == (source, key_id)
            assert record.end_reason == "revoked" and record.ended_at >= record.started_at
    finally:
        engine.dispose()


@pytest.mark.parametrize("gateway", ["cascade-local", "aura"], indirect=True)
def test_browser_stream(setup, gateway):
    proxy, model = gateway
    client = signin(setup, "owner")
    app = client.post("/api/me/apps", json={"name": "voice", "model": model}).json()
    assert client.post("/v1/realtime/tickets", json={"app_id": app["id"]}).status_code == 204
    headers = {"origin": setup.origin, "cookie": "; ".join(
        f"{name}={value}" for name, value in client.cookies.items())}
    url = "/v1/realtime"
    with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(
            url, headers=dict(headers, origin="https://other.test")):
        pytest.fail("foreign origin accepted")
    other = "aura" if model == "cascade-local" else "cascade-local"
    with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(
            url + "?model=" + other, headers=headers.copy()):
        pytest.fail("ticket accepted for a model other than its owner's application")
    with proxy.websocket_connect(url, headers=headers.copy()) as ws:
        verify_stream(ws, model)
        with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(url, headers=headers.copy()):
            pytest.fail("ticket replay accepted")
        assert client.post("/auth/logout").status_code == 204
        assert_closed(ws)
    assert_record(setup, app["id"], "browser")


@pytest.mark.parametrize("gateway", ["cascade-local", "aura"], indirect=True)
def test_sdk_stream(setup, gateway):
    proxy, model = gateway
    client = signin(setup, "owner")
    app = client.post("/api/me/apps", json={"name": "voice", "model": model}).json()
    keys = "/api/me/apps/" + app["id"] + "/keys"
    issued = client.post(keys, json={"name": "sdk"}).json()
    key_id = issued["key"]["id"]
    assert client.get(keys).json()[0]["last_used_at"] is None
    headers = {"authorization": "Bearer " + issued["secret"]}
    url = "/v1/realtime"
    other = "aura" if model == "cascade-local" else "cascade-local"
    for query in ("?model=cascade-api", f"?model={other}", f"?model={model}&model={model}", "?url=other"):
        with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(url + query, headers=headers.copy()):
            pytest.fail("invalid query accepted")
    with proxy.websocket_connect(url + "?model=" + model, headers=headers.copy()) as ws:
        verify_stream(ws, model)
        assert client.post(keys + "/" + key_id + "/revoke").status_code == 200
        assert_closed(ws)
    with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(url, headers=headers.copy()):
        pytest.fail("revoked key accepted")
    assert_record(setup, app["id"], "sdk", key_id)
    assert client.post(keys, json={"name": "sdk"}).status_code == 201
    usage = {row["id"]: row["last_used_at"] for row in client.get(keys).json()}
    assert usage.pop(key_id) is not None
    assert list(usage.values()) == [None]


@pytest.mark.parametrize("session", [
    {"model": "cascade-api"}, {"model": "aura"}, {"tools": [{"type": "mcp", "server_url": "https://other.test"}]},
    {"extra_body": {"cascade_llm_base_url": "https://other.test"}}, {"tools": None},
])
def test_session_restrictions(session):
    with pytest.raises(ValueError):
        to_native(json.dumps({"type": "session.update", "session": session}))


def test_aura_ticket_requires_its_own_upstream(setup):
    setup.cascade_upstream = "ws://127.0.0.1:8090/v1/realtime"
    client = signin(setup, "owner")
    app = client.post("/api/me/apps", json={"name": "AURA", "model": "aura"}).json()
    result = client.post("/v1/realtime/tickets", json={"app_id": app["id"]})
    assert result.status_code == 503
    assert result.json() == {"detail": "aura_unavailable"}


def test_session_log_scope_and_filters(setup):
    owner = signin(setup, "owner")
    member = signin(setup, "member")
    root = "/api/me/apps"
    spec = {"name": "voice", "model": "cascade-local"}
    other = owner.post(root, json=spec).json()["id"]
    assert member.get(f"{root}/{other}/sessions").status_code == 403
    assert change(owner, profile(member), "approve").is_success
    app_id = member.post(root, json=spec).json()["id"]
    url = f"{root}/{app_id}/sessions"
    assert owner.get(url).status_code == 404
    assert member.get(url).json() == {"items": [], "total": 0}
    issued = member.post(f"{root}/{app_id}/keys", json={"name": "office_1"}).json()
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        uid = profile(member)["id"]
        with Session(engine) as db, db.begin():
            for i in range(12):
                db.add(RealtimeSession(id=f"ses_{i:02}", user_id=uid, app_id=app_id, app_version=1,
                                       source="browser" if i else "sdk",
                                       key_id=None if i else issued["key"]["id"]))
        result = member.get(url).json()
        assert result["total"] == 12 and len(result["items"]) == 10
        assert member.get(url, params={"page": 2}).json()["items"][-1]["id"] == "ses_00"
        assert member.get(url, params={"q": "%"}).json()["total"] == 0
        assert member.get(url, params={"source": "browser", "q": "ses_00"}).json()["total"] == 0
        assert member.get(url, params={"status": "ended"}).json()["total"] == 0
        response = member.get(url, params={"q": "OFFICE", "source": "sdk", "status": "open"})
        assert response.json()["total"] == 1
        assert response.json()["items"][0]["key_name"] == "office_1"
        assert issued["key"]["prefix"] not in response.text and "key_id" not in response.text
        assert owner.get(f"{root}/{other}/sessions").json()["total"] == 0
    finally:
        engine.dispose()
