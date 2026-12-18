"""Gateway must confirm the selected backend before forwarding input."""
import asyncio
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, Mock, patch

from app.config import Settings
from app.protocol import ASR_ACK_FIELD, ASR_ROUTE_FIELD, LLM_ACK_FIELD, ROUTE_FIELD


def settings(**overrides):
    url = "ws://internal:8090/v1/realtime"
    values = dict(database_url="postgresql+psycopg://db", origin="https://example.org",
                  oidc_issuer="https://issuer.example.org", oidc_client_id="client",
                  oidc_client_secret="secret", shared_cascade=True, cascade_upstream=url,
                  cascade_api_dynamic_upstream=url, cascade_api_route_secret="x"*32,
                  api_llm_resolve_token="y"*32, mcp_executor_enabled=False)
    return Settings(_env_file=None, **{**values, **overrides})


class SharedGatewayTests(unittest.TestCase):
    def test_opt_in(self):
        self.assertTrue(settings().shared_cascade)
        self.assertTrue(settings(api_asr_enabled=True, api_asr_resolve_token="z"*32).api_asr_enabled)
        for override in (dict(shared_cascade=False), dict(cascade_upstream=None),
                         dict(api_asr_enabled=True, api_asr_resolve_token="y"*32),
                         dict(cascade_api_dynamic_upstream="ws://other:8090/v1/realtime")):
            with self.assertRaises(ValueError):
                settings(**override)

    def test_relay(self):
        for api, ack in ((False, "local"), (True, "managed"), (False, "managed"), (True, "local"), (True, None)):
            with self.subTest(api=api, ack=ack):
                asyncio.run(asyncio.wait_for(self.exercise(api, ack), 2))

    def test_api_cascade_matrix(self):
        for api in (False, True):
            for remote_asr in (False, True):
                for ack in ("managed", "local", None):
                    with self.subTest(api=api, remote_asr=remote_asr, ack=ack):
                        asyncio.run(asyncio.wait_for(self.exercise(api, ack, remote_asr), 2))

    async def exercise(self, api, ack, remote_asr=None):
        from app import gateway
        binding = NS(worker_route="managed", connection_ref="model:one", model_id="one") if api else None
        if not api and remote_asr is not None:
            binding = NS(id="local-llm", worker_route=None)
        asr = NS(worker_route="speech", connection_ref="asr:two", model_id="two") if remote_asr else None
        grant = NS(model="cascade-api" if binding else "cascade-local", id="s", key_id="k",
                   defaults={}, binding=binding, asr_binding=asr)
        sent = []
        first, second = asyncio.Event(), asyncio.Event()

        class Upstream:
            async def send(self, payload):
                sent.append(json.loads(payload))
                (first if len(sent) == 1 else second).set()

            async def __aiter__(self):
                await first.wait()
                await asyncio.sleep(0)
                session = {LLM_ACK_FIELD: ack} if ack else {}
                if asr:
                    session[ASR_ACK_FIELD] = "speech"
                yield json.dumps({"type": "session.updated", "session": session})
                await second.wait()

        frames = iter([{"type": "session.update", "session": {}}, {"type": "response.create"}])

        async def receive():
            frame = next(frames, None)
            if frame is None:
                await asyncio.Event().wait()
            return {"type": "websocket.receive", "text": json.dumps(frame)}

        socket = NS(receive=receive, send_text=AsyncMock())
        trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]))
        with patch.object(gateway, "TraceWriter", return_value=trace), patch.object(gateway, "SessionPolicy"):
            cfg = settings() if remote_asr is None else settings(api_asr_enabled=True, api_asr_resolve_token="z"*32)
            reason, _ = await gateway.relay(socket, Upstream(), None, cfg, grant)
        self.assertEqual(ASR_ROUTE_FIELD in sent[0]["session"].get("extra_body", {}), bool(remote_asr))
        self.assertEqual(ROUTE_FIELD in sent[0]["session"].get("extra_body", {}), api)
        if ack == ("managed" if api else "local"):
            self.assertEqual(reason, "upstream_closed")
            self.assertEqual(len(sent), 2)
            self.assertNotIn(LLM_ACK_FIELD, socket.send_text.call_args.args[0])
        else:
            self.assertEqual(reason, "llm_route_unconfirmed")
            self.assertEqual(len(sent), 1)


