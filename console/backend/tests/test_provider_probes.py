import asyncio
import base64
import json
from datetime import timedelta
from threading import Thread

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app import provider_probes as probes
from app.api_binding import Binding
from app.models import Audit, ProviderModelProbe, RealtimeSession
from app.protocol import NATIVE_MODELS
from tests.test_access import setup, signin, change, profile

SIGNING = "fixture-probe-route-signing-key-32-bytes"
MAINTENANCE = "/api/admin/inference/maintenance/cascade-api"


@pytest.mark.parametrize("mode,case,expected", [
    ("text", "ok", "ok"),
    ("text", "wrong", "unexpected_text"),
    ("text", "error", "native_error"),
    ("text", "incomplete", "incomplete"),
    ("function", "ok", "ok"),
    ("function", "wrong_args", "unexpected_tool"),
    ("function", "wrong_tool", "unexpected_tool"),
    ("function", "missing", "missing_tool"),
    ("function", "wrong_response", "invalid_event"),
    ("function", "incomplete", "incomplete"),
])
def test_model_probe_uses_signed_native_stage_protocol(mode, case, expected):
    def upstream(ws):
        assert "authorization" not in ws.request.headers and "cookie" not in ws.request.headers
        initial = json.loads(ws.recv())
        session = initial["session"]
        assert initial["type"] == "session.update"
        assert session["model"] == NATIVE_MODELS["cascade-api"]
        assert session["modalities"] == ["text"] and session["max_tokens"] == 256
        assert session["extra_body"]["auto_response"] is False
        assert bool(session["tools"]) == (mode == "function")
        if mode == "function":
            assert session["tools"][0]["name"] == probes.TOOL
        token = session["extra_body"]["omniduplex_route_proof"]
        encoded, signature = token.removeprefix("odr1_").split(".")
        import hashlib
        import hmac
        from app.api_route_proof import DOMAIN
        assert hmac.compare_digest(signature, hmac.new(SIGNING.encode(),
            DOMAIN + encoded.encode(), hashlib.sha256).hexdigest())
        descriptor = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        assert descriptor["route"] == binding.worker_route
        assert descriptor["connection_ref"] == binding.connection_ref
        assert descriptor["model_id"] == binding.model_id
        ws.send(json.dumps({"type": "session.created"}))
        turn = json.loads(ws.recv())
        marker = turn["item"]["content"][0]["text"].split()[-1]
        assert marker.startswith("OD")
        assert json.loads(ws.recv())["type"] == "response.create"
        if case == "error":
            ws.send(json.dumps({"type": "error", "error": {"message": "fixture-upstream-secret"}}))
            return
        ws.send(json.dumps({"type": "response.created", "response": {"id": "resp_test"}}))
        if mode == "text":
            ws.send(json.dumps({"type": "response.text.delta", "response_id": "resp_test",
                                "delta": marker if case != "wrong" else "bad"}))
        elif case != "missing":
            rid = "resp_other" if case == "wrong_response" else "resp_test"
            name = "unknown" if case == "wrong_tool" else probes.TOOL
            args = json.dumps({"marker": "bad" if case == "wrong_args" else marker})
            ws.send(json.dumps({"type": "response.output_item.added", "response_id": rid,
                                "item": {"type": "function_call", "name": name, "call_id": "call_1"}}))
            if case not in ("wrong_tool", "wrong_response"):
                for part in (args[:5], args[5:]):
                    ws.send(json.dumps({"type": "response.function_call_arguments.delta",
                                        "response_id": rid, "call_id": "call_1", "delta": part}))
                ws.send(json.dumps({"type": "response.function_call_arguments.done", "response_id": rid,
                                    "call_id": "call_1", "name": name, "arguments": args}))
                if case != "wrong_args":
                    ws.send(json.dumps({"type": "response.output_item.done", "response_id": rid,
                                        "item": {"type": "function_call", "name": name, "call_id": "call_1",
                                                 "arguments": args}}))
        if case not in ("wrong_tool", "wrong_response", "wrong_args"):
            ws.send(json.dumps({"type": "response.done", "response": {"id": "resp_test",
                                "status": "failed" if case == "incomplete" else "completed"}}))
            # The synthetic function is observed only; no output or second turn.
            from websockets.exceptions import ConnectionClosed
            with pytest.raises(ConnectionClosed):
                ws.recv(timeout=3)

    with serve(upstream, "127.0.0.1", 0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        binding = Binding("pm_test", "pv_test", 1, 2, "test-model", "Test", "DeepSeek",
            f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime", "model:pm_test", "odm_" + "a"*60)
        thread.start()
        try:
            result = asyncio.run(probes.generate(binding, SIGNING, mode))
            assert result.code == expected
            assert "fixture-upstream-secret" not in repr(result)
            if expected == "ok":
                assert result.first_output_ms is not None
                assert result.total_ms >= result.first_output_ms
        finally:
            server.shutdown()
            thread.join(3)


def test_model_probe_permissions_drain_idempotency_and_staleness(setup, monkeypatch):
    setup.cascade_api_dynamic_upstream = "ws://api-head:8090/v1/realtime"
    setup.cascade_api_route_secret = SecretStr(SIGNING)
    setup.api_llm_resolve_token = SecretStr("fixture_private_resolver_token_32bytes")
    admin, other, member = signin(setup, "owner"), signin(setup, "owner"), signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    root = "/api/admin/providers"
    provider_spec = {"name": "DeepSeek", "base_url": "https://api.deepseek.com",
                     "api_key": "fixture-provider-secret", "enabled": True}
    response = admin.post(root, json=provider_spec)
    assert response.status_code == 201, response.text
    provider = response.json()
    provider_path = root + "/" + provider["id"]
    model_spec = {"model_id": "test-model", "alias": "Test", "kind": "llm", "enabled": True}
    response = admin.post(provider_path + "/models", json=model_spec)
    assert response.status_code == 201, response.text
    model = response.json()
    model_path = provider_path + "/models/" + model["id"]
    path = model_path + "/probes"
    body = {"id": "1"*32, "mode": "text", "confirm": True}
    calls = []
    engine = create_engine(setup.database_url.get_secret_value())

    async def generate(binding, signing_key, mode):
        calls.append((binding.id, mode))
        assert binding.id == model["id"] and signing_key == SIGNING
        with Session(engine) as db:
            row = db.scalar(select(ProviderModelProbe).where(ProviderModelProbe.id == body["id"]))
            assert row.state == "running"
            assert probes.probe_running(db, setup)

        def concurrent():
            assert other.patch(MAINTENANCE, json={"paused": False, "version": 1, "confirm": True}).json()["detail"] == "probe_in_progress"
            assert other.patch(model_path, json={**model_spec, "version": model["version"]}).json()["detail"] == "probe_in_progress"
            assert other.delete(model_path, params={"version": model["version"]}).json()["detail"] == "probe_in_progress"
            assert other.patch(provider_path, json={**provider_spec, "version": provider["version"]}).json()["detail"] == "probe_in_progress"
            assert other.post(path, json=body).json()["state"] == "running"
            assert other.post(path, json={**body, "id": "2"*32}).json()["detail"] == "probe_in_progress"
        await asyncio.to_thread(concurrent)
        return probes.Result("ok", 12, 45)

    monkeypatch.setattr(probes, "generate", generate)
    try:
        assert member.get(path).status_code == 403
        assert member.post(path, json=body).status_code == 403
        assert admin.post(path, json={**body, "confirm": False}).status_code == 422
        assert admin.post(path, json={**body, "prompt": "custom"}).status_code == 422
        assert admin.post(path, json={**body, "mode": "thinking"}).json()["detail"] == "provider_thinking_not_enabled"
        assert admin.post(path, json=body).json()["detail"] == "maintenance_draining"
        assert admin.patch(MAINTENANCE, json={"paused": True, "version": 0, "confirm": True}).is_success
        # Even after pausing, wait for already-admitted production sessions.
        with Session(engine) as db, db.begin():
            stamp = probes.database_now(db)
            db.add(RealtimeSession(id="ses_probe_guard", user_id=profile(member)["id"], app_id="historical",
                app_version=1, source="browser", model="cascade-api", started_at=stamp,
                lease_until=stamp + timedelta(minutes=1)))
        assert admin.post(path, json=body).json()["detail"] == "maintenance_draining"
        with Session(engine) as db, db.begin():
            db.delete(db.get(RealtimeSession, "ses_probe_guard"))
        response = admin.post(path, json=body)
        assert response.is_success, response.text
        result = response.json()
        assert result["state"] == "passed" and result["first_output_ms"] == 12 and result["total_ms"] == 45
        assert admin.get(path).json() == [result]
        assert admin.post(path, json=body).json() == result
        assert admin.post(path, json={**body, "mode": "function"}).json()["detail"] == "idempotency_conflict"
        assert admin.post(path, json={**body, "id": "3"*32}).json()["detail"] == "probe_cooldown"
        assert calls == [(model["id"], "text")]
        assert "fixture-provider-secret" not in response.text and "api-head" not in response.text
        with Session(engine) as db:
            assert len(list(db.scalars(select(Audit).where(
                Audit.action.in_(("provider.model.probe.request", "provider.model.probe.observe")))))) == 2
        response = admin.patch(model_path, json={**model_spec, "version": model["version"],
                                                "api_key": "fixture-rotated-model-key", "enable_thinking": True})
        assert response.is_success, response.text
        model = response.json()
        stale = admin.get(path).json()[0]
        assert stale["state"] == "stale" and stale["code"] == "route_changed"
        assert admin.post(path, json=body).json() == stale
        for mode in ("function", "tool_loop"):
            assert admin.post(path, json={"id": "4"*32, "mode": mode, "confirm": True}).json()["detail"] == "provider_thinking_tools_unsupported"
        # Expired workers cannot be reported as a successful capability probe.
        with Session(engine) as db, db.begin():
            row = db.scalar(select(ProviderModelProbe))
            row.target_ref = probes.target(probes.model_binding(db, setup, model["id"]))
            row.state = "running"
            row.deadline = probes.database_now(db) - timedelta(seconds=1)
        assert admin.get(path).json()[0]["state"] == "unknown"
        assert admin.patch(MAINTENANCE, json={"paused": False, "version": 1, "confirm": True}).is_success
        assert "fixture-rotated-model-key" not in admin.get("/api/admin/audit-events").text
    finally:
        engine.dispose()


@pytest.mark.parametrize("mode,case,expected", [
    ("tool_loop", "accepted", "ok"),
    ("tool_loop", "item_ack", "ok"),
    ("tool_loop", "rejected", "tool_result_rejected"),
    ("tool_loop", "premature", "unexpected_continuation"),
    ("tool_loop", "wrong_answer", "unexpected_continuation"),
    ("tool_loop", "repeat_tool", "unexpected_tool"),
    ("tool_loop", "wrong_response", "invalid_event"),
    ("thinking", "observed", "ok"),
    ("thinking", "not_observed", "reasoning_not_observed"),
    ("thinking", "missing_observation", "reasoning_unavailable"),
    ("thinking", "bad_answer", "unexpected_text"),
    ("thinking", "nonboolean", "reasoning_unavailable"),
])
def test_model_probe_tool_continuation_and_thinking_evidence(mode, case, expected):
    import re
    from websockets.exceptions import ConnectionClosed

    def upstream(ws):
        def send(kind, **fields):
            ws.send(json.dumps({"type": kind, **fields}))
        session = json.loads(ws.recv())["session"]
        assert session["modalities"] == ["text"]
        assert bool(session["tools"]) == (mode == "tool_loop")
        assert session["max_tokens"] == (1024 if mode == "thinking" else 256)
        send("session.created")
        text = json.loads(ws.recv())["item"]["content"][0]["text"]
        assert json.loads(ws.recv())["type"] == "response.create"
        send("response.created", response={"id": "first"})
        if mode == "thinking":
            a, b, c = map(int, re.findall(r"\d+", text))
            answer = str(a*b-c) if case != "bad_answer" else "wrong"
            send("response.output_text.delta", response_id="first", delta=answer)
            response = {"id": "first", "status": "completed"}
            if case != "missing_observation":
                value = 1 if case == "nonboolean" else case != "not_observed"
                response["metadata"] = {"vllm_omni": {"omniduplex_request_trace": {
                    "request_ref": "a"*64, "stages": {"2": {"omni_api_reasoning_observed": value}}}}}
            send("response.done", response=response)
        else:
            marker = text.split()[-1]
            send("response.output_item.added", response_id="first",
                 item={"type": "function_call", "call_id": "c1", "name": probes.TOOL})
            send("response.function_call_arguments.done", response_id="first", call_id="c1",
                 arguments=json.dumps({"marker": marker}))
            send("response.done", response={"id": "first", "status": "completed"})
            tool_event = json.loads(ws.recv())
            assert tool_event["type"] == "conversation.item.create"
            assert tool_event["item"]["type"] == "function_call_output" and tool_event["item"]["call_id"] == "c1"
            output = json.loads(tool_event["item"]["output"])["result"]
            assert output.startswith("RESULT-") and output not in text
            if case == "rejected":
                send("duplex.function_call.settled", event={"call_id": "c1", "state": "cancelled"})
            elif case == "premature":
                send("response.created", response={"id": "second"})
            else:
                # An unrelated tool acknowledgement cannot start a continuation.
                send("duplex.function_call.settled", event={"call_id": "foreign", "state": "accepted"})
                if case == "item_ack":
                    send("conversation.item.created", item={"type": "function_call_output", "call_id": "c1"})
                else:
                    send("duplex.function_call.settled", event={"call_id": "c1", "state": "accepted"})
                assert json.loads(ws.recv())["type"] == "response.create"
                send("response.created", response={"id": "second"})
                if case == "repeat_tool":
                    send("response.output_item.added", response_id="second",
                         item={"type": "function_call", "call_id": "c2", "name": probes.TOOL})
                else:
                    send("response.output_text.delta",
                         response_id="first" if case == "wrong_response" else "second",
                         delta=output if case != "wrong_answer" else marker)
                    if case != "wrong_response":
                        send("response.done", response={"id": "second", "status": "completed"})
        with pytest.raises(ConnectionClosed):
            ws.recv(timeout=3)

    with serve(upstream, "127.0.0.1", 0) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        binding = Binding("pm_test", "pv_test", 1, 2, "test-model", "Test", "Qwen",
            f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime", "model:pm_test", "odm_" + "a"*60)
        thread.start()
        try:
            result = asyncio.run(probes.generate(binding, SIGNING, mode))
            assert result.code == expected
            if expected == "ok":
                assert result.first_output_ms is not None and result.total_ms >= result.first_output_ms
            assert "RESULT-" not in repr(result)
        finally:
            server.shutdown()
            thread.join(3)
