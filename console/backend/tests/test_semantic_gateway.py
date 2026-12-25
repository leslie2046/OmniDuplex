import asyncio
import json
import unittest
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock, Mock, patch

from app import gateway
from app.protocol import ASR_ACK_FIELD, ASR_ROUTE_FIELD, LLM_ACK_FIELD, SEMANTIC_INTERRUPT
from app.shared_session import SharedSession
from tests.test_shared_cascade import settings


def semantic_session(model="cascade"):
    return {
        "type": "session.update", "session": {
            "model": model, "overlap_policy": "listen_only",
            "turn_detection": {"type": "server_vad", "interrupt_response": False, "create_response": True},
            "extra_body": {SEMANTIC_INTERRUPT: True}, "modalities": ["text", "audio"],
        },
    }


class SemanticGatewayTests(unittest.IsolatedAsyncioTestCase):
    async def relay(self, *, confirmed=True, key=None, defaults=None, model="cascade", remote=False,
                    browser_voice=False, asr_confirmed=True, wrong_head=False, managed_llm=False, preflight=None):
        cfg = settings()
        upstream = "ws://fixture" if wrong_head or not remote else cfg.cascade_managed_upstream
        asr = Box(worker_route="speech", connection_ref="asr:fixture", model_id="fixture") if remote else None
        llm = Box(worker_route="llm", connection_ref="model:fixture", model_id="fixture") if managed_llm else None
        grant = gateway.Grant("s", 1, "app", 1, model, upstream, key, None,
                              defaults=defaults or {}, asr_binding=asr, binding=llm)
        sent = []
        initial = asyncio.Event()
        audio = asyncio.Event()

        class Upstream:
            async def send(self, payload):
                sent.append(json.loads(payload))
                (initial if len(sent) == 1 else audio).set()

            async def __aiter__(self):
                await initial.wait()
                await asyncio.sleep(0)
                session = {LLM_ACK_FIELD: "llm" if managed_llm else "local"}
                if asr:
                    session[ASR_ACK_FIELD] = "speech" if asr_confirmed else "wrong"
                if confirmed:
                    session[SEMANTIC_INTERRUPT] = True
                yield json.dumps({"type": "session.updated", "session": session})
                await audio.wait()
                if preflight is not None:
                    yield json.dumps(preflight)

        opening = semantic_session(model)
        if browser_voice:
            opening["session"]["extra_body"]["console_playground_mode"] = {
                "id": "pg-12345678-1234-1234-1234-123456789123", "input": "voice", "audio": True,
            }
        queue = iter([opening, {"type": "input_audio_buffer.append", "audio": "AAAA"}])

        async def receive():
            event = next(queue, None)
            if event is None:
                await asyncio.Event().wait()
            return {"type": "websocket.receive", "text": json.dumps(event)}

        socket = Box(receive=receive, send_text=AsyncMock())
        trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]), drain_latency=Mock(return_value=[]))
        self.last_trace = trace
        with patch.object(gateway, "TraceWriter", return_value=trace):
            outcome = await asyncio.wait_for(gateway.relay(socket, Upstream(), None, cfg, grant), 2)
        return outcome, sent, socket

    async def test_local_head_confirmation_releases_audio(self):
        _, sent, socket = await self.relay()
        self.assertEqual([e["type"] for e in sent], ["session.update", "input_audio_buffer.append"])
        self.assertIs(sent[0]["session"]["extra_body"][SEMANTIC_INTERRUPT], True)
        client_session = json.loads(socket.send_text.await_args.args[0])["session"]
        self.assertIs(client_session[SEMANTIC_INTERRUPT], True)
        self.assertNotIn(LLM_ACK_FIELD, client_session)

    async def test_private_semantic_preflight_event_consumed_not_forwarded(self):
        event={"type":gateway.SEMANTIC_PREFLIGHT_EVENT,"event":{"type":"omniduplex.semantic_preflight.observed",
            "input_item_id":"speech","requests":[]}}
        for remote in (False,True):
            _,_,socket=await self.relay(preflight=event,remote=remote,browser_voice=remote)
            self.assertTrue(any(call.args[0]==event for call in self.last_trace.observe.call_args_list))
            self.assertFalse(any(gateway.SEMANTIC_PREFLIGHT_EVENT in call.args[0]
                                 for call in socket.send_text.await_args_list))

    async def test_old_head_cannot_treat_semantic_as_listen_only(self):
        outcome, sent, socket = await self.relay(confirmed=False)
        self.assertEqual(outcome, ("semantic_interrupt_unavailable", 1011))
        self.assertEqual([e["type"] for e in sent], ["session.update"])
        socket.send_text.assert_not_awaited()

    async def test_unsupported_or_locked_requests_never_reach_head(self):
        for kwargs in ({"key": "external"}, {"defaults": {"allow_override": False}}, {"model": "aura"},
                       {"remote": True}, {"defaults": {"output_audio": False}}):
            with self.subTest(kwargs=kwargs):
                outcome, sent, _ = await self.relay(**kwargs)
                self.assertEqual(outcome, ("invalid_frame", 1008))
                self.assertEqual(sent, [])

    async def test_remote_asr_requires_both_route_and_semantic_head_ack(self):
        for managed_llm in (False, True):
            with self.subTest(managed_llm=managed_llm):
                _, sent, socket = await self.relay(remote=True, browser_voice=True, managed_llm=managed_llm)
                self.assertEqual([e["type"] for e in sent], ["session.update", "input_audio_buffer.append"])
                self.assertIn(ASR_ROUTE_FIELD, sent[0]["session"]["extra_body"])
                self.assertIs(sent[0]["session"]["extra_body"][SEMANTIC_INTERRUPT], True)
                self.assertNotIn(ASR_ACK_FIELD, socket.send_text.await_args.args[0])
        for flags, expected in (({"confirmed": False}, "semantic_interrupt_unavailable"),
                                ({"asr_confirmed": False}, "asr_route_unconfirmed")):
            with self.subTest(flags=flags):
                reason, sent, socket = await self.relay(remote=True, browser_voice=True, **flags)
                self.assertEqual(reason, (expected, 1011))
                self.assertEqual([e["type"] for e in sent], ["session.update"])
                socket.send_text.assert_not_awaited()

    async def test_api_key_locked_and_wrong_target_cannot_enable_remote_probe(self):
        for flags in ({"key": "external"}, {"defaults": {"allow_override": False}}, {"wrong_head": True}):
            with self.subTest(flags=flags):
                reason, sent, _ = await self.relay(remote=True, browser_voice=True, **flags)
                self.assertEqual(reason, ("invalid_frame", 1008))
                self.assertEqual(sent, [])

    def test_provisional_speech_does_not_retire_the_old_calls(self):
        guard = SharedSession()
        guard.download({"type": "response.created", "response": {"id": "old"}})
        guard.download({"type": "response.output_item.done", "response_id": "old",
                        "item": {"type": "function_call", "call_id": "still-running"}})
        guard.download({"type": "input_audio_buffer.committed", "event": {"semantic_interrupt_pending": True}})
        self.assertFalse(guard.retired)
        self.assertIn("still-running", guard.calls)
        guard.download({"type": "output_audio_buffer.cleared", "response_id": "old"})
        self.assertTrue(guard.retired)