class SharedOwnershipTests(unittest.TestCase):
    def setUp(self):
        from app.shared_session import SharedSession
        self.a, self.b = SharedSession(), SharedSession()
        for guard in (self.a, self.b):
            guard.download({"type": "response.created", "response": {"id": "same"}})

    def test_tool_batch_is_local_order_independent_and_single_use(self):
        def output(cid):
            return {"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": cid, "output": "ok"}}
        for cid in ("one", "two"):
            self.a.download({"type": "response.function_call_arguments.done",
                             "response_id": "same", "call_id": cid})
        self.a.download({"type": "response.done", "response": {"id": "same", "status": "completed"}})
        with self.assertRaises(ValueError):
            self.b.upload(output("one"))
        self.assertTrue(self.a.upload(output("two")))
        self.assertFalse(self.a.upload({"type": "response.create"}))
        with self.assertRaises(ValueError):
            self.a.upload(output("two"))
        self.assertTrue(self.a.upload(output("one")))
        self.assertTrue(self.a.upload({"type": "response.create"}))
        self.assertFalse(self.a.upload({"type": "response.create"}))
        self.a.download({"type": "response.created", "response": {"id": "next"}})
        with self.assertRaises(ValueError):
            self.a.upload(output("one"))
        self.assertFalse(self.a.download({"type": "response.function_call_arguments.done",
                                          "response_id": "same", "call_id": "old"}))

    def test_cancel_and_late_frames(self):
        self.a.download({"type": "response.function_call_arguments.done",
                         "response_id": "same", "call_id": "pending"})
        self.a.upload({"type": "response.cancel"})
        with self.assertRaises(ValueError):
            self.a.upload({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": "pending", "output": "late"}})
        for kind in ("response.audio.delta", "response.output_audio.delta", "response.output_text.delta"):
            event = {"type": kind, "response_id": "same", "delta": "AA=="}
            self.assertFalse(self.a.download(event))
            self.assertTrue(self.b.download(event))
        done = {"type": "response.done", "response": {"id": "same", "status": "cancelled"}}
        self.assertTrue(self.a.download(done))
        self.assertFalse(self.a.download(done))
        self.assertFalse(self.a.download(event))
        self.a.download({"type": "response.created", "response": {"id": "next"}})
        self.assertFalse(self.a.upload({"type": "response.cancel", "response_id": "same"}))
        self.assertFalse(self.a.download(event))
        self.assertTrue(self.a.download(dict(event, response_id="next")))

    def test_cancel_before_response_created(self):
        self.a.upload({"type": "response.create"})
        self.a.upload({"type": "response.cancel"})
        self.a.download({"type": "response.created", "response": {"id": "later"}})
        self.assertFalse(self.a.download({"type": "response.audio.delta", "response_id": "later"}))

    def test_limit(self):
        with self.assertRaises(ValueError):
            settings(shared_cascade_max_sessions=0)

    def test_settlement_and_new_user_turn_cannot_revive_tools(self):
        item = {"type": "function_call", "call_id": "one"}
        event = {"type": "response.output_item.done", "response_id": "same", "item": item}
        for guard in (self.a, self.b):
            guard.download(event)
        self.a.download({"type": "duplex.function_call.settled",
                         "event": {"state": "timed_out", "call_id": "one"}})
        self.b.upload({"type": "input_audio_buffer.commit"})
        self.assertFalse(self.b.download(event))
        for guard in (self.a, self.b):
            guard.download({"type": "response.done", "response": {
                "id": "same", "status": "completed", "output": [item]}})
            with self.assertRaises(ValueError):
                guard.upload({"type": "conversation.item.create", "item": {
                    "type": "function_call_output", "call_id": "one", "output": "late"}})

    def test_cancelled_frames_never_reach_trace_or_playback(self):
        from app import gateway

        async def exercise(mcp):
            grant = NS(model="cascade-local", id="s", key_id="k", defaults={}, binding=None, asr_binding=None)
            start, cancelled = asyncio.Event(), asyncio.Event()
            queue = asyncio.Queue()
            queue.put_nowait({"type": "session.update", "session": {}})
            trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]))

            class Upstream:
                async def send(self, raw):
                    if json.loads(raw)["type"] == "response.cancel":
                        cancelled.set()
                    else:
                        start.set()

                async def __aiter__(self):
                    await start.wait()
                    yield json.dumps({"type": "session.updated", "session": {LLM_ACK_FIELD: "local"}})
                    yield json.dumps({"type": "response.created", "response": {"id": "a"}})
                    queue.put_nowait({"type": "response.cancel", "response_id": "a"})
                    await cancelled.wait()
                    late = json.dumps({"type": "response.output_audio.delta", "response_id": "a", "delta": "AA=="})
                    yield late
                    yield json.dumps({"type": "response.done", "response": {"id": "a", "status": "cancelled"}})
                    yield late
                    yield json.dumps({"type": "response.created", "response": {"id": "b"}})
                    yield late
                    yield json.dumps({"type": "response.output_audio.delta", "response_id": "b", "delta": "AQI="})

            async def receive():
                return {"type": "websocket.receive", "text": json.dumps(await queue.get())}

            socket = NS(receive=receive, send_text=AsyncMock())
            with patch.object(gateway, "TraceWriter", return_value=trace), patch(
                    "app.mcp_executor.definitions", AsyncMock(return_value=([], {}))):
                await gateway.relay(socket, Upstream(), None, settings(mcp_executor_enabled=mcp), grant)
            for events in ([json.loads(c.args[0]) for c in socket.send_text.call_args_list],
                           [c.args[0] for c in trace.observe.call_args_list]):
                self.assertEqual([e["delta"] for e in events if "delta" in e], ["AQI="])
                self.assertEqual(sum(e["type"] == "response.done" for e in events), 1)

        for enabled in (False, True):
            asyncio.run(asyncio.wait_for(exercise(enabled), 2))
