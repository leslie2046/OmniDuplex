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
from app.config import InferenceMonitor
from app.models import RealtimeSession
from app.protocol import NATIVE_MODELS, to_native
from tests.test_access import change, profile, setup, signin, legacy_app


@pytest.fixture
def gateway(setup, monkeypatch, request):
    monkeypatch.setattr("app.gateway.CHECK_INTERVAL", 0.1)
    model = request.param
    native = NATIVE_MODELS[model]

    def upstream(ws):
        assert "authorization" not in ws.request.headers
        assert "cookie" not in ws.request.headers
        assert "x-omniduplex-user-id" not in ws.request.headers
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
    if model == "cascade":
        session["turn_detection"] = {
            "type": "semantic_vad", "create_response": True, "eagerness": "auto",
            "candidate_silence_ms": 500, "max_silence_ms": 1500, "completion_threshold": .5,
        }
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


def assert_closed(ws, *, reason=None):
    with pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_text()
    assert closed.value.code == 1008
    if reason is not None:
        assert closed.value.reason == reason


def assert_record(cfg, app_id, source, key_id=None, *, user_id=None):
    engine = create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db:
            record = db.scalars(select(RealtimeSession)).one()
            assert (record.app_id, record.app_version) == (app_id, 1)
            from app.route_identity import route_ref
            assert record.route_ref == route_ref(cfg.upstream_for(record.model))
            assert (record.source, record.key_id) == (source, key_id)
            if user_id is not None:
                assert record.user_id == user_id
            assert record.end_reason == "revoked" and record.ended_at >= record.started_at
    finally:
        engine.dispose()


@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_browser_stream(setup, gateway):
    proxy, model = gateway
    client = signin(setup, "owner")
    user_id = profile(client)["id"]
    app = legacy_app(setup, client, {"name": "voice", "model": model}).json()
    assert client.post("/v1/realtime/tickets", json={"app_id": app["id"]}).status_code == 204
    headers = {"origin": setup.origin, "cookie": "; ".join(
        f"{name}={value}" for name, value in client.cookies.items())}
    url = "/v1/realtime"
    with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(
            url, headers=dict(headers, origin="https://other.test")):
        pytest.fail("foreign origin accepted")
    other = "minicpm-o"
    with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(
            url + "?model=" + other, headers=headers.copy()):
        pytest.fail("ticket accepted for a model other than its owner's application")
    with proxy.websocket_connect(url, headers=headers.copy()) as ws:
        verify_stream(ws, model)
        with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(url, headers=headers.copy()):
            pytest.fail("ticket replay accepted")
        assert client.post("/auth/logout").status_code == 204
        assert_closed(ws, reason="revoked")
    assert_record(setup, app["id"], "browser", user_id=user_id)


@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_sdk_stream(setup, gateway):
    proxy, model = gateway
    client = signin(setup, "owner")
    app = legacy_app(setup, client, {"name": "voice", "model": model}).json()
    keys = "/api/me/apps/" + app["id"] + "/keys"
    issued = client.post(keys, json={"name": "sdk"}).json()
    key_id = issued["key"]["id"]
    assert client.get(keys).json()[0]["last_used_at"] is None
    headers = {"authorization": "Bearer " + issued["secret"]}
    url = "/v1/realtime"
    other = "minicpm-o"
    for query in ("?model=cascade-local", "?model=cascade-api", "?model=aura", f"?model={other}", f"?model={model}&model={model}", "?url=other"):
        with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(url + query, headers=headers.copy()):
            pytest.fail("invalid query accepted")
    with proxy.websocket_connect(url + "?model=" + model, headers=headers.copy()) as ws:
        verify_stream(ws, model)
        assert client.post(keys + "/" + key_id + "/revoke").status_code == 200
        assert_closed(ws)
    with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(url, headers=headers.copy()):
        pytest.fail("revoked key accepted")
    assert_record(setup, app["id"], "sdk", key_id)
    suspended = client.post(keys, json={"name": "suspend"}).json()
    path = keys + "/" + suspended["key"]["id"]
    auth = {"authorization": "Bearer " + suspended["secret"]}
    with proxy.websocket_connect(url, headers=auth.copy()) as ws:
        verify_stream(ws, model)
        assert client.patch(path, json={"enabled": False}).is_success
        assert client.patch(path, json={"enabled": True}).is_success
        assert_closed(ws)
    assert client.patch(path, json={"enabled": False}).is_success
    with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(url, headers=auth.copy()):
        pytest.fail("disabled key accepted")
    assert client.delete(path).is_success
    assert client.post(keys, json={"name": "sdk"}).status_code == 201
    usage = {row["id"]: row["last_used_at"] for row in client.get(keys).json()}
    assert usage.pop(key_id) is not None
    assert list(usage.values()) == [None]


