import asyncio
import json
import unittest
from itertools import product
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from app import gateway
from app.playground_modes import ERROR, START, NATIVE_CAPABLE, NATIVE_ID, NATIVE_OUTPUT_ONLY, OPEN_ACK, UPDATE, NATIVE_TURN, TURN_ACK, PlaygroundModes
from app.protocol import ASR_ACK_FIELD, ASR_ROUTE_FIELD, LLM_ACK_FIELD, ROUTE_FIELD, SEMANTIC_INTERRUPT
from app.api_route_proof import TTS_ACK_FIELD, TTS_ROUTE_FIELD, TTS_WIRE_PARAMETERS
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
    async def test_turn_override_adopted_for_local_and_api_asr_and_output_hot_switch(self):
        for (asr, llm, tts), mode, semantic, audio in product(
            product((False, True), repeat=3), ("server_vad", "semantic_vad"),
            (None, "app", "override"), (False, True),
        ):
            turn = ({"type": mode, "silence_duration_ms": 640} if mode == "server_vad" else
                    {"type": mode, "candidate_silence_ms": 300, "max_silence_ms": 900, "completion_threshold": .65})
            with self.subTest(asr=asr, llm=llm, tts=tts, turn=mode, semantic=semantic, audio=audio):
                await asyncio.wait_for(self.exercise("voice", audio, api_asr=asr, api_llm=llm, api_tts=tts,
                                                     semantic=semantic, output_only=True, turn=turn), timeout=2)

    async def test_turn_override_rejects_unconfirmed_before_audio(self):
        for api_asr, requested, wrong in product((False,True), (
            {"type":"server_vad","silence_duration_ms":640},
            {"type":"semantic_vad","candidate_silence_ms":1000,"max_silence_ms":3000,"completion_threshold":.5}),
            (None, {"type":"server_vad","silence_duration_ms":500})):
            with self.subTest(asr=api_asr, requested=requested, wrong=wrong):
                await asyncio.wait_for(self.exercise("voice", True, api_asr=api_asr,
                    output_only=True, turn=requested, wrong_turn=True, wrong_turn_value=wrong), 2)

    def test_turn_override_rejects_locked_text_sdk_unmanaged_and_invalid_numbers(self):
        good = {"type": "semantic_vad", "candidate_silence_ms": 300, "max_silence_ms": 900, "completion_threshold": .5}
        for browser, cascade, allowed, route, mode, value in (
            (False, True, True, True, "voice", good),
            (True, False, True, True, "voice", good),
            (True, True, False, True, "voice", good),
            (True, True, True, False, "voice", good),
            (True, True, True, True, "text", good),
            (True, True, True, True, "voice", {**good, "max_silence_ms": 299}),
            (True, True, True, True, "voice", {**good, "completion_threshold": True}),
            (True, True, True, True, "voice", {"type": "server_vad", "silence_duration_ms": 8001}),
            (True, True, True, True, "voice", {"type": "semantic_vad", "candidate_silence_ms": 300}),
        ):
            m = PlaygroundModes(browser=browser, cascade=cascade, defaults=SessionDefaults(allow_override=allowed), turn_route=route)
            request = browser_open(rid(), mode, True)
            request["session"]["extra_body"][START]["turn"] = value
            with self.subTest(browser=browser, cascade=cascade, allowed=allowed, route=route, mode=mode, value=value):
                with self.assertRaises(ValueError):
                    m.initial(request)

    async def test_full_gateway_independent_input_and_output_with_native_ack(self):
        for input_mode, initial_audio in (("text", False), ("text", True), ("voice", False), ("voice", True)):
            with self.subTest(input=input_mode, audio=initial_audio):
                await asyncio.wait_for(self.exercise(input_mode, initial_audio), timeout=2)

    async def test_routed_gateway_keeps_admitted_stages_and_temporary_tts_on_hot_change(self):
        for api_asr, api_llm, api_tts in product((False, True), repeat=3):
            if not any((api_asr, api_llm, api_tts)):
                continue
            for initial_audio in (False, True):
                for input_mode in ("text", "voice"):
                    with self.subTest(asr=api_asr, llm=api_llm, tts=api_tts, audio=initial_audio, input=input_mode):
                        await asyncio.wait_for(self.exercise(input_mode, initial_audio, api_asr, api_llm, api_tts), timeout=2)

    async def test_semantic_output_only_keeps_local_and_signed_provider_bindings(self):
        for asr, llm, tts in product((False, True), repeat=3):
            for semantic, audio in product(("app", "override"), (False, True)):
                with self.subTest(asr=asr, llm=llm, tts=tts, semantic=semantic, audio=audio):
                    await asyncio.wait_for(self.exercise("voice", audio, asr, llm, tts,
                                                        semantic=semantic, output_only=True), 2)

    def test_initial_text_output_needs_a_negotiated_voice_playground(self):
        defaults = {"overlap_policy": "semantic_interrupt", "vad_mode": "semantic_vad"}
        raw = {"type":"session.update", "session":{"modalities":["text"], "turn_detection":{"type":"server_vad"}}}
        with self.assertRaisesRegex(ValueError, "semantic_interrupt_route_unavailable"):
            gateway.SessionPolicy("cascade", defaults).apply(raw, semantic_route=True)
        gateway.SessionPolicy("cascade", defaults).apply(raw, semantic_route=True, playground_voice_input=True)
        self.assertTrue(raw["session"]["extra_body"][SEMANTIC_INTERRUPT])
        self.assertEqual(raw["session"]["modalities"], ["text"])
        self.assertEqual(raw["session"]["playback_commit_policy"], "ack_only")

    async def test_new_output_only_routes_both_input_modes_and_starting_outputs(self):
        for mode, audio in product(("voice", "text"), (False, True)):
            with self.subTest(mode=mode, audio=audio):
                await asyncio.wait_for(self.exercise(mode, audio, True, True, True, output_only=True), 2)

    async def test_hot_ack_with_changed_tts_route_closes_without_claiming_success(self):
        await asyncio.wait_for(self.exercise("text", True, api_tts=True, wrong_tts_ack=True), timeout=2)

    async def test_routed_old_head_declines_output_change_without_sending_it(self):
        await asyncio.wait_for(self.exercise("text", False, api_asr=True, api_llm=True,
                                             api_tts=True, old_head=True), timeout=2)

    async def test_default_dedicated_local_gateway(self):
        await asyncio.wait_for(self.exercise("text", False, dedicated=True), timeout=2)

    async def test_small_local_tts_accepts_voice_without_style_and_rejects_unsupported_style(self):
        # Same actual gateway relay and hot-output assertions as the existing
        # 1.7B matrix; only the selected model's real capability changes.
        await asyncio.wait_for(self.exercise("voice", True, output_only=True, local_size="0.6B"), 2)
        await asyncio.wait_for(self.exercise("voice", True, local_size="0.6B", reject_style=True), 2)

    async def exercise(self, input_mode, initial_audio, api_asr=False, api_llm=False, api_tts=False,
                       wrong_tts_ack=False, old_head=False, dedicated=False, semantic=None, output_only=False, turn=None, wrong_turn=False, wrong_turn_value=None,
                       local_size="1.7B", reject_style=False):
        llm = Box(id="llm", worker_route="managed", connection_ref="model:f", model_id="f") if api_llm else None
        asr = Box(worker_route="speech", connection_ref="asr:f", model_id="f") if api_asr else None
        tts = Box(worker_route="odt_"+"e"*60, connection_ref="tts:f", model_id="f") if api_tts else None
        defaults = {"overlap_policy": "semantic_interrupt", "vad_mode": "semantic_vad"} if semantic == "app" else {}
        if turn:
            defaults.update(vad_mode="semantic_vad", silence_ms=500,
                            smart_turn={"preset": "balanced", "preset_version": "console_v1"})
        grant = gateway.Grant("s", 1, "app", 1, "cascade", settings().cascade_managed_upstream, None, "session", defaults=defaults,
                              binding=llm, asr_binding=asr, tts_binding=tts, tts_parameters={"voice":"default"},
                              tts_profile=(Box(), "fixture") if api_tts else None)
        bound_options = {"voice":"temporary", "speed_ratio":1.1}
        proof_fields = {LLM_ACK_FIELD:llm.worker_route if llm else "local"}
        if asr:
            proof_fields[ASR_ACK_FIELD] = asr.worker_route
        if tts:
            proof_fields[TTS_ACK_FIELD] = tts.worker_route
        if semantic:
            proof_fields[SEMANTIC_INTERRUPT] = True
        capabilities = {} if old_head else {NATIVE_CAPABLE: True}
        if output_only:
            capabilities[NATIVE_OUTPUT_ONLY] = True
        client, native, outgoing = asyncio.Queue(), asyncio.Queue(), asyncio.Queue()
        messages, synthesis = [], []
        applied_audio = initial_audio
        local_tts = {"tts_speaker": "Serena"}
        if local_size == "1.7B" or reject_style:
            local_tts["tts_instruct"] = "温柔朗读"
        applied_tts = {}
        first, change, reverse = rid(), rid(), rid()
        response_number = 0
        outgoing_created = asyncio.Event()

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
                    expected_audio = not initial_audio if event["event_id"] == change else initial_audio
                    self.assertion(session, expected_audio, output_only and event["event_id"] != first)
                    expected_routes = {ROUTE_FIELD:api_llm, ASR_ROUTE_FIELD:api_asr, TTS_ROUTE_FIELD:api_tts}
                    extra = session.get("extra_body", {})
                    if event["event_id"] == first:
                        for field, expected in expected_routes.items():
                            assert (field in extra) == expected
                        if api_tts:
                            assert extra.get(TTS_WIRE_PARAMETERS) == bound_options
                        assert bool(extra.get(SEMANTIC_INTERRUPT)) == bool(semantic)
                        if turn:
                            effective = session["turn_detection"]
                            assert all(effective[k] == v for k, v in turn.items()), effective
                            assert effective["interrupt_response"] is (not semantic), effective
                            assert effective["create_response"] is True
                    else:
                        assert not set(expected_routes).intersection(extra), "hot update must not reauthorize route"
                        if output_only:
                            assert set(session) == {"model", "modalities", "metadata"}, session
                        assert TTS_WIRE_PARAMETERS not in extra, "hot update must not overwrite admitted TTS options"
                    applied_audio = expected_audio
                    if event["event_id"] == first:
                        applied_tts.update(extra[TTS_WIRE_PARAMETERS] if api_tts
                                           else {key: extra[key] for key in local_tts})
                    else:
                        assert not local_tts.keys() & extra.keys(), "output update must not overwrite TTS options"
                    if event["event_id"] == change and not wrong_tts_ack:
                        # An unmatched previous event must not complete the current request.
                        await native.put({
                            "type": "session.updated", "session": {
                                **proof_fields, "modalities": ["text", "audio"] if initial_audio else ["text"],
                                "metadata": {NATIVE_ID: first}, NATIVE_CAPABLE: True,
                            },
                        })
                    snapshot = {
                        **proof_fields,
                        **({TTS_ACK_FIELD:"different-route"} if wrong_tts_ack and event["event_id"] == change else {}),
                        "modalities": session["modalities"],
                        "metadata": {NATIVE_ID: session["metadata"][NATIVE_ID]}, **capabilities,
                        **({NATIVE_TURN: wrong_turn_value if wrong_turn else turn}
                           if turn and event["event_id"] == first else {}),
                    }
                    if turn and event["event_id"] == first:
                        # vLLM-Omni first projects session.created and then
                        # session.updated from one actual open snapshot.
                        # Test the real order, not only a fabricated update.
                        await native.put({"type":"session.created","session":snapshot})
                    await native.put({"type":"session.updated","session":snapshot})
                if event["type"] == "response.create":
                    response_number += 1
                    response_id = f"demo-{response_number}"
                    if applied_audio:
                        synthesis.append(dict(applied_tts))
                    await native.put({"type": "response.created", "response": {"id": response_id}})
                    await native.put({"type": "response.done", "response": {"id": response_id, "status": "completed"}})

            @staticmethod
            def assertion(session, audio, narrow):
                assert session["modalities"] == (["text", "audio"] if audio else ["text"])
                assert set(session["metadata"]) == ({NATIVE_ID, NATIVE_OUTPUT_ONLY} if narrow else {NATIVE_ID})
                assert START not in session.get("extra_body", {})

            async def __aiter__(self):
                while True:
                    next_event = await native.get()
                    # Keep the upload coroutine free after the initial send:
                    # it must actually wait for the update proof while we hold
                    # the projected session.updated back.
                    if (turn and next_event["type"] == "session.updated" and
                            next_event.get("session",{}).get("metadata",{}).get(NATIVE_ID) == first and not outgoing_created.is_set()):
                        await outgoing_created.wait()
                        assert not any(e["type"] == "input_audio_buffer.append" for e in messages)
                    yield json.dumps(next_event)

        async def text(wire):
            await outgoing.put(json.loads(wire))

        socket = Box(receive=receive, send_text=text, send_json=outgoing.put)
        trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]), drain_latency=Mock(return_value=[]))
        cfg = settings(shared_cascade=False, cascade_managed_upstream=None,
                       api_llm_resolve_token="", api_asr_resolve_token="", api_tts_resolve_token="") if dedicated else settings()
        with (patch.object(gateway, "TraceWriter", return_value=trace), patch.object(gateway, "validate_choice"),
              patch("app.protocol.NATIVE_TTS_MODEL", f"Qwen/Qwen3-TTS-12Hz-{local_size}-CustomVoice")):
            task = asyncio.create_task(gateway.relay(socket, Upstream(), None, cfg, grant))
            try:
                initial = browser_open(first, input_mode, initial_audio)
                if semantic == "override":
                    initial["session"]["overlap_policy"] = "listen_only"
                    initial["session"]["turn_detection"].update(create_response=True, interrupt_response=False)
                    initial["session"]["extra_body"][SEMANTIC_INTERRUPT] = True
                if api_tts:
                    initial["session"]["extra_body"]["tts_parameters"] = bound_options
                else:
                    initial["session"]["extra_body"].update(local_tts)
                if turn:
                    initial["session"]["extra_body"][START]["turn"] = turn
                await client.put(initial)
                if reject_style:
                    self.assertEqual(await task, ("unsupported_local_tts_instructions", 1008))
                    self.assertEqual(messages, [])
                    self.assertTrue(outgoing.empty())
                    return
                if turn:
                    created = await outgoing.get()
                    self.assertEqual(created["type"], "session.created")
                    self.assertNotIn(OPEN_ACK, created)
                    self.assertNotIn(TURN_ACK, created)
                    for private in (NATIVE_TURN,NATIVE_ID,NATIVE_CAPABLE,NATIVE_OUTPUT_ONLY):
                        self.assertNotIn(private,json.dumps(created))
                    await client.put({"type":"input_audio_buffer.append","audio":"AAAA"})
                    # Give the upload coroutine a chance to reach the ACK gate.
                    await asyncio.sleep(0)
                    self.assertEqual([e["type"] for e in messages],["session.update"])
                    outgoing_created.set()
                if wrong_turn:
                    self.assertEqual(await task, ("playground_turn_unconfirmed", 1011))
                    self.assertEqual([e["type"] for e in messages], ["session.update"])
                    self.assertTrue(outgoing.empty())
                    return
                a = await outgoing.get()
                if turn:
                    self.assertEqual(a[TURN_ACK], {"request_id": first, "parameters": turn})
                    self.assertNotIn(NATIVE_TURN, json.dumps(a))
                self.assertEqual(a[OPEN_ACK], {"request_id": first, "audio": initial_audio, "can_update": not old_head})
                self.assertNotIn(NATIVE_ID, json.dumps(a))
                self.assertNotIn(NATIVE_OUTPUT_ONLY, json.dumps(a))
                self.assertEqual(messages[0]["session"]["turn_detection"] is None, input_mode == "text")
                if input_mode == "voice":
                    await client.put({"type": "input_audio_buffer.append", "audio": "AAAA"})
                await client.put({"type": "response.create"})
                self.assertEqual((await outgoing.get())["type"], "response.created")
                self.assertEqual((await outgoing.get())["type"], "response.done")
                self.assertEqual(len(synthesis), int(initial_audio))
                await client.put({"type": UPDATE, "request_id": change, "audio": not initial_audio})
                if old_head:
                    self.assertEqual((await outgoing.get())["type"], ERROR)
                    self.assertEqual([event["event_id"] for event in messages if event["type"] == "session.update"], [first])
                    await client.put(None)
                    self.assertEqual(await task, ("client_closed", 1000))
                    return
                if wrong_tts_ack:
                    self.assertEqual(await task, ("tts_route_unconfirmed", 1011))
                    self.assertTrue(outgoing.empty())
                    return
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
                expected_options = bound_options if api_tts else local_tts
                self.assertEqual(synthesis, [expected_options])
                if output_only:
                    # Repeated request IDs are rejected; a fresh reverse still
                    # works after a real audio append and a text-only response.
                    if input_mode == "voice":
                        await client.put({"type": "input_audio_buffer.append", "audio": "AAAA"})
                    await client.put({"type": UPDATE, "request_id": reverse, "audio": initial_audio})
                    self.assertEqual((await outgoing.get())[OPEN_ACK],
                                     {"request_id": reverse, "audio": initial_audio, "can_update": True})
                    await client.put({"type": "response.create"})
                    self.assertEqual((await outgoing.get())["type"], "response.created")
                    self.assertEqual((await outgoing.get())["type"], "response.done")
                    self.assertEqual(synthesis, [expected_options] * (1 + int(initial_audio)))
                await client.put(None)
                self.assertEqual(await task, ("client_closed", 1000))
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    async def test_locked_smart_turn_keeps_negotiated_text_input_and_audio_output_independent(self):
        for mic_event in ({"type": "input_audio_buffer.append", "audio": "AAAA"},
                          {"type": "input_audio_buffer.commit"}):
            with self.subTest(mic_event=mic_event):
                reason, sent, visible = await self.locked_smart_turn_relay("text", mic_event=mic_event)
                self.assertEqual(reason, ("invalid_frame", 1008))
                self.assertEqual([e["type"] for e in sent], ["session.update", "response.create"])
                self.assertEqual(sent[0]["session"]["modalities"], ["text", "audio"])
                self.assertIsNone(sent[0]["session"]["turn_detection"])
                self.assertTrue(visible[0][OPEN_ACK]["audio"])
                self.assertFalse(visible[0][OPEN_ACK]["can_update"])

    async def test_locked_smart_turn_raw_voice_and_sdk_still_cannot_disable_vad(self):
        for mode, sdk in ((None, False), ("voice", False), (None, True), ("text", True)):
            with self.subTest(mode=mode, sdk=sdk):
                reason, sent, _ = await self.locked_smart_turn_relay(mode, sdk=sdk)
                self.assertEqual(reason, ("invalid_frame", 1008))
                self.assertEqual(sent, [])
        _, sent, _ = await self.locked_smart_turn_relay("voice", override=True)
        self.assertEqual(sent[0]["session"]["turn_detection"], {
            "type": "semantic_vad", "create_response": True, "eagerness": "auto",
            "candidate_silence_ms": 500, "max_silence_ms": 3000, "completion_threshold": .5,
        })

    async def locked_smart_turn_relay(self, mode, *, mic_event=None, sdk=False, override=False):
        grant = gateway.Grant("s", 1, "app", 1, "cascade", "ws://fixture", "key" if sdk else None, "session",
            defaults={"allow_override": False, "output_audio": True, "output_text": True,
                      "vad_mode": "semantic_vad", "smart_turn": {"preset": "balanced"}})
        key = rid()
        initial = browser_open(key, mode, True) if mode else {"type": "session.update", "session": {
            "modalities": ["text", "audio"],
        }}
        initial["session"]["turn_detection"] = {"type": "server_vad", "silence_duration_ms": 80} if override else None
        sent, visible = [], []
        opened, responded = asyncio.Event(), asyncio.Event()

        async def receive():
            if not sent:
                event = initial
            elif len(sent) == 1:
                await opened.wait()
                event = {"type": "response.create"}
            else:
                await responded.wait()
                if not mic_event:
                    return {"type": "websocket.disconnect"}
                event = mic_event
            return {"type": "websocket.receive", "text": json.dumps(event)}

        async def send_text(wire):
            message = json.loads(wire)
            visible.append(message)
            if message["type"] == "session.updated":
                opened.set()

        class Upstream:
            async def send(self, wire):
                event = json.loads(wire)
                sent.append(event)
                if event["type"] == "response.create":
                    responded.set()

            async def __aiter__(self):
                while not sent:
                    await asyncio.sleep(0)
                yield json.dumps({"type": "session.updated", "session": {
                    **sent[0]["session"], LLM_ACK_FIELD: "local", NATIVE_CAPABLE: True,
                }})
                await asyncio.Event().wait()

        socket = Box(receive=receive, send_text=send_text, send_json=AsyncMock())
        trace = Mock(close=AsyncMock(), drain=Mock(return_value=[]), drain_latency=Mock(return_value=[]))
        with patch.object(gateway, "TraceWriter", return_value=trace):
            result = await asyncio.wait_for(gateway.relay(socket, Upstream(), None, settings(), grant), 2)
        return result, sent, visible

    def bridge(self, **kwargs):
        return PlaygroundModes(browser=kwargs.pop("browser", True), cascade=kwargs.pop("cascade", True),
                               defaults=SessionDefaults(**kwargs))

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

    def test_incompatible_old_semantic_and_unconfirmed_do_not_open_hot_mode(self):
        for cascade, capable, extras in (
            (False, True, {}), (True, False, {}), (True, True, {"omniduplex_semantic_interrupt": True}),
        ):
            b, key = self.bridge(cascade=cascade), rid()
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

    def test_new_ack_is_never_advertised_when_locked_or_used_without_sticky_permission(self):
        for app_lock, model, native_cap in ((True, True, True), (False, False, True), (False, True, False)):
            b, key = self.bridge(allow_override=not app_lock, cascade=model), rid()
            b.initial(browser_open(key, "voice", True))
            event = self.confirm(b, key, True, native_cap, **{NATIVE_OUTPUT_ONLY: True, SEMANTIC_INTERRUPT: True})
            self.assertFalse(event[OPEN_ACK]["can_update"])
            self.assertNotIn(NATIVE_OUTPUT_ONLY, event["session"])
        b, key, change = self.bridge(), rid(), rid()
        b.initial(browser_open(key, "voice", True))
        self.assertTrue(self.confirm(b, key, True, **{NATIVE_OUTPUT_ONLY: True, SEMANTIC_INTERRUPT: True})[OPEN_ACK]["can_update"])
        b.next_output({"type": UPDATE, "request_id": change, "audio": False})
        self.assertNotIn(OPEN_ACK, self.confirm(b, change, False, **{SEMANTIC_INTERRUPT: True}))
        self.assertIsNotNone(b.pending)
        self.assertTrue(b.audio)

    def test_only_own_error_releases_pending(self):
        b, key, change = self.bridge(), rid(), rid()
        b.initial(browser_open(key, "voice", True))
        self.confirm(b, key, True)
        b.next_output({"type": UPDATE, "request_id": change, "audio": False})
        self.assertEqual(b.reconcile({"type": "error", "error": {"event_id": rid()}})["type"], "error")
        e = b.reconcile({"type": "error", "error": {"event_id": change}})
        self.assertEqual((e["type"], e["request_id"], b.audio), (ERROR, change, True))
