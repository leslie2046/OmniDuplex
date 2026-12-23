import asyncio
import json
import unittest
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from app import gateway
from app.playground_modes import ERROR, START, NATIVE_CAPABLE, NATIVE_ID, OPEN_ACK, UPDATE, PlaygroundModes
from app.protocol import LLM_ACK_FIELD
from app.session_defaults import SessionDefaults
from tests.test_shared_cascade import settings


def rid():
    return "pg-" + str(uuid4())


def browser_open(key, input_mode, audio):
    return {"type": "session.update", "session": {
        "modalities": ["text", "audio"] if audio else ["text"],
        "turn_detection": None if input_mode == "text" else {"type": "server_vad"},
        "extra_body": {START: {"id": key, "input": input_mode, "audio": audio}},
    }}


class GatewayModes(unittest.IsolatedAsyncioTestCase):
    async def test_full_gateway_independent_input_and_output_with_native_ack(self):
        for input_mode, initial_audio in (("text", False), ("text", True), ("voice", False), ("voice", True)):
            with self.subTest(input=input_mode, audio=initial_audio):
                await asyncio.wait_for(self.exercise(input_mode, initial_audio), timeout=2)

    async def exercise(self, input_mode, initial_audio):
        grant = gateway.Grant("s", 1, "app", 1, "cascade", "ws://fixture", None, "session", defaults={})
        client, native, outgoing = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
        messages, synthesis = [], []
        applied_audio = initial_audio
        local_tts = {"tts_speaker": "Serena", "tts_instruct": "温柔朗读"}
        applied_tts = {}
        first, change = rid(), rid()
        response_number = 0

        async def receive():
            event = await client.get()
            if event is None:
                return {"type": "websocket.disconnect"}
            return {"type": "websocket.receive", "text": json.dumps(event)}

        class Upstream:
            async def send(self, wire):
                nonlocal applied_audio, response_number
                event = json.loads(wire)
                messages.append(event)
                if event["type"] == "session.update":
                    session = event["session"]
                    expected_audio = event["event_id"] == first and initial_audio or event["event_id"] == change and not initial_audio
                    self.assertion(session, expected_audio)
                    applied_audio = expected_audio
                    extra = session.get("extra_body", {})
                    if event["event_id"] == first:
                        applied_tts.update({key: extra[key] for key in local_tts})
                    else:
                        assert not local_tts.keys() & extra.keys(), "output update must not overwrite TTS options"
                    if event["event_id"] == change:
                        # An unmatched previous event must not complete the current request.
                        await native.put({
                            "type": "session.updated", "session": {
                                LLM_ACK_FIELD: "local", "modalities": ["text", "audio"] if initial_audio else ["text"],
                                "metadata": {NATIVE_ID: first}, NATIVE_CAPABLE: True,
                            },
                        })
                    await native.put({"type": "session.updated", "session": {
                        LLM_ACK_FIELD: "local", "modalities": session["modalities"],
                        "metadata": session["metadata"], NATIVE_CAPABLE: True,
                    }})
                if event["type"] == "response.create":
                    response_number += 1
                    response_id = f"demo-{response_number}"
                    if applied_audio:
                        synthesis.append(dict(applied_tts))
                    await native.put({"type": "response.created", "response": {"id": response_id}})
                    await native.put({"type": "response.done", "response": {"id": response_id, "status": "completed"}})

            @staticmethod
            def assertion(session, audio):
                assert session["modalities"] == (["text", "audio"] if audio else ["text"])
                assert set(session["metadata"]) == {NATIVE_ID}
                assert START not in session.get("extra_body", {})

            async def __aiter__(self):
                while True:
                    yield json.dumps(await native.get())

        async def text(wire):
            await outgoing.put(json.loads(wire))

        socket = Box(receive=receive, send_text=text, send_json=outgoing.put)
        trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]))
        with patch.object(gateway, "TraceWriter", return_value=trace):
            task = asyncio.create_task(gateway.relay(socket, Upstream(), None, settings(), grant))
            try:
                initial = browser_open(first, input_mode, initial_audio)
                initial["session"]["extra_body"].update(local_tts)
                await client.put(initial)
                a = await outgoing.get()
                self.assertEqual(a[OPEN_ACK], {"request_id": first, "audio": initial_audio, "can_update": True})
                self.assertNotIn(NATIVE_ID, json.dumps(a))
                self.assertEqual(messages[0]["session"]["turn_detection"] is None, input_mode == "text")
                if input_mode == "voice":
                    await client.put({"type": "input_audio_buffer.append", "audio": "AAAA"})
                await client.put({"type": "response.create"})
                self.assertEqual((await outgoing.get())["type"], "response.created")
                self.assertEqual((await outgoing.get())["type"], "response.done")
                self.assertEqual(len(synthesis), int(initial_audio))
                await client.put({"type": UPDATE, "request_id": change, "audio": not initial_audio})
                stale = await outgoing.get()
                self.assertNotIn(OPEN_ACK, stale)
                b = await outgoing.get()
                self.assertEqual(b[OPEN_ACK], {"request_id": change, "audio": not initial_audio, "can_update": True})
                self.assertNotIn("turn_detection", messages[-1]["session"])
                await client.put({"type": UPDATE, "request_id": change, "audio": initial_audio})
                self.assertEqual((await outgoing.get())["type"], ERROR)
                await client.put({"type": "response.create"})
                self.assertEqual((await outgoing.get())["type"], "response.created")
                self.assertEqual((await outgoing.get())["type"], "response.done")
                self.assertEqual(synthesis, [local_tts])
                await client.put(None)
                self.assertEqual(await task, ("client_closed", 1000))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def bridge(self, **kwargs):
        return PlaygroundModes(browser=kwargs.pop("browser", True), cascade=kwargs.pop("cascade", True),
                               local_cascade=kwargs.pop("local_cascade", True), defaults=SessionDefaults(**kwargs))

    def confirm(self, b, key, audio, capable=True, **fields):
        return b.reconcile({"type": "session.updated", "session": {
            NATIVE_CAPABLE: capable, "metadata": {NATIVE_ID: key}, "modalities": ["text", "audio"] if audio else ["text"], **fields,
        }})

    def test_locked_output_applies_identically_in_both_input_modes(self):
        for mode in ("text", "voice"):
            for locked_audio in (True, False):
                b, key = self.bridge(allow_override=False, output_audio=locked_audio), rid()
                command = browser_open(key, mode, not locked_audio)
                b.initial(command)
                self.assertEqual("audio" in command["session"]["modalities"], locked_audio)
                self.assertFalse(self.confirm(b, key, locked_audio)[OPEN_ACK]["can_update"])
                self.assertEqual(b.next_output({"type": UPDATE, "request_id": rid(), "audio": not locked_audio})["type"], ERROR)

    def test_remote_old_semantic_and_unconfirmed_do_not_open_hot_mode(self):
        for route, capable, extras in (
            (False, True, {}), (True, False, {}), (True, True, {"omniduplex_semantic_interrupt": True}),
        ):
            b, key = self.bridge(local_cascade=route), rid()
            b.initial(browser_open(key, "text", False))
            self.assertFalse(self.confirm(b, key, False, capable, **extras)[OPEN_ACK]["can_update"])
        b = self.bridge()
        b.initial(browser_open(rid(), "text", False))
        with self.assertRaises(ValueError):
            b.validate_input({"type": "input_audio_buffer.append", "audio": "AAAA"})
        self.assertEqual(b.next_output({"type": UPDATE, "request_id": rid(), "audio": True})["type"], ERROR)
        for options, opened in ((dict(browser=False), False), ({}, True),
                                (dict(cascade=False), False),
                                (dict(allow_override=False, output_text=False), False)):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.bridge(**options).initial(browser_open(rid(), "text", True), already_open=opened)

    def test_only_own_error_releases_pending(self):
        b, key, change = self.bridge(), rid(), rid()
        b.initial(browser_open(key, "voice", True))
        self.confirm(b, key, True)
        b.next_output({"type": UPDATE, "request_id": change, "audio": False})
        self.assertEqual(b.reconcile({"type": "error", "error": {"event_id": rid()}})["type"], "error")
        e = b.reconcile({"type": "error", "error": {"event_id": change}})
        self.assertEqual((e["type"], e["request_id"], b.audio), (ERROR, change, True))