@pytest.mark.parametrize("session", [
    {"model": "cascade-local"}, {"model": "cascade-api"}, {"model": "aura"}, {"tools": [{"type": "mcp", "server_url": "https://other.test"}]},
    {"extra_body": {"cascade_llm_base_url": "https://other.test"}}, {"tools": None},
])
def test_session_restrictions(session):
    with pytest.raises(ValueError):
        to_native(json.dumps({"type": "session.update", "session": session}))


def test_removed_pipeline_cannot_create_app(setup):
    setup.cascade_upstream = "ws://127.0.0.1:8090/v1/realtime"
    client = signin(setup, "owner")
    assert client.post("/api/me/apps", json={"name": "retired", "model": "aura"}).status_code == 422


def test_session_log_scope_and_filters(setup):
    owner = signin(setup, "owner")
    member = signin(setup, "member")
    root = "/api/me/apps"
    spec = {"name": "voice", "model": "cascade"}
    other = owner.post(root, json=spec).json()["id"]
    assert member.get(f"{root}/{other}/sessions").status_code == 403
    assert change(owner, profile(member), "approve").is_success
    app_id = member.post(root, json=spec).json()["id"]
    url = f"{root}/{app_id}/sessions"
    assert owner.get(url).json() == {"items": [], "total": 0}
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
        nonowner = owner.get(url, params={"q": "ses_00"}).json()
        assert nonowner["total"] == 1 and nonowner["items"][0]["key_name"] == "office_1"
        assert owner.get(url, params={"q": "OFFICE"}).json()["total"] == 1
    finally:
        engine.dispose()


@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_application_defaults_relay_and_revocation(setup, gateway):
    proxy, model = gateway
    client = signin(setup, "owner")
    app = client.post("/api/me/apps", json={"name": "configured", "model": model}).json()
    root = "/api/me/apps/" + app["id"]
    defaults = {"allow_override": False, "instructions": "private app prompt",
                "temperature": 0.2, "max_tokens": 512, "top_p": 0.8,
                "history_turns": 0, "max_tool_rounds": 3, "tts_speaker": "Vivian",
                "overlap_policy": "listen_only"}
    saved = client.patch(root + "/defaults", json={"version": app["version"], "defaults": defaults})
    assert saved.status_code == 200
    version = saved.json()["version"]
    assert version == app["version"] + 1
    issued = client.post(root + "/keys", json={"name": "sdk"}).json()
    headers = {"authorization": "Bearer " + issued["secret"]}
    top_key = "max_tokens"
    prefix = "cascade"

    with proxy.websocket_connect("/v1/realtime", headers=headers) as ws:
        ws.send_json({"type": "session.update", "session": {
            "model": model, "instructions": "client prompt", "temperature": 1,
            "max_tokens": 1000, "overlap_policy": "barge_in_on_speech",
            "turn_detection": {"type": "semantic_vad", "interrupt_response": True},
            "extra_body": {"cascade_history_turns": 99, "top_p": 0.9, "auto_response": False}}})
        echoed = ws.receive_json()["session"]
        assert echoed["model"] == model
        assert echoed["instructions"] == defaults["instructions"]
        assert echoed["temperature"] == 0.2 and echoed[top_key] == 512
        assert echoed["overlap_policy"] == "listen_only"
        assert echoed["turn_detection"]["interrupt_response"] is False
        assert echoed["extra_body"] == {"auto_response": False, "top_p": 0.8,
            prefix + "_history_turns": 0, prefix + "_max_tool_rounds": 3, "tts_speaker": "Vivian"}

        ws.send_json({"type": "session.update", "session": {
            "model": model, "max_tokens": 9999, "extra_body": {"tts_speaker": "other"}}})
        echoed = ws.receive_json()["session"]
        assert echoed[top_key] == 512 and echoed["extra_body"]["tts_speaker"] == "Vivian"
        assert "instructions" not in echoed  # Do not reapply all defaults to hot updates.

        updated = client.patch(root + "/defaults", json={"version": version,
            "defaults": {"allow_override": True, "temperature": 0.4, "max_tokens": 256}})
        assert updated.status_code == 200
        assert_closed(ws)

    sid = client.get(root + "/sessions").json()["items"][0]["id"]
    detail = client.get("/api/me/sessions/" + sid).json()
    snapshot = detail["parameters"]
    assert snapshot["max_tokens"] == 512 and snapshot["temperature"] == 0.2
    assert snapshot["speaker"] == "Vivian" and snapshot["overlap"] == "listen_only"
    assert "instructions" not in snapshot and "extra_body" not in snapshot

    with proxy.websocket_connect("/v1/realtime", headers=headers) as ws:
        ws.send_json({"type": "session.update", "session": {
            "model": model, "temperature": 1.5, "modalities": ["text"], "turn_detection": None}})
        echoed = ws.receive_json()["session"]
        assert echoed["temperature"] == 1.5 and echoed[top_key] == 256
        assert echoed["turn_detection"] is None

    with proxy.websocket_connect("/v1/realtime", headers=headers) as ws:
        ws.send_json({"type": "response.create"})
        assert_closed(ws)


