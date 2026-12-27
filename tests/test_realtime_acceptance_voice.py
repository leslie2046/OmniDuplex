"""CPU-only voice checker tests. No external service, microphone or provider key."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import runpy
from contextlib import asynccontextmanager
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import realtime_acceptance_voice as voice


class Rejected(Exception):
    def __init__(self, code, blocked=False):
        self.code, self.blocked = code, blocked


def require(condition, code, *, blocked=False):
    if not condition:
        raise Rejected(code, blocked)


def event(kind, **kw):
    return {"type": kind, **kw}


def input_event(kind, **kw):
    return event(kind, item_id="input", **kw)


def item(item_id, role, content):
    return {"id": item_id, "type": "message", "role": role, "content": content}


def voice_events(transcript="blue", rid="r2"):
    aid = "assistant-" + rid
    initial = item(aid, "assistant", [])
    final = item(aid, "assistant", [{"type": "output_audio", "transcript": transcript}])
    ref = {"response_id": rid, "item_id": aid, "output_index": 0, "content_index": 0}
    return [
        event("response.created", response={"id": rid, "status": "in_progress", "output_modalities": ["audio"]}),
        event("conversation.item.added", item=initial),
        event("response.output_item.added", response_id=rid, item=initial),
        event("response.content_part.added", part={"type": "audio", "transcript": ""}, **ref),
        event("response.output_audio.delta", delta="AQACAA==", format="pcm16", sample_rate_hz=24000, **ref),
        event("response.output_audio_transcript.delta", delta=transcript, **ref),
        event("response.output_audio.done", **ref),
        event("response.output_audio_transcript.done", transcript=transcript, **ref),
        event("response.content_part.done", part={"type": "audio", "transcript": transcript}, **ref),
        event("response.output_item.done", response_id=rid, item=final),
        event("conversation.item.done", item=final),
        event("response.done", response={"id": rid, "status": "completed", "output": [final]})
    ]


def input_events(*, streaming=False):
    content = [{"type": "input_audio", "transcript": ""}]
    events = [input_event("input_audio_buffer.speech_started", audio_start_ms=0)]
    if streaming:
        events += [
            input_event("conversation.item.input_audio_transcription.partial", partial_transcript="helo",
                        revision=1, discarded=False, content_index=0),
            input_event("conversation.item.input_audio_transcription.partial", partial_transcript="hello",
                        revision=3, discarded=False, content_index=0),
        ]
    events += [
        input_event("input_audio_buffer.speech_stopped", audio_end_ms=300),
        event("conversation.item.added", item=item("input", "user", content)),
        input_event("input_audio_buffer.committed"),
        event("conversation.item.done", item=item("input", "user", content)),
        input_event("conversation.item.input_audio_transcription.completed", transcript="Hello."),
    ]
    return events


class FakeBudget:
    generations = 0
    creates = 0

    def generation(self):
        self.generations += 1

    def response_create(self):
        self.creates += 1


def evidence():
    return SimpleNamespace(checks={}, turns=[])


class FakeSession:
    def __init__(self, runner, ev, config, key=None, *, stream=False):
        self.runner, self.ev, self.key = runner, ev, key
        self.rid = "r" + str(len(runner.sessions) + 2)
        self.session_id = "fake-session"
        self.session_readback = {**config, "id": self.session_id}
        self.inputs, self.finished = set(), set()
        self.queue = asyncio.Queue()
        self.sent = []
        self.appended = 0
        self.stream = stream
        self.phase = "ready"

    async def send(self, kind, **kw):
        self.sent.append((kind, kw))
        if kind == "input_audio_buffer.append":
            self.appended += 1
            if self.appended == 1:
                # Only start/partial events prior to endpoint; send fixture
                # before committing, as the production VAD must do.
                early = input_events(streaming=self.stream)
                for e in early[:3 if self.stream else 1]:
                    self.queue.put_nowait(e)
            if self.appended == 15:
                later = input_events(streaming=self.stream)
                parts = later[3 if self.stream else 1:]
                response = voice_events(rid=self.rid)
                # Pinned runner may precreate a response immediately after
                # commit, with asynchronous Stage 0 final emitted afterwards.
                for e in parts[:-1] + response[:4] + parts[-1:] + response[4:]:
                    self.queue.put_nowait(e)
        elif kind == "session.update":
            self.session_readback = {**self.session_readback, **kw["session"]}
            self.queue.put_nowait(event("session.updated", session=self.session_readback))
        elif kind == "conversation.item.create":
            self.user = kw["item"]
            self.queue.put_nowait(event("conversation.item.added", item=self.user))
        elif kind == "response.create":
            self.queue.put_nowait(event("conversation.item.done", item=self.user))
            for e in voice_events(rid=self.rid):
                self.queue.put_nowait(e)

    async def receive(self, **kw):
        return await self.queue.get()

    async def turn(self, prompt, expected):
        require(expected == "42", "wrong_probe")
        self.runner.budget.generation()
        self.runner.budget.response_create()
        self.runner.responses.add("r1")
        self.finished.add("r1")

    async def observe_tail(self, **kw):
        require(self.queue.empty(), "late_events")


class FakeRunner:
    def __init__(self):
        self.responses = set()
        self.key = "mock-voice"
        self.budget = FakeBudget()
        self.voice_keys = {"streaming": "mock-stream", "batch": "mock-batch"}
        self.voice_fixture = voice.VoiceFixture(bytes([1, 0]) * 4800, "hello")
        self.sessions = []

    @staticmethod
    def anonymous(value):
        return "redacted"

    @asynccontextmanager
    async def session(self, ev, *, session_config, expected_modalities, key=None):
        s = FakeSession(self, ev, session_config, key, stream=(key == "mock-stream"))
        self.sessions.append(s)
        yield s


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    def test_preflight_bounds_format_and_routes(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "voice.wav"
            with wave.open(str(p), "wb") as wav:
                wav.setparams((1, 2, 16000, 4800, "NONE", "not compressed"))
                wav.writeframes(bytes([1, 0]) * 4800)
            args = SimpleNamespace(voice_wav=p, voice_expected_asr="Ｈｅｌｌｏ。")
            self.assertIsNone(voice.preflight(args, {}, ["V03"], require))
            self.assertEqual(voice.preflight(args, {}, ["V01"], require).expected, "hello")
            self.assertNotEqual(voice.normalized("3.14"), voice.normalized("314"))
            for keys in ({}, {"streaming": "x", "batch": "x"}):
                with self.assertRaisesRegex(Rejected, "voice_route_keys_required") as exc:
                    voice.preflight(args, keys, ["V02"], require)
                self.assertTrue(exc.exception.blocked)
            with self.assertRaisesRegex(Rejected, "voice_fixture_required"):
                voice.preflight(SimpleNamespace(), {}, ["V01"], require)
            with wave.open(str(p), "wb") as wav:
                wav.setparams((2, 2, 16000, 4800, "NONE", "not compressed"))
                wav.writeframes(bytes([1, 0]) * 9600)
            with self.assertRaisesRegex(Rejected, "voice_fixture_format"):
                voice.preflight(args, {}, ["V01"], require)

    def test_input_contract_revisions_and_batch(self):
        for mode, stream in (("streaming", True), ("batch", False)):
            c = voice.InputState("hello", mode, require)
            for e in input_events(streaming=stream):
                self.assertTrue(c.event(e, True))
            c.complete()
            self.assertEqual(c.precommit_partial, 2 if stream else 0)
            with self.assertRaisesRegex(Rejected, "invalid_asr_final_order"):
                c.event(input_event("conversation.item.input_audio_transcription.completed", transcript="Hello."), True)
        for mode, stream, failure in (("streaming", False, "precommit_partial_missing"),
                                      ("batch", True, "unexpected_streaming_partial")):
            c = voice.InputState("hello", mode, require)
            with self.assertRaisesRegex(Rejected, failure):
                for e in input_events(streaming=stream):
                    c.event(e, True)
                c.complete()
        c = voice.InputState("hello", "streaming", require)
        source = input_events(streaming=True)
        source[2]["revision"] = 1
        with self.assertRaisesRegex(Rejected, "invalid_partial_revision"):
            for e in source:
                c.event(e, True)
        c = voice.InputState("hello", "streaming", require)
        source = input_events(streaming=True)
        source[2]["item_id"] = "foreign"
        with self.assertRaisesRegex(Rejected, "foreign_input_item"):
            for e in source:
                c.event(e, True)
        c = voice.InputState("hello", "batch", require)
        source = input_events()
        source[-1]["transcript"] = "goodbye"
        with self.assertRaisesRegex(Rejected, "asr_transcript_mismatch"):
            for e in source:
                c.event(e, True)

    async def test_audio_contract_and_faults(self):
        for index, patch, code in (
            (3, {"part": {"type": "output_audio", "transcript": ""}}, "unexpected_content_part"),
            (4, {"sample_rate_hz": 16000}, "invalid_output_pcm_format"),
            (4, {"delta": "!?"}, "invalid_output_pcm"),
            (4, {"delta": "AQ=="}, "invalid_output_pcm"),
            (5, {"response_id": "old"}, "foreign_response"),
            (5, {"item_id": "old"}, "foreign_output_item"),
            (5, {"delta": ""}, "empty_transcript_delta"),
            (7, {"transcript": "mismatch"}, "output_transcript_mismatch"),
            (11, {"response": {"id": "r2", "status": "cancelled", "output": []}}, "incomplete_voice_response_lifecycle"),
        ):
            with self.subTest(code=code):
                s = FakeSession(FakeRunner(), evidence(), voice.session_config())
                output = voice.AudioOutput(s, require, "input")
                events = voice_events()
                events[index].update(patch)
                with self.assertRaisesRegex(Rejected, code):
                    for e in events:
                        await output.event(e)
        s = FakeSession(FakeRunner(), evidence(), voice.session_config())
        out = voice.AudioOutput(s, require, "input", expected_reply="blue")
        for e in voice_events():
            self.assertTrue(await out.event(e))
        out.record()
        self.assertTrue(out.done)
        self.assertEqual(s.ev.turns[0]["output_pcm_bytes"], 4)
        self.assertTrue(s.ev.turns[0]["expected_answer_matched"])
        self.assertEqual(s.sent[0][0], "playback.ack")
        self.assertNotIn("blue", repr(s.ev.turns))
        with self.assertRaisesRegex(Rejected, "late_response_event"):
            await out.event(voice_events()[4])

    async def test_roundtrip_voice_two_routes_and_same_socket(self):
        r = FakeRunner()
        ev = evidence()
        await voice.voice_roundtrip(r, ev, require)
        self.assertEqual((r.budget.generations, r.budget.creates), (1, 0))
        self.assertTrue(ev.checks["voice_asr_final_matched"])
        self.assertEqual(len(r.sessions), 1)
        self.assertEqual(len(ev.turns), 1)
        r = FakeRunner()
        ev = evidence()
        await voice.streaming_batch_asr(r, ev, require)
        self.assertEqual((r.budget.generations, r.budget.creates), (2, 0))
        self.assertEqual([s.key for s in r.sessions], ["mock-stream", "mock-batch"])
        self.assertEqual(ev.checks["streaming_precommit_partial_count"], 2)
        self.assertEqual(ev.checks["batch_partial_count"], 0)
        r = FakeRunner()
        ev = evidence()
        await voice.live_modality_switch(r, ev, require)
        self.assertEqual((r.budget.generations, r.budget.creates), (2, 2))
        self.assertEqual(len(r.sessions), 1)
        self.assertTrue(ev.checks["single_socket_output_modality_switch"])
        self.assertEqual([v["session"]["output_modalities"] for k, v in r.sessions[0].sent if k == "session.update"], [["audio"], ["text"]])
        self.assertTrue(ev.checks["return_text_configuration_confirmed"])

    async def test_missing_fixture_blocks_without_open(self):
        r = FakeRunner()
        r.voice_fixture = None
        with self.assertRaises(Rejected) as exc:
            await voice.voice_roundtrip(r, evidence(), require)
        self.assertTrue(exc.exception.blocked)
        self.assertEqual(r.sessions, [])


class PinnedNativeVoiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_native_audio_projection_to_gateway_to_checker(self):
        pin = os.environ.get("OMNI_WIRE_PINNED_SOURCE")
        if not pin:
            self.skipTest("set OMNI_WIRE_PINNED_SOURCE to exact upstream vllm_omni source")
        from test_realtime_wire_projection import patched, exec_module, without_engine_imports
        from omniduplex_native.patch_realtime_wire import EVENT_EDITS

        root = Path(pin)
        wire = runpy.run_path(str(root / "protocol/realtime/events.py"))
        duplex = exec_module("od_voice_duplex_wire", without_engine_imports(
            (root / "protocol/duplex/events.py").read_text()),
            **{k: v for k, v in wire.items() if not k.startswith("__")},
            realtime_events=SimpleNamespace(**wire), REALTIME_ERROR_TYPES_BY_CODE={})
        src = patched((root / "engine/duplex/realtime_events.py").read_text(), EVENT_EDITS)
        def pcm_passthrough(audio, *, source_fmt, target_fmt, source_sample_rate_hz,
                            target_sample_rate_hz):
            # This fixture already contains PCM16/24k. Only the codec call
            # is a no-op; real event construction, ID and part bookkeeping,
            # typed wire serialization, and Gateway projection are exercised.
            self.assertEqual((source_fmt, target_fmt, source_sample_rate_hz, target_sample_rate_hz),
                             ("pcm16", "pcm16", 24000, None))
            return audio, target_fmt, source_sample_rate_hz
        projector = exec_module("od_voice_realtime_projection", without_engine_imports(src),
            **{k: v for k, v in duplex.__dict__.items() if not k.startswith("__")},
            RealtimeInputDefaults=lambda: SimpleNamespace(input_audio_format="pcm16", input_sample_rate_hz=16000,
                                                           output_audio_format="pcm16", output_sample_rate_hz=24000),
            parse_realtime_audio_format=lambda value: (value, None),
            realtime_output_format=lambda value: value,
            convert_output_audio=pcm_passthrough)
        state = projector.RealtimeProjectionState("pinned-voice-session")
        profile = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                                     "console/backend/app/wire_profile.py"))["WireProfile"]()
        rid = "pinned-voice-response"
        actual_events = []
        for internal in (
            {"type": "response.created", "response_id": rid, "modalities": ["text", "audio"]},
            {"type": "response.output_audio.delta", "response_id": rid, "audio": "AQACAA==",
             "format": "pcm16", "sample_rate_hz": 24000, "text": "bl"},
            {"type": "response.output_audio.delta", "response_id": rid, "audio": "AwAEAA==",
             "format": "pcm16", "sample_rate_hz": 24000, "text": "ue", "end_of_turn": True},
        ):
            for typed in projector.project_internal_event(state, internal):
                payload = typed.to_realtime()
                raw = profile.project(json.dumps(payload), payload["type"])
                if raw is not None:
                    actual_events.append(json.loads(raw))
        s = FakeSession(FakeRunner(), evidence(), voice.session_config())
        output = voice.AudioOutput(s, require, "input", expected_reply="blue")
        for e in actual_events:
            self.assertTrue(await output.event(e))
        output.record()
        self.assertTrue(output.done)
        self.assertEqual(output.audio_bytes, 8)
        self.assertEqual(len(s.sent), 2)
        self.assertTrue(s.ev.turns[0]["output_transcript_consistent"])


class LoopbackVoiceTests(unittest.IsolatedAsyncioTestCase):
    """The actual acceptance entry, socket lifecycle, budgets and reporting."""
    async def test_actual_runner_all_voice_cases_and_preflight(self):
        from websockets.asyncio.server import serve
        from urllib.parse import parse_qs, urlsplit

        path = Path(__file__).resolve().parents[1] / "scripts/realtime-acceptance.py"
        spec = importlib.util.spec_from_file_location("voice_contract_actual_runner", path)
        runner = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = runner
        try:
            spec.loader.exec_module(runner)
            keys = {"voice": "od_sk_voice_fixture_private", "streaming": "od_sk_stream_fixture_private",
                    "batch": "od_sk_batch_fixture_private"}
            base_key = "od_sk_base_fixture_private"
            transcript = "hello fixture private text"
            received_keys = []
            closed = []
            creates = []
            handler_errors = []
            raw_ids = []
            async def handler(ws):
                try:
                    query = parse_qs(urlsplit(ws.request.path).query)
                    self.assertEqual(query.get("protocol"), ["od-v2"])
                    self.assertNotIn("diagnostics", query)
                    key = ws.request.headers["Authorization"]
                    received_keys.append(key.removeprefix("Bearer "))
                    index = len(received_keys)
                    sid = "private-session-id-" + str(index)
                    raw_ids.append(sid)
                    aid_input = "private-voice-input-id-" + str(index)
                    raw_ids.append(aid_input)
                    state, current_user, total_frames, response_n = None, None, 0, 0
                    async def send(e):
                        await ws.send(json.dumps(e))
                    async for raw in ws:
                        msg = json.loads(raw)
                        kind = msg["type"]
                        if kind == "session.update":
                            changed = state is not None
                            state = {**(state or {}), **msg["session"], "id": sid}
                            if not changed:
                                await send(event("session.created", session=state))
                            await send(event("session.updated", session=state))
                        elif kind == "input_audio_buffer.append":
                            self.assertEqual(msg["format"], "pcm16")
                            self.assertEqual(msg["sample_rate_hz"], 16000)
                            total_frames += 1
                            source = input_events(streaming=(key == "Bearer " + keys["streaming"]))
                            for e in source:
                                if e.get("item_id") == "input":
                                    e["item_id"] = aid_input
                                if isinstance(e.get("item"), dict):
                                    e["item"]["id"] = aid_input
                                if e["type"] == "conversation.item.input_audio_transcription.completed":
                                    e["transcript"] = transcript
                            offset = 3 if key == "Bearer " + keys["streaming"] else 1
                            if total_frames == 1:
                                for e in source[:offset]:
                                    await send(e)
                            if total_frames == 15:
                                resp = voice_events(rid=sid + "-audio")
                                # Real Native order: input commits, response
                                # placeholder opens, then final ASR, then PCM.
                                for e in source[offset:-1] + resp[:4] + source[-1:] + resp[4:]:
                                    await send(e)
                        elif kind == "conversation.item.create":
                            current_user = msg["item"]
                            await send(event("conversation.item.added", item=current_user))
                            await send(event("conversation.item.done", item=current_user))
                        elif kind == "response.create":
                            creates.append(index)
                            response_n += 1
                            rid = sid + "-manual-" + str(response_n)
                            aid = rid + "-assistant"
                            if state["output_modalities"] == ["audio"]:
                                for e in voice_events(rid=rid):
                                    await send(e)
                            else:
                                self.assertEqual(state["output_modalities"], ["text"])
                                initial = item(aid, "assistant", [])
                                final = item(aid, "assistant", [{"type": "output_text", "text": "42"}])
                                ref = {"response_id": rid, "item_id": aid, "output_index": 0, "content_index": 0}
                                for e in [
                                    event("response.created", response={"id": rid, "status": "in_progress", "output_modalities": ["text"]}),
                                    event("conversation.item.added", item=initial),
                                    event("response.output_item.added", response_id=rid, item=initial),
                                    event("response.content_part.added", part={"type": "text", "text": ""}, **ref),
                                    event("response.output_text.delta", delta="42", **ref),
                                    event("response.output_text.done", text="42", **ref),
                                    event("response.content_part.done", part={"type": "text", "text": "42"}, **ref),
                                    event("response.output_item.done", response_id=rid, item=final),
                                    event("conversation.item.done", item=final),
                                    event("response.done", response={"id": rid, "status": "completed", "output": [final]})
                                ]:
                                    await send(e)
                        elif kind == "playback.ack":
                            self.assertGreaterEqual(msg["committed_ms"], 0)
                        elif kind == "session.close":
                            closed.append(index)
                            await send(event("session.closed", session_id=sid, reason="client_close"))
                            await ws.close()
                            return
                        else:
                            self.fail("unexpected fixture request " + kind)
                except Exception as exc:
                    handler_errors.append(type(exc).__name__)

            with tempfile.TemporaryDirectory() as tmp:
                wav_path = Path(tmp) / "voice-private-fixture-name.wav"
                with wave.open(str(wav_path), "wb") as wav:
                    wav.setparams((1, 2, 16000, 4800, "NONE", "not compressed"))
                    wav.writeframes(bytes([1, 0]) * 4800)
                async with serve(handler, "127.0.0.1", 0) as server:
                    port = server.sockets[0].getsockname()[1]
                    common = ["--url", f"ws://127.0.0.1:{port}/v1/realtime", "--mode", "staging",
                              "--confirm-test-target", "--suite", "voice", "--voice-wav", str(wav_path),
                              "--voice-expected-asr", transcript, "--max-turns", "5", "--max-connections", "4"]
                    args = runner.parser().parse_args(common)
                    cases, turns, connections = runner.prepare(args)
                    self.assertEqual((turns, connections), (5, 4))
                    report = runner.report_base(args, cases, turns, connections)
                    result = await runner.execute(args, base_key, report, cases, voice_keys=keys)
                    self.assertEqual(result, 0, json.dumps(report, ensure_ascii=False))
                    self.assertEqual(report["status"], "PASS")
                    self.assertEqual(received_keys, [keys["voice"], keys["streaming"], keys["batch"], keys["voice"]])
                    self.assertEqual(closed, [1, 2, 3, 4])
                    self.assertEqual(creates, [4, 4])
                    self.assertEqual(report["actual_turn_send_attempts"], 5)
                    self.assertEqual(report["actual_connection_attempts"], 4)
                    self.assertEqual(report["actual_response_create_attempts"], 2)
                    self.assertEqual([c["attempts"]["graceful_close_acks"] for c in report["cases"]], [1, 2, 1])
                    serialized = runner.write_report(Path(tmp) / "result", report).read_text()
                    for value in [base_key, transcript, str(wav_path), "AQACAA==", *keys.values(), *raw_ids]:
                        self.assertNotIn(value, serialized)
                    # Missing alternate key or budget never opens another socket.
                    missing = runner.report_base(args, cases, turns, connections)
                    self.assertEqual(await runner.execute(args, base_key, missing, cases,
                                                          voice_keys={"voice": keys["voice"]}), 2)
                    self.assertEqual(missing["actual_turn_send_attempts"], 0)
                    self.assertEqual(missing["actual_connection_attempts"], 0)
                    args.max_turns = 4
                    with self.assertRaises(runner.PlanOverBudget):
                        runner.prepare(args)
                    self.assertEqual(len(received_keys), 4)
                    self.assertEqual(handler_errors, [])
        finally:
            sys.modules.pop(spec.name, None)


if __name__ == "__main__":
    unittest.main()
