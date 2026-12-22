import asyncio
import json
import unittest
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock, Mock, patch

from app import gateway
from app.protocol import LLM_ACK_FIELD, SEMANTIC_INTERRUPT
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
    async def relay(self, *, confirmed=True, key=None, defaults=None, model="cascade", remote=False):
        grant = gateway.Grant("s", 1, "app", 1, model, "ws://fixture", key, None,
                              defaults=defaults or {}, asr_binding=Box() if remote else None)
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
                session = {LLM_ACK_FIELD: "local"}
                if confirmed:
                    session[SEMANTIC_INTERRUPT] = True
                yield json.dumps({"type": "session.updated", "session": session})
                await audio.wait()

        queue = iter([semantic_session(model), {"type": "input_audio_buffer.append", "audio": "AAAA"}])

        async def receive():
            event = next(queue, None)
            if event is None:
                await asyncio.Event().wait()
            return {"type": "websocket.receive", "text": json.dumps(event)}

        socket = Box(receive=receive, send_text=AsyncMock())
        trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]))
        with patch.object(gateway, "TraceWriter", return_value=trace):
            outcome = await asyncio.wait_for(gateway.relay(socket, Upstream(), None, settings(), grant), 2)
        return outcome, sent, socket

    async def test_local_head_confirmation_releases_audio(self):
        _, sent, socket = await self.relay()
        self.assertEqual([e["type"] for e in sent], ["session.update", "input_audio_buffer.append"])
        self.assertIs(sent[0]["session"]["extra_body"][SEMANTIC_INTERRUPT], True)
        client_session = json.loads(socket.send_text.await_args.args[0])["session"]
        self.assertIs(client_session[SEMANTIC_INTERRUPT], True)
        self.assertNotIn(LLM_ACK_FIELD, client_session)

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