@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_capacity_rejects_browser_without_consuming_ticket(setup, gateway):
    proxy, model = gateway
    client = signin(setup, "owner")
    assert client.patch("/api/admin/settings", json={"version":0,"site_name":"OmniDuplex",
        "auto_approve":False,"max_sessions":1}).is_success
    app = legacy_app(setup, client, {"name":"capacity","model":model}).json()
    key = client.post("/api/me/apps/"+app["id"]+"/keys",json={"name":"sdk"}).json()
    assert client.post("/v1/realtime/tickets",json={"app_id":app["id"]}).is_success
    browser_headers = {"origin":setup.origin, "cookie":"; ".join(
        f"{name}={value}" for name,value in client.cookies.items())}
    sdk_headers = {"authorization":"Bearer "+key["secret"]}
    with proxy.websocket_connect("/v1/realtime",headers=sdk_headers) as first:
        verify_stream(first,model)
        with proxy.websocket_connect("/v1/realtime",headers=browser_headers) as blocked:
            assert blocked.receive_json()["error"]["code"] == "capacity_exhausted"
            with pytest.raises(WebSocketDisconnect) as closed:
                blocked.receive_text()
            assert closed.value.code == 1013
        assert client.get("/api/admin/settings").json()["active_sessions"] == 1
        assert client.post("/api/me/apps/"+app["id"]+"/keys/"+key["key"]["id"]+"/revoke").is_success
        assert_closed(first)
    with proxy.websocket_connect("/v1/realtime",headers=browser_headers) as second:
        verify_stream(second,model)
        assert client.post("/auth/logout").is_success
        assert_closed(second)


@pytest.mark.parametrize("scope", ["service","instance"])
@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_maintenance_drains_without_disconnecting_and_blocks_new_admission(setup,gateway,scope):
    proxy,model=gateway
    if scope=="instance":
        setup.inference_monitors={"node-a":InferenceMonitor(service=model,
            profile="cascade_judge_9b",
            endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48,
            gateway_upstream=setup.upstream_for(model))}
    admin=signin(setup,"owner")
    member=signin(setup,"member")
    app=legacy_app(setup, admin, {"name":"maintenance","model":model}).json()
    key=admin.post("/api/me/apps/"+app["id"]+"/keys",json={"name":"sdk"}).json()
    sdk={"authorization":"Bearer "+key["secret"]}
    assert admin.post("/v1/realtime/tickets",json={"app_id":app["id"]}).status_code==204
    browser={"origin":setup.origin,"cookie":"; ".join(f"{k}={v}" for k,v in admin.cookies.items())}
    root="/api/admin/inference/maintenance"
    target=root+"/"+model if scope=="service" else root+"/instances/node-a"
    inventory=root if scope=="service" else root+"/instances/list"
    def state():
        return next(row for row in admin.get(inventory).json() if row["service"]==model)
    assert state()["state"]=="accepting"
    assert member.get(inventory).status_code==403
    assert member.patch(target,json={"paused":True,"version":0,"confirm":True}).status_code==403
    assert admin.patch(target,json={"paused":True,"version":0,"confirm":True},
        headers={"x-csrf-token":"wrong"}).status_code==403
    with proxy.websocket_connect("/v1/realtime",headers=sdk.copy()) as ws:
        verify_stream(ws,model)
        response=admin.patch(target,json={"paused":True,"version":0,"confirm":True})
        assert response.status_code==200,response.text
        assert response.json()["state"]=="draining"
        assert response.json()["active_sessions"]==1
        assert admin.patch(target,json={"paused":False,"version":0,"confirm":True}).status_code==409
        for headers in (sdk,browser):
            with proxy.websocket_connect("/v1/realtime",headers=headers.copy()) as blocked:
                assert blocked.receive_json()["error"]["code"]=="service_maintenance"
                with pytest.raises(WebSocketDisconnect) as closed:
                    blocked.receive_text()
                assert closed.value.code==1013
        assert admin.post("/v1/realtime/tickets",json={"app_id":app["id"]}).status_code==503
        # Existing connection continues to work while new admission is closed.
        ws.send_json({"type":"response.create"})
        assert ws.receive_json()["type"]=="response.create"
        # Deliver the disconnect while the TestClient context is still alive.
        # Exiting the context cancels its ASGI task and may interrupt cleanup.
        ws.close(code=1000)
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
        assert closed.value.code==1000
        assert state()["state"]=="gateway_drained"
    assert state()["state"]=="gateway_drained"
    assert admin.patch(target,json={"paused":False,"version":1,"confirm":True}).json()["state"]=="accepting"
    # The denied pre-existing ticket was not consumed by a rejected admission.
    with proxy.websocket_connect("/v1/realtime",headers=browser.copy()) as ws:
        verify_stream(ws,model)
    prefix="inference.maintenance" if scope=="service" else "inference.instance"
    assert admin.get("/api/admin/audit",params={"action":prefix+".pause"}).json()["total"]==1
    assert admin.get("/api/admin/audit",params={"action":prefix+".resume"}).json()["total"]==1
    if scope=="instance":
        assert next(r for r in admin.get(root).json() if r["service"]==model)["state"]=="accepting"


