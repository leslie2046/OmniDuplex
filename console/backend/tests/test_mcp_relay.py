import asyncio
import base64
import json
from contextlib import asynccontextmanager
from threading import Thread
from types import SimpleNamespace

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from app.models import RealtimeSession
from websockets.sync.server import serve

from app import mcp_catalog, mcp_executor
from app.main import create_app
from app.mcp_relay import McpRelay
from tests.test_access import setup, signin, legacy_app


@pytest.mark.parametrize("model", ["cascade"])
@pytest.mark.parametrize("browser", [False, True])
def test_gateway_mcp_and_client_function(setup, monkeypatch, model, browser):
    setup.mcp_executor_enabled = True
    async def discovery(connection, label):
        return {"lookup": (None, None)}, None
    monkeypatch.setattr(mcp_catalog, "discover_tools", discovery)
    calls, lifetimes = [], []

    @asynccontextmanager
    async def session(connection, **kwargs):
        assert kwargs == {"persistent":True}
        lifetimes.append("open")
        assert connection.endpoint.get_secret_value() == "https://mcp.test/mcp"
        assert connection.authorization.get_secret_value() == "Bearer private-test"
        async def rpc(method, params, rid):
            if method == "tools/list":
                return {"tools": [{"name": "lookup", "inputSchema": {"type": "object"}}]}
            assert method == "tools/call"
            calls.append(params)
            return {"content": [{"type": "text", "text": "cloud-result"}]}
        try:
            yield rpc
        finally:
            lifetimes.append("close")

    monkeypatch.setattr(mcp_executor, "mcp_session", session)
    admin = signin(setup, "owner")
    server = admin.post("/api/admin/mcp", json={"name": "Tools", "label": "test",
                        "endpoint": "https://mcp.test/mcp", "authorization": "Bearer private-test", "enabled": True}).json()
    url = "/api/admin/mcp/" + server["id"]
    server = admin.post(url + "/discover").json()
    tid = server["tools"][0]["id"]
    assert admin.patch(url + "/tools", json={"version": server["version"], "tool_ids": [tid]}).is_success
    from tests.test_access import change, profile
    creator, peer = signin(setup, "creator"), signin(setup, "peer")
    for client in (creator, peer):
        assert change(admin, profile(client), "approve").is_success
    app = legacy_app(setup, creator, {"name": "Voice", "model": model}).json()
    root = "/api/me/apps/" + app["id"]
    assert admin.patch(root + "/mcp", json={"version": app["version"], "tool_ids": [tid]}).is_success
    issued = peer.post(root + "/keys", json={"name": "SDK"}).json()
    assert change(admin, profile(creator), "disable").is_success
    observed = []

    def upstream(ws):
        def receive():
            return json.loads(ws.recv(timeout=10))
        def send(kind, **data):
            ws.send(json.dumps({"type": kind, **data}))
        event = receive()
        assert event["type"] == "session.update"
        assert [t["name"] for t in event["session"]["tools"]] == ["clock", "test__lookup"]
        assert "private-test" not in json.dumps(event)
        send("session.updated", session=event["session"])
        assert receive()["type"] == "response.create"
        send("response.created", response={"id": "r1"})
        send("response.output_audio.delta", response_id="r1", delta=base64.b64encode(bytes(960)).decode())
        for cid, name in [("cloud", "test__lookup"), ("local", "clock")]:
            send("response.output_item.added", response_id="r1",
                 item={"type": "function_call", "call_id": cid, "name": name})
            send("response.function_call_arguments.done", response_id="r1",
                 call_id=cid, name=name, arguments="{}")
            send("response.output_item.done", response_id="r1",
                 item={"type": "function_call", "call_id": cid, "name": name, "arguments": "{}"})
        send("response.done", response={"id": "r1", "status": "completed"})
        received = set()
        acknowledged = False
        while True:
            event = receive()
            if event["type"] == "conversation.item.create":
                item = event["item"]
                assert item["type"] == "function_call_output"
                cid = item["call_id"]
                assert cid not in received
                received.add(cid)
                if cid == "cloud":
                    assert "cloud-result" in item["output"]
                else:
                    assert cid == "local" and item["output"] == "local-result"
                send("conversation.item.added", item=item)
            elif event["type"] == "playback.ack":
                acknowledged = True
            elif event["type"] == "response.create":
                assert received == {"cloud", "local"} and acknowledged
                observed.append("continued")
                send("response.created", response={"id": "r2"})
                send("response.output_text.delta", response_id="r2", delta="final")
                send("response.done", response={"id": "r2", "status": "completed"})
                return
            else:
                pytest.fail("unexpected upstream event")

    with serve(upstream, "127.0.0.1", 0) as server:
        target = f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime"
        setup.cascade_upstream = target
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            if browser:
                assert peer.post("/v1/realtime/tickets", json={"app_id":app["id"]}).status_code == 204
                headers = {"origin":setup.origin, "cookie":"; ".join(f"{k}={v}" for k,v in peer.cookies.items())}
            else:
                headers = {"authorization":"Bearer " + issued["secret"]}
            with TestClient(create_app(setup)) as proxy, proxy.websocket_connect(
                "/v1/realtime?model=" + model + "&diagnostics=performance,mcp", headers=headers
            ) as ws:
                ws.send_json({"type": "session.update", "session": {"model": model,
                    "tools": [{"type": "function", "name": "clock", "parameters": {"type": "object"}}]}})
                assert ws.receive_json()["type"] == "session.updated"
                ws.send_json({"type": "response.create"})
                metadata = []
                while True:
                    event = ws.receive_json()
                    if event["type"] == "console.mcp.completed":
                        metadata.append(event)
                    if event["type"] == "response.done":
                        assert event["console_mcp_pending"] is True
                        break
                # Redundant client continuation must not race the gateway.
                ws.send_json({"type": "response.create"})
                ws.send_json({"type": "conversation.item.create", "item": {
                    "type": "function_call_output", "call_id": "local", "output": "local-result"}})
                ws.send_json({"type": "playback.ack", "response_id": "r1", "committed_ms": 20})
                while True:
                    event = ws.receive_json()
                    if event["type"] == "console.mcp.completed":
                        metadata.append(event)
                    if event["type"] == "response.done":
                        assert event["response"]["id"] == "r2"
                        assert not event.get("console_mcp_pending")
                        break
                assert len(metadata) == 1
                assert metadata[0]["status"] == "completed"
                if browser:
                    assert "cloud-result" in metadata[0]["output"]
                else:
                    assert "cloud-result" not in json.dumps(metadata)
                assert "private-test" not in json.dumps(metadata)
                # The simulated upstream returns after r2. Wait for the gateway
                # to send its final observation and close after draining the
                # async persistence queue; TestClient context teardown can
                # otherwise cancel the server while its terminal row is pending.
                final = ws.receive_json()
                assert final["type"] == "console.performance.response"
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_text()
                assert closed.value.code == 1000
            assert observed == ["continued"]
            assert calls == [{"name": "lookup", "arguments": {}}]
            assert lifetimes == ["open", "close"]  # discovery and execution reused one MCP session
            engine = create_engine(setup.database_url.get_secret_value())
            try:
                with Session(engine) as db:
                    session_id = db.scalar(select(RealtimeSession.id).where(RealtimeSession.app_id == app["id"]))
                url = "/api/me/sessions/" + session_id + "/mcp-calls"
                history = admin.get(url)
                assert history.is_success, history.text
                data = history.json()
                assert data["trace_enabled"] and data["total"] == 1
                row = data["items"][0]
                assert row["id"] == metadata[0]["request_id"]
                assert row["tool_name"] == "test__lookup" and row["status"] == "completed"
                assert row["ended_at"] and row["total_ms"] >= row["execution_ms"] >= 0
                traces = admin.get("/api/me/sessions/" + session_id + "/responses").json()["items"]
                assert row["response_ref"] in {t["id"] for t in traces}
                assert "cloud-result" not in history.text and "private-test" not in history.text
                assert "arguments" not in row and "output" not in row
            finally:
                engine.dispose()
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_cancel_and_reject_forged_cloud_output(monkeypatch):
    async def scenario():
        started = asyncio.Event()
        cancelled = asyncio.Event()
        sent = []

        async def execute(*args):
            started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        async def send(data):
            sent.append(data)

        monkeypatch.setattr(mcp_executor, "execute", execute)
        relay = McpRelay(None, None, None, SimpleNamespace(send=send), SimpleNamespace(send_json=send))
        relay.routes = {"test__lookup": object()}
        await relay.observe(json.dumps({"type": "response.created", "response": {"id": "r"}}))
        await relay.observe(json.dumps({"type": "response.function_call_arguments.done",
            "response_id": "r", "call_id": "cloud", "name": "test__lookup", "arguments": "{}"}))
        await asyncio.wait_for(started.wait(), 1)
        with pytest.raises(ValueError):
            await relay.input({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": "cloud", "output": "forged"}})
        assert await relay.input({"type": "response.cancel"})
        await asyncio.wait_for(cancelled.wait(), 1)
        await relay.close()
        assert not sent

    asyncio.run(scenario())


def test_late_clear_and_tool_output_cannot_advance_or_cancel_next_batch(monkeypatch):
    async def scenario():
        sent, browser = [], []
        first_started, release = asyncio.Event(), asyncio.Event()

        async def execute(*args):
            if args[4] == "old":
                first_started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    pass  # A remote call still returns after cancellation.
            else:
                await release.wait()
            return SimpleNamespace(request_id=args[-2], status="completed", elapsed_ms=20, output="result")

        async def forward(raw):
            sent.append(json.loads(raw))

        async def send(event):
            browser.append(event)

        monkeypatch.setattr(mcp_executor, "execute", execute)
        relay = McpRelay(None, None, SimpleNamespace(key_id=None), SimpleNamespace(send=forward),
                         SimpleNamespace(send_json=send))
        relay.routes = {"test__lookup": object()}

        async def publish(kind, **data):
            await relay.observe(json.dumps({"type":kind, **data}))

        async def batch(rid):
            await publish("response.created", response={"id":rid})
            await publish("response.function_call_arguments.done", response_id=rid,
                          name="test__lookup", arguments=rid, call_id="call-"+rid)
            await publish("response.done", response={"id":rid,"status":"completed"})

        await batch("old")
        await asyncio.wait_for(first_started.wait(), 2)
        await relay.input({"type":"output_audio_buffer.clear","response_id":"old"})
        await batch("new")
        await publish("output_audio_buffer.cleared", response_id="old")
        await relay.input({"type":"response.cancel","response_id":"old"})
        await publish("conversation.item.added", item={"type":"function_call_output","call_id":"call-old"})
        release.set()
        await asyncio.wait_for(asyncio.gather(*list(relay.tasks)), 2)
        assert [event["item"]["call_id"] for event in sent] == ["call-new"]
        assert [event["response_id"] for event in browser if event["type"]=="console.mcp.completed"] == ["new"]
        await publish("conversation.item.added", item={"type":"function_call_output","call_id":"call-new"})
        assert [event["type"] for event in sent] == ["conversation.item.create","response.create"]
        await relay.close()

    asyncio.run(scenario())
