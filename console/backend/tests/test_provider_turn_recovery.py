"""A real Gateway relay must not release its session lease on a failed API turn."""
import asyncio
import json
import unittest
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock, Mock, patch

from app import gateway
from app.mcp_relay import McpRelay
from app.playground_modes import NATIVE_ID, NATIVE_CAPABLE, OPEN_ACK
from app.protocol import LLM_ACK_FIELD
from app.wire_profile import WireProfile
from tests.test_playground_modes import browser_open, rid
from tests.test_shared_cascade import settings


class ProviderTurnRelay(unittest.IsolatedAsyncioTestCase):
    async def test_failed_turn_then_success_reuses_authorized_relay_and_lease(self):
        for code in ("api_asr_turn_failed", "api_llm_turn_failed", "api_tts_turn_failed",
                     "request_context_budget_exceeded", "native_tts_input_stream_closed"):
            with self.subTest(code=code):
                await asyncio.wait_for(self.exercise(code), 3)

    async def test_tts_authorization_summary_keeps_revocation(self):
        for diagnostics in (False,True):
            with self.subTest(diagnostics=diagnostics):
                await self.check_revocation(diagnostics)

    async def check_revocation(self,diagnostics):
        cfg = settings()
        grant = gateway.Grant("private-session", 1, "private-app", 1, "cascade",
                              cfg.cascade_managed_upstream, None, "private-browser",
                              tts_binding=object())
        pending = asyncio.Event()
        async def receive():
            await pending.wait()
        class Upstream:
            async def __aiter__(self):
                await pending.wait()
                yield "{}"
        socket = Box(receive=receive, send_json=AsyncMock(), send_text=AsyncMock())
        trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]), drain_latency=Mock(return_value=[]))
        with (patch.object(gateway, "TraceWriter", return_value=trace),
              patch.object(gateway, "still_authorized", side_effect=[True, False]) as check,
              patch.object(gateway, "CHECK_INTERVAL", 0.005),
              patch.object(gateway, "RENEW_SECONDS", 60),
              self.assertLogs("uvicorn.error", "DEBUG") as capture):
            result = await asyncio.wait_for(gateway.relay(socket, Upstream(), None, cfg, grant,
                WireProfile(frozenset({"performance"}) if diagnostics else frozenset())), 2)
        self.assertEqual(result, ("revoked", 1008))
        self.assertEqual(check.call_count, 2)
        rows = [v.split("API TTS gateway authorization timing ", 1)[1] for v in capture.output
                if "API TTS gateway authorization timing " in v]
        if diagnostics:
            self.assertEqual(len(rows),0)
            summaries=[json.loads(v.split("Gateway hotpath timing ",1)[1]) for v in capture.output
                       if "Gateway hotpath timing " in v]
            self.assertEqual(len(summaries),1)
            row=summaries[0]["authorization"]
        else:
            self.assertEqual(len(rows),1)
            row=json.loads(rows[0])
        self.assertEqual(row["checks_started"], 2)
        self.assertEqual(row["checks_completed"], 2)
        for phase in ("wake_lag", "run", "queue", "return"):
            self.assertGreaterEqual(row[phase + "_total_ms"], row[phase + "_max_ms"])
            self.assertGreaterEqual(row[phase + "_max_ms"], 0)
        self.assertNotIn("private-", str(row))

    async def test_failed_tool_continuation_does_not_replay_a_completed_tool(self):
        transport = Box(send=AsyncMock())
        relay = McpRelay(None, settings(), Box(key_id=None), transport, Box())
        relay.routes = {"tool":object()}
        await relay.observe(json.dumps({"type":"response.created","response":{"id":"old"}}))
        relay.calls = {"call-1":{"name":"tool","complete":True,"accepted":True,"submitted":True}}
        # This response failed before a continuation can be sent.
        await relay.observe(json.dumps({"type":"response.done","response":{"id":"old","status":"failed",
            "status_details":{"reason":"api_llm_turn_failed"}}}))
        await relay.maybe_follow()
        transport.send.assert_not_awaited()
        self.assertEqual(relay.calls, {})
        await relay.observe(json.dumps({"type":"response.created","response":{"id":"next"}}))
        await relay.observe(json.dumps({"type":"response.done","response":{"id":"next","status":"completed"}}))
        self.assertTrue(relay.done)
        self.assertFalse(relay.failed.is_set())
        transport.send.assert_not_awaited()

    async def exercise(self, code):
        cfg = settings()
        grant = gateway.Grant("test-session", 1, "test-app", 1, "cascade",
                              cfg.cascade_managed_upstream, None, "test-browser-session")
        inbound, remote, visible = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
        lease_renewed = asyncio.Event()
        loop = asyncio.get_running_loop()
        advances = []

        def renew(engine, received):
            advances.append(received.id)
            loop.call_soon_threadsafe(lease_renewed.set)
            return True

        async def receive():
            event = await inbound.get()
            if event is None:
                return {"type":"websocket.disconnect"}
            return {"type":"websocket.receive","text":json.dumps(event)}

        async def send_text(raw):
            await visible.put(json.loads(raw))

        class Upstream:
            calls = 0

            async def send(self, raw):
                event = json.loads(raw)
                if event["type"] == "session.update":
                    await remote.put({"type":"session.updated","session":{
                        LLM_ACK_FIELD:"local", NATIVE_CAPABLE:True, "modalities":["text"],
                        "metadata":{NATIVE_ID:event["event_id"]}}})
                if event["type"] == "response.create":
                    self.calls += 1
                    id_ = "turn-" + str(self.calls)
                    await remote.put({"type":"response.created","response":{"id":id_}})
                    if self.calls == 1:
                        await remote.put({"type":"error","error":{"code":code, "message":"fixture failure"}})
                        await remote.put({"type":"response.done","response":{"id":id_, "status":"failed",
                            "status_details":{"reason":code}}})
                    else:
                        await remote.put({"type":"response.output_text.delta","response_id":id_,"delta":"fixture valid"})
                        await remote.put({"type":"response.done","response":{"id":id_, "status":"completed"}})

            async def __aiter__(self):
                while True:
                    yield json.dumps(await remote.get())

        upstream = Upstream()
        socket = Box(receive=receive, send_text=send_text, send_json=visible.put)
        trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]), drain_latency=Mock(return_value=[]))
        with (patch.object(gateway, "TraceWriter", return_value=trace),
              patch.object(gateway, "still_authorized", return_value=True),
              patch.object(gateway, "renew", side_effect=renew),
              patch.object(gateway, "CHECK_INTERVAL", 0.005),
              patch.object(gateway, "RENEW_SECONDS", 0.01)):
            task = asyncio.create_task(gateway.relay(socket, upstream, None, cfg, grant))
            try:
                await inbound.put(browser_open(rid(), "text", False))
                self.assertFalse((await visible.get())[OPEN_ACK]["audio"])
                await inbound.put({"type":"response.create"})
                self.assertEqual((await visible.get())["response"]["id"], "turn-1")
                self.assertEqual((await visible.get())["error"]["code"], code)
                self.assertEqual((await visible.get())["response"]["status"], "failed")
                await lease_renewed.wait()
                self.assertTrue(advances and all(id_ == grant.id for id_ in advances))
                self.assertFalse(task.done())
                await inbound.put({"type":"response.create"})
                self.assertEqual((await visible.get())["response"]["id"], "turn-2")
                self.assertEqual((await visible.get())["delta"], "fixture valid")
                self.assertEqual((await visible.get())["response"]["status"], "completed")
                self.assertEqual(upstream.calls, 2)
                await inbound.put(None)
                self.assertEqual(await task, ("client_closed", 1000))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