@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_environment_defaults_and_reset(setup, gateway, monkeypatch):
    from app.config import Settings

    # This regression specifically exercises a real inherited style override.
    monkeypatch.setattr("app.protocol.NATIVE_TTS_MODEL", "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice")
    monkeypatch.setenv("OD_SESSION_DEFAULTS", json.dumps({"cascade": {
        "temperature": 0, "top_k": -1, "tts_speaker": "Ryan", "tts_language": "English",
        "tts_instruct": "Slow", "history_turns": 0, "max_tool_rounds": 2,
        "tool_result_timeout_s": 13, "allow_override": False, "silence_ms": 620,
    }}))
    monkeypatch.setenv("OD_JUDGE_DEFAULTS", '{"temperature":0,"max_tokens":2}')
    configured = Settings(_env_file=None, **setup.model_dump(exclude={"session_defaults", "judge_defaults"}))
    setup.session_defaults = configured.session_defaults
    setup.judge_defaults = configured.judge_defaults
    proxy, model = gateway
    client = signin(setup, "owner")
    app = legacy_app(setup, client, {"name": "inherit", "model": model}).json()
    root = "/api/me/apps/" + app["id"]
    initial = client.get(root + "/defaults").json()
    assert initial["stage_defaults"]["judge"]["max_tokens"] == 2
    assert initial["service_defaults"]["temperature"] == 0
    assert initial["defaults"]["allow_override"] is False
    key = client.post(root + "/keys", json={"name": "sdk"}).json()["secret"]
    for speaker, expected in (("Vivian", "Vivian"), (None, "Ryan")):
        version = client.get(root + "/defaults").json()["version"]
        saved = client.patch(root + "/defaults", json={
            "version": version, "defaults": {"tts_speaker": speaker}})
        assert saved.json()["inherits_override"]
        with proxy.websocket_connect("/v1/realtime", headers={"authorization": "Bearer " + key}) as ws:
            ws.send_json({"type": "session.update", "session": {"model": model, "temperature": 1}})
            session = ws.receive_json()["session"]
            assert session["temperature"] == 0
            assert session["turn_detection"]["candidate_silence_ms"] == 620
            extra = session["extra_body"]
            assert extra["tts_speaker"] == expected and extra["tts_language"] == "English"
            assert extra["tts_instruct"] == "Slow"
            assert extra["cascade_history_turns"] == 0 and extra["cascade_max_tool_rounds"] == 2
            assert extra["tool_result_timeout_s"] == 13



@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_app_smart_turn_save_relay_lock_and_legacy_roundtrip(setup, gateway):
    proxy, model = gateway
    client = signin(setup, "owner")
    app = legacy_app(setup, client, {"name": "端点测试", "model": model}).json()
    root = "/api/me/apps/" + app["id"]
    auth = {"authorization": "Bearer " + client.post(root + "/keys", json={"name": "sdk"}).json()["secret"]}
    original = client.get(root + "/defaults").json()
    assert original["smart_turn_legacy"] is None
    assert original["defaults"]["smart_turn"] == {"preset": "balanced", "preset_version": "console_v1", "parameters": None}
    assert original["smart_turn_presets"]["balanced"] == original["smart_turn_saved_parameters"] == {
        "candidate_silence_ms": 500, "max_silence_ms": 1500, "completion_threshold": .5,
    }
    with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
        ws.send_json({"type": "session.update", "session": {"model": model}})
        turn = ws.receive_json()["session"]["turn_detection"]
        assert original["smart_turn_saved_parameters"].items() <= turn.items()
        assert "preset_version" not in turn
    with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
        ws.send_json({"type": "session.update", "session": {"model": model, "turn_detection": {
            "type": "semantic_vad", "candidate_silence_ms": 620, "completion_threshold": .7,
        }}})
        turn = ws.receive_json()["session"]["turn_detection"]
        assert (turn["candidate_silence_ms"], turn["max_silence_ms"], turn["completion_threshold"]) == (620, 1500, .7)
    base = {"vad_mode": "semantic_vad", "silence_ms": 700, "allow_override": False}
    legacy = client.patch(root + "/configuration", json={"version": original["version"], "defaults": base})
    assert legacy.status_code == 200
    inherited = client.get(root + "/defaults").json()
    assert inherited["defaults"]["smart_turn"] is None
    assert inherited["smart_turn_legacy"]["candidate_silence_ms"] == 700
    with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
        ws.send_json({"type": "session.update", "session": {"model": model}})
        assert ws.receive_json()["session"]["turn_detection"]["candidate_silence_ms"] == 700
    custom = {"candidate_silence_ms": 650, "max_silence_ms": 4200, "completion_threshold": .67}
    invalid = client.patch(root + "/configuration", json={"version": inherited["version"],
        "defaults": {**base, "smart_turn": {"preset": "custom", "parameters": {**custom, "max_silence_ms": 200}}}})
    assert invalid.status_code == 422
    saved = client.patch(root + "/configuration", json={"version": inherited["version"],
        "defaults": {**base, "smart_turn": {"preset": "custom", "parameters": custom}}})
    assert saved.status_code == 200
    readback = client.get(root + "/defaults").json()
    assert readback["defaults"]["smart_turn"] == {"preset": "custom", "parameters": custom}
    assert readback["defaults"]["silence_ms"] == 700
    with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
        ws.send_json({"type": "session.update", "session": {
            "model": model, "turn_detection": {"type": "semantic_vad", "completion_threshold": .1}}})
        t = ws.receive_json()["session"]["turn_detection"]
        assert all(t[key] == val for key, val in custom.items())
    reset = client.patch(root + "/configuration", json={"version": readback["version"], "defaults": base})
    assert reset.status_code == 200
    with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
        ws.send_json({"type": "session.update", "session": {"model": model}})
        t = ws.receive_json()["session"]["turn_detection"]
        assert t["candidate_silence_ms"] == 700 and "completion_threshold" not in t


def test_new_smart_turn_options_are_not_offered_or_accepted_on_e2e(setup):
    client = signin(setup, "owner")
    app = client.post("/api/me/apps", json={"name": "不确定能力", "model": "minicpm-o"}).json()
    root = "/api/me/apps/" + app["id"]
    initial = client.get(root + "/defaults").json()
    assert initial["smart_turn_presets"] is None
    assert initial["defaults"]["smart_turn"] is None
    response = client.patch(root + "/configuration", json={"version": initial["version"],
        "defaults": {"smart_turn": {"preset": "fast"}}})
    assert response.status_code == 422 and response.json()["detail"] == "unsupported_session_defaults"


@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
@pytest.mark.parametrize(("name", "old", "new"), [
    ("fast", (300, 2000), (300, 900)),
    ("balanced", (500, 3000), (500, 1500)),
    ("patient", (1500, 8000), (1000, 3000)),
])
def test_saved_preset_version_matches_view_and_actual_gateway(setup, gateway, name, old, new):
    proxy, model = gateway
    client = signin(setup, "owner")
    app = client.post("/api/me/apps", json={"name": "轮次档位版本测试", "model": model}).json()
    root = "/api/me/apps/" + app["id"]
    auth = {"authorization": "Bearer " + client.post(root + "/keys", json={"name": "sdk"}).json()["secret"]}
    for preset, timing in (({"preset": name}, old),
                           ({"preset": name, "preset_version": "console_v1"}, new)):
        current = client.get(root + "/defaults").json()
        saved = client.patch(root + "/configuration", json={"version":current["version"],"defaults":{
            "vad_mode":"semantic_vad","allow_override":False,"smart_turn":preset,
        }})
        assert saved.is_success, saved.text
        view = client.get(root + "/defaults").json()
        assert view["defaults"]["smart_turn"].get("preset_version") == preset.get("preset_version")
        expected = dict(zip(("candidate_silence_ms", "max_silence_ms", "completion_threshold"), (*timing,.5)))
        assert view["smart_turn_saved_parameters"] == expected
        with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
            ws.send_json({"type":"session.update","session":{"model":model}})
            turn = ws.receive_json()["session"]["turn_detection"]
            assert expected.items() <= turn.items()
            assert "preset_version" not in turn

def test_new_smart_turn_default_respects_unavailable_route_and_ordinary_vad(setup):
    from app.session_defaults import ServiceSessionDefaults

    for endpoint, service_mode in ((None, "semantic_vad"),
                                   ("ws://127.0.0.1:19000/v1/realtime", "server_vad")):
        setup.cascade_upstream = endpoint
        setup.session_defaults = {"cascade": ServiceSessionDefaults(vad_mode=service_mode)}
        client = signin(setup, "owner")
        created = client.post("/api/me/apps", json={"name": "默认档位测试 " + service_mode, "model": "cascade"})
        assert created.status_code == 201, created.text
        view = client.get("/api/me/apps/" + created.json()["id"] + "/defaults").json()
        assert view["service_defaults"]["vad_mode"] == service_mode
        assert view["defaults"]["smart_turn"] is None


@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_shared_playground_actor_and_private_messages(setup, gateway):
    from app.models import Application, RealtimeMessage, RealtimeSharedMessage, User

    proxy, model = gateway
    owner, visitor, bystander, pending = (signin(setup, sub) for sub in ("owner", "visitor", "stays", "pending"))
    assert change(owner, profile(visitor), "approve").is_success
    assert change(owner, profile(bystander), "approve").is_success
    visitor_id, other_id = profile(visitor)["id"], profile(bystander)["id"]
    app = legacy_app(setup, owner, {"name": "shared", "model": model}).json()
    aid = app["id"]
    path = "/api/me/apps/" + aid
    assert pending.post("/v1/realtime/tickets", json={"app_id": aid}).status_code == 403
    assert visitor.get(path + "/keys").json() == []
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            foreign = User(issuer="https://foreign.test", subject="owner", name="Outside",
                           role="user", status="active")
            db.add(foreign)
            db.flush()
            db.add(Application(id="app_foreign", owner_id=foreign.id, name="Foreign", description="", model=model))
        assert visitor.post("/v1/realtime/tickets", json={"app_id": "app_foreign"}).status_code == 404

        def connect_headers(client):
            assert client.post("/v1/realtime/tickets", json={"app_id": aid}).status_code == 204
            return {"origin": setup.origin, "cookie": "; ".join(
                f"{name}={value}" for name, value in client.cookies.items())}

        headers = connect_headers(visitor)
        with pytest.raises(WebSocketDisconnect), proxy.websocket_connect("/v1/realtime", headers={
                **headers, "X-OmniDuplex-User-Id": "spoof"}):
            pytest.fail("Browser ticket accepted an SDK identity")
        with proxy.websocket_connect("/v1/realtime", headers=headers) as a, proxy.websocket_connect(
                "/v1/realtime", headers=connect_headers(bystander)) as b:
            verify_stream(a, model)
            verify_stream(b, model)
            with Session(engine) as db:
                first = db.scalar(select(RealtimeSession).filter_by(browser_user_id=visitor_id))
                second = db.scalar(select(RealtimeSession).filter_by(browser_user_id=other_id))
                assert first and second and first.user_id == second.user_id == profile(owner)["id"]
                first_id, second_id = first.id, second.id
            first_url = f"/api/me/sessions/{first_id}"
            assert visitor.get(first_url).json()["can_read_messages"]
            assert owner.get(first_url).json()["can_read_messages"]
            assert owner.get(first_url + "/messages").json() == visitor.get(first_url + "/messages").json()
            assert bystander.get(first_url + "/messages").json() == visitor.get(first_url + "/messages").json()
            assert owner.get(first_url + "/responses").is_success
            assert visitor.post("/auth/logout").status_code == 204
            assert_closed(a, reason="revoked")
            b.send_json({"type": "response.create"})
            assert b.receive_json() == {"type": "response.create"}
        with Session(engine) as db:
            assert not db.scalar(select(RealtimeMessage.id).filter_by(session_id=first_id))
            assert db.scalar(select(RealtimeSharedMessage.content).filter_by(session_id=first_id)) == "你好"
            assert db.scalar(select(RealtimeSharedMessage.id).filter_by(session_id=second_id))
        visitor = signin(setup, "visitor")
        own_messages = visitor.get(first_url + "/messages")
        assert own_messages.json()["items"][0]["content"] == "你好"
        assert "no-store" in own_messages.headers["cache-control"]
        with Session(engine) as db, db.begin():
            db.get(Application, aid).enabled = False
        assert visitor.post("/v1/realtime/tickets", json={"app_id": aid}).status_code == 409
    finally:
        engine.dispose()


@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_sdk_connection_identity_dedupes_by_app_and_displays_default(setup, gateway):
    from app.models import RealtimeSharedMessage

    proxy, model = gateway
    owner, b, c = (signin(setup, sub) for sub in ("owner", "visitor-b", "visitor-c"))
    for browser in (b, c):
        assert change(owner, profile(browser), "approve").is_success
    aids = [legacy_app(setup, owner, {"name": name, "model": model}).json()["id"]
            for name in ("app-one", "app-two")]
    keys = [[owner.post(f"/api/me/apps/{aid}/keys", json={"name": str(i)}).json()["secret"]
             for i in range(2)] for aid in aids]
    url = "/v1/realtime"

    def browser_call(browser):
        assert browser.post("/v1/realtime/tickets", json={"app_id": aids[0]}).status_code == 204
        with proxy.websocket_connect(url, headers={"origin": setup.origin,
                "cookie": "; ".join(f"{k}={v}" for k, v in browser.cookies.items())}) as ws:
            verify_stream(ws, model)

    def sdk_call(key, *identities, query=""):
        headers = {"authorization": "Bearer " + key}
        # HTTP field names are case-insensitive; HTTPX keeps both values on the wire.
        headers.update(dict(zip(("X-OmniDuplex-User-Id", "x-omniduplex-user-id"), identities, strict=False)))
        with proxy.websocket_connect(url + query, headers=headers) as ws:
            verify_stream(ws, model)

    browser_call(b)
    browser_call(b)
    browser_call(c)
    # Numeric identity equal to Console account ID still differs.
    marker = str(profile(b)["id"])
    sdk_call(keys[0][0], marker)
    sdk_call(keys[0][1], marker)
    sdk_call(keys[0][0])
    sdk_call(keys[0][1], "defaultUser")
    for bad in ("", "a b", "x"*129):
        with pytest.raises(WebSocketDisconnect):
            sdk_call(keys[0][0], bad)
    with pytest.raises(WebSocketDisconnect):
        sdk_call(keys[0][0], "one", "two")
    with pytest.raises(WebSocketDisconnect):
        sdk_call(keys[0][0], query="?user_id=legacy-location")
    sdk_call(keys[1][0], marker)
    sdk_call(keys[1][0])
    sdk_call(keys[1][0], "different-fake-id")

    cards = {app["id"]: app for app in b.get("/api/me/apps").json()}
    assert (cards[aids[0]]["today_active_users"], cards[aids[0]]["today_sdk_default_groups"]) == (4, 1)
    assert (cards[aids[1]]["today_active_users"], cards[aids[1]]["today_sdk_default_groups"]) == (3, 1)
    dashboard = c.get("/api/me/dashboard").json()
    assert (dashboard["active_users"], dashboard["sdk_default_groups"]) == (7, 2)
    monitor = c.get(f"/api/me/apps/{aids[0]}/monitor").json()
    assert (monitor["active_users"], monitor["sdk_default_groups"]) == (4, 1)
    log = c.get(f"/api/me/apps/{aids[0]}/sessions", params={"source": "sdk"}).json()
    assert sorted(row["user_username"] or "" for row in log["items"]) == ["", "", "defaultUser", "defaultUser"]
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db:
            refs = db.scalars(select(RealtimeSession.sdk_user_ref).filter_by(app_id=aids[0], source="sdk")).all()
            assert len(refs) == 4 and refs.count(None) == 2
            assert len({v for v in refs if v}) == 1 and all(len(v) == 64 for v in refs if v)
            intro = db.scalars(select(RealtimeSession.sdk_user_ref).filter_by(app_id=aids[1], source="sdk")).all()
            assert not (set(intro) - {None}) & (set(refs) - {None})
            assert not any(ref and ref in str(dashboard) for ref in refs)
            assert not db.scalar(select(RealtimeSharedMessage.id).join(RealtimeSession).filter(RealtimeSession.source == "sdk"))
    finally:
        engine.dispose()


@pytest.mark.parametrize("browser", [False, True])
def test_direct_speech_through_authenticated_socket_and_history(setup, browser):
    from tests.test_playground_modes import browser_open, rid
    sent = []

    def upstream(ws):
        for raw in ws:
            frame = json.loads(raw)
            sent.append(frame["type"])
            if frame["type"] == "session.update":
                session = frame["session"]
                session["_omniduplex_speech_v1"] = True
                ws.send(json.dumps({"type":"session.updated", "session":session}))
            elif frame["type"] == "turn.signal":
                assert frame["event"] == "omniduplex.speech"
                assert frame["payload"] == {"request_id":"hello","text":"欢迎。","start":True,"final":True}
                for event in (
                    {"type":"response.created","response":{"id":"r","metadata":{"source":"speech","request_id":"hello"}}},
                    {"type":"response.output_audio_transcript.delta","response_id":"r","delta":"欢迎。"},
                    {"type":"response.output_audio.delta","response_id":"r","item_id":"item_r","delta":"AQAC"*32},
                    {"type":"response.done","response":{"id":"r","status":"completed"}},
                ):
                    ws.send(json.dumps(event))
            elif frame["type"] == "playback.ack":
                ws.send(json.dumps({"type":"playback.acknowledged","event":{"item_id":"item_r","committed_ms":2}}))
            elif frame["type"] == "session.close":
                ws.send(json.dumps({"type":"session.closed","reason":"client_close"}))
                return

    with serve(upstream, "127.0.0.1", 0) as server:
        setup.cascade_upstream = f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = signin(setup, "owner")
            app = legacy_app(setup, client, {"name":"voice","model":"cascade"}).json()
            root = "/api/me/apps/" + app["id"]
            if browser:
                assert client.post("/v1/realtime/tickets", json={"app_id":app["id"]}).status_code == 204
                headers = {"origin":setup.origin, "cookie":"; ".join(f"{n}={v}" for n,v in client.cookies.items())}
                initial = browser_open(rid(), "text", True)
            else:
                secret = client.post(root + "/keys", json={"name":"sdk"}).json()["secret"]
                headers = {"authorization":"Bearer " + secret}
                initial = {"type":"session.update","session":{"type":"realtime","output_modalities":["audio"]}}
            initial["session"]["playback_commit_policy"] = "ack_only"
            with TestClient(create_app(setup)) as proxy, proxy.websocket_connect("/v1/realtime", headers=headers) as ws:
                ws.send_json(initial)
                ack = ws.receive_json()
                assert ack["session"]["omniduplex_speech"] == "buffered"
                assert "_omniduplex_speech_v1" not in str(ack)
                ws.send_json({"type":"speech_text_buffer.append","request_id":"hello","text":"欢迎。","seq":0})
                assert ws.receive_json()["next_seq"] == 1
                ws.send_json({"type":"speech_text_buffer.commit","request_id":"hello","seq":1})
                assert ws.receive_json()["committed"]
                assert ws.receive_json()["state"] == "synthesizing"
                assert ws.receive_json()["type"] == "response.created"
                assert ws.receive_json()["delta"] == "欢迎。"
                assert ws.receive_json()["type"] == "response.output_audio.delta"
                done = ws.receive_json()["response"]
                assert done["metadata"] == {"source":"speech","request_id":"hello"}
                ws.send_json({"type":"playback.ack","response_id":"r","item_id":"item_r","committed_ms":2,"played_ms":2})
                assert ws.receive_json()["event"]["committed_ms"] == 2
                ws.send_json({"type":"session.close"})
                assert ws.receive_json()["type"] == "session.closed"
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_json()  # Wait for the Gateway to flush its bounded observation queue.
            assert sent == ["session.update","turn.signal","playback.ack","session.close"]
            session_id = client.get(root + "/sessions").json()["items"][0]["id"]
            url = "/api/me/sessions/" + session_id
            history = client.get(url + "/messages").json()["items"]
            assert [(m["role"],m["source"],m["content"]) for m in history] == [("assistant","speech","欢迎。")]
            trace = client.get(url + "/responses").json()["items"][0]
            assert trace["origin"] == "speech" and trace["input_ref"] is None
            timing = trace["trace_detail"]["speech"]
            assert timing["confirmed_ms"] == 2 and timing["playback_ack_ms"] is not None
            assert "欢迎" not in str(trace)
        finally:
            server.shutdown()
            thread.join(timeout=3)


@pytest.mark.parametrize("gateway", ["cascade"], indirect=True)
def test_disabled_creator_does_not_revoke_shared_key_or_peer_browser(setup, gateway):
    proxy, model = gateway
    admin, creator, peer = (signin(setup, sub) for sub in ("owner", "creator", "peer"))
    for client in (creator, peer):
        assert change(admin, profile(client), "approve").is_success
    app = legacy_app(setup, creator, {"name": "shared-runtime", "model": model}).json()
    root = "/api/me/apps/" + app["id"]
    key = peer.post(root + "/keys", json={"name": "shared"}).json()
    sdk_headers = {"authorization": "Bearer " + key["secret"]}
    def browser(client):
        assert client.post("/v1/realtime/tickets", json={"app_id": app["id"]}).status_code == 204
        return {"origin": setup.origin, "cookie": "; ".join(f"{k}={v}" for k,v in client.cookies.items())}
    with proxy.websocket_connect("/v1/realtime", headers=browser(creator)) as own, \
            proxy.websocket_connect("/v1/realtime", headers=browser(peer)) as shared, \
            proxy.websocket_connect("/v1/realtime", headers=sdk_headers) as sdk:
        for ws in (own, shared, sdk):
            verify_stream(ws, model)
        assert change(admin, profile(creator), "disable").is_success
        assert_closed(own, reason="revoked")
        assert creator.get(root + "/keys").status_code == 401
        assert peer.get(root + "/keys").json()[0]["status"] == "active"
        for ws in (shared, sdk):
            ws.send_json({"type": "response.create"})
            assert ws.receive_json() == {"type": "response.create"}
        with proxy.websocket_connect("/v1/realtime", headers=browser(peer)) as fresh:
            verify_stream(fresh, model)
        with proxy.websocket_connect("/v1/realtime", headers=sdk_headers) as fresh:
            verify_stream(fresh, model)
        assert change(admin, profile(peer), "disable").is_success
        assert_closed(shared, reason="revoked")
        sdk.send_json({"type": "response.create"})
        assert sdk.receive_json() == {"type": "response.create"}
        assert admin.post(root + "/keys/" + key["key"]["id"] + "/revoke").is_success
        assert_closed(sdk)
