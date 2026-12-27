"""Bounded OD-v2 voice correctness probes; no model-based scorer.

The caller supplies the runner's public contract and keeps ownership of the
socket, global budgets, authentication, timeouts, and redacted report.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass, field
import os
import secrets
import stat
import time
import unicodedata
import wave

RATE = 16000
OUTPUT_RATE = 24000
FRAME_SAMPLES = 320
MAX_INPUT_SECONDS = 10
TAIL_SECONDS = 3.5
MAX_OUTPUT_SECONDS = 15
MAX_TEXT = 16384
INPUT_FORMAT = {"type": "audio/pcm", "rate": RATE}
OUTPUT_FORMAT = {"type": "audio/pcm", "rate": OUTPUT_RATE}
TURN = {"type": "semantic_vad", "create_response": True,
        "interrupt_response": False, "candidate_silence_ms": 500,
        "max_silence_ms": 1500, "completion_threshold": .5}


def obj(value):
    return value if isinstance(value, dict) else {}


def ident(value):
    return isinstance(value, str) and 0 < len(value) <= 256


def normalized(value):
    # Deliberately narrow deterministic normalization: case, Unicode width,
    # whitespace and sentence-ending punctuation only. No fuzzy/AI score.
    return "".join(unicodedata.normalize("NFKC", value).casefold().split()).rstrip("。！？!?.,，")


@dataclass(frozen=True)
class VoiceFixture:
    pcm: bytes = field(repr=False)
    expected: str = field(repr=False)


def preflight(args, voice_keys, cases, require):
    """Validate once before networking, retaining only bounded in-memory PCM."""
    if not {"V01", "V02", "V05"}.intersection(cases):
        return None
    path = getattr(args, "voice_wav", None)
    expected = getattr(args, "voice_expected_asr", None)
    require(bool(path) and isinstance(expected, str) and len(expected) <= 256
            and bool(normalized(expected)), "voice_fixture_required", blocked=True)
    if "V02" in cases:
        streaming, batch = voice_keys.get("streaming"), voice_keys.get("batch")
        require(isinstance(streaming, str) and isinstance(batch, str)
                and bool(streaming) and bool(batch) and streaming != batch,
                "voice_route_keys_required", blocked=True)
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                              | getattr(os, "O_NONBLOCK", 0)), "rb") as src:
            info = os.fstat(src.fileno())
            require(stat.S_ISREG(info.st_mode) and 0 < info.st_size <= RATE * 2 * MAX_INPUT_SECONDS + 65536,
                    "voice_fixture_size", blocked=True)
            with wave.open(src, "rb") as wav:
                frames = wav.getnframes()
                require(wav.getnchannels() == 1 and wav.getsampwidth() == 2
                        and wav.getframerate() == RATE and wav.getcomptype() == "NONE",
                        "voice_fixture_format", blocked=True)
                require(RATE * .3 <= frames <= RATE * MAX_INPUT_SECONDS,
                        "voice_fixture_duration", blocked=True)
                pcm = wav.readframes(frames)
                require(len(pcm) == frames * 2 and any(pcm), "voice_fixture_empty_or_truncated", blocked=True)
    except (OSError, ValueError, TypeError, EOFError, wave.Error):
        require(False, "voice_fixture_unreadable", blocked=True)
    return VoiceFixture(pcm, normalized(expected))


def session_config(*, modality="audio", voice=True):
    return {"model": "cascade", "type": "realtime", "output_modalities": [modality],
            "tools": [], "audio": {"input": {"format": dict(INPUT_FORMAT),
                                             "turn_detection": dict(TURN) if voice else None},
                                   "output": {"format": dict(OUTPUT_FORMAT)}},
            "overlap_policy": "listen_only", "playback_commit_policy": "ack_only",
            "extra_body": {"auto_response": False}, "max_output_tokens": 64}


def validate_ready(readback, require, *, modality="audio"):
    require(readback.get("type") == "realtime"
            and readback.get("output_modalities") == [modality],
            "voice_modality_unconfirmed", blocked=True)
    audio = obj(readback.get("audio"))
    require(obj(audio.get("input")).get("format") == INPUT_FORMAT
            and obj(audio.get("output")).get("format") == OUTPUT_FORMAT,
            "voice_pcm_unconfirmed", blocked=True)
    require(not readback.get("tools"), "unexpected_session_tools", blocked=True)


def no_tool(event):
    return (not event["type"].startswith(("response.function_call_arguments.", "console.mcp."))
            and obj(event.get("item")).get("type") not in ("function_call", "function_call_output")
            and all(obj(item).get("type") not in ("function_call", "function_call_output")
                    for item in obj(event.get("response")).get("output", []) or []))


def response_id(event, require):
    values = [value for value in (event.get("response_id"),
              obj(event.get("response")).get("id")) if value is not None]
    require(all(ident(v) for v in values) and len(set(values)) <= 1, "foreign_response")
    return values[0] if values else None


def check_input_ref(event, expected, require):
    meta = obj(obj(event.get("response")).get("metadata"))
    duplex = obj(meta.get("duplex_event"))
    refs = [event.get("input_item_id"), duplex.get("input_item_id"), duplex.get("realtime_item_id")]
    refs.extend(obj(item.get("vllm_omni")).get("omniduplex_input_item_id")
                for item in (event, obj(event.get("metadata")), meta, duplex))
    refs = [value for value in refs if value is not None]
    require(all(value == expected for value in refs), "foreign_input_reference")
    return bool(refs)


def text_field(value, require):
    require(isinstance(value, str) and len(value) <= MAX_TEXT, "invalid_voice_transcript")
    return value


def audio_part(part, require, *, lifecycle):
    require(isinstance(part, dict)
            and part.get("type") == ("audio" if lifecycle else "output_audio"),
            "unexpected_content_part")
    # Terminal objects carry metadata/transcripts, not copied waveforms.
    require(not part.get("audio"), "duplicate_audio_payload")
    return text_field(part.get("transcript", ""), require)


def item_transcript(item, require, *, initial=False):
    require(isinstance(item, dict) and item.get("type") == "message"
            and item.get("role") == "assistant", "invalid_output_item")
    content = item.get("content")
    require(isinstance(content, list), "invalid_output_content")
    if initial:
        require(content == [], "unexpected_output_content")
        return None
    require(len(content) == 1, "invalid_output_content")
    return audio_part(content[0], require, lifecycle=False)


@dataclass
class InputState:
    """One utterance; public commit is a boundary, not a private stage clock."""
    expected: str
    partial_mode: str
    require: object = field(repr=False)
    item_id: str | None = None
    started: bool = False
    stopped: bool = False
    committed: bool = False
    item_added: bool = False
    item_done: bool = False
    final: bool = False
    revision: int = 0
    precommit_partial: int = 0
    partials: int = 0

    def bind(self, item):
        self.require(ident(item) and self.item_id in (None, item), "foreign_input_item")
        self.item_id = item

    def event(self, e, fully_sent):
        req = self.require
        kind = e["type"]
        if kind == "input_audio_buffer.speech_started":
            req(not self.started and not self.committed, "duplicate_input_speech_start")
            self.bind(e.get("item_id"))
            req(type(e.get("audio_start_ms")) is int and e["audio_start_ms"] >= 0,
                "invalid_speech_offset")
            self.started = True
        elif kind == "input_audio_buffer.speech_stopped":
            req(self.started and not self.stopped and not self.committed, "invalid_speech_order")
            self.bind(e.get("item_id"))
            req(type(e.get("audio_end_ms")) is int and e["audio_end_ms"] >= 0, "invalid_speech_offset")
            self.stopped = True
        elif kind == "input_audio_buffer.committed":
            req(self.started and self.stopped and not self.committed and fully_sent,
                "invalid_input_commit_order")
            self.bind(e.get("item_id"))
            req(obj(e.get("event")).get("no_response") is not True, "voice_no_response_commit")
            self.committed = True
        elif kind == "conversation.item.input_audio_transcription.partial":
            req(self.partial_mode != "batch", "unexpected_streaming_partial")
            req(self.started and not self.final, "late_or_unowned_partial")
            self.bind(e.get("item_id"))
            req(e.get("content_index", 0) == 0 and e.get("discarded") is False,
                "invalid_partial")
            revision = e.get("revision")
            req(type(revision) is int and revision > self.revision, "invalid_partial_revision")
            self.revision = revision
            value = text_field(e.get("partial_transcript"), req)
            # Revisions are replacement snapshots, not string suffixes.
            self.partials += 1
            if not self.committed and value.strip():
                self.precommit_partial += 1
        elif kind == "conversation.item.input_audio_transcription.completed":
            req(self.started and self.committed and not self.final, "invalid_asr_final_order")
            self.bind(e.get("item_id"))
            req(e.get("content_index", 0) == 0, "invalid_asr_content_index")
            text = text_field(e.get("transcript"), req)
            req(normalized(text) == self.expected, "asr_transcript_mismatch")
            self.final = True
        elif kind == "conversation.item.input_audio_transcription.failed":
            req(False, "asr_transcription_failed")
        elif kind in ("conversation.item.added", "conversation.item.done") and obj(e.get("item")).get("role") == "user":
            item = e["item"]
            self.bind(item.get("id"))
            req(item.get("type") == "message" and isinstance(item.get("content"), list)
                and any(obj(part).get("type") == "input_audio" for part in item["content"]),
                "invalid_voice_input_item")
            if kind == "conversation.item.added":
                req(not self.item_added and not self.item_done, "duplicate_voice_input_item")
                self.item_added = True
            else:
                req(self.item_added and self.committed and not self.item_done,
                    "invalid_voice_input_item_order")
                # Native may mark the input done before ASR completes; final
                # is validated separately, never inferred from item.done.
                self.item_done = True
        elif kind == "input_audio_buffer.cleared":
            req(False, "unexpected_input_clear")
        else:
            return False
        return True

    def before_response(self):
        # A Native response.created may reserve a placeholder immediately
        # following commit, before Stage 0's asynchronous final transcription.
        self.require(self.started and self.stopped and self.committed and self.item_added
                     and self.item_done, "incomplete_voice_input_lifecycle")

    def complete(self):
        self.before_response()
        self.require(self.final, "asr_final_missing")
        if self.partial_mode == "streaming":
            self.require(self.precommit_partial > 0, "precommit_partial_missing")


class AudioOutput:
    """Check a single linked response and its streamed PCM/transcript."""
    def __init__(self, session, require, expected_input, expected_reply=None):
        self.s, self.require, self.input = session, require, expected_input
        self.expected_reply = expected_reply
        self.rid = self.item = None
        self.assistant_added = self.output_added = self.part_added = False
        self.audio_done = self.transcript_done = self.part_done = False
        self.output_done = self.assistant_done = self.done = False
        self.speak = False
        self.audio_bytes = 0
        self.nonzero_audio = False
        self.transcript = []
        self.length = 0
        self.input_ref_seen = False

    def bind_item(self, item):
        self.require(ident(item) and self.item in (None, item) and item not in self.s.inputs
                     and item != self.input, "foreign_output_item")
        self.item = item

    def check_transcript(self, item):
        value = item_transcript(item, self.require)
        self.require(value == "".join(self.transcript), "output_transcript_mismatch")

    async def event(self, e):
        req = self.require
        kind = e["type"]
        item = obj(e.get("item"))
        if kind in ("conversation.item.added", "conversation.item.done") and item.get("role") == "assistant":
            req(self.rid is not None and not self.done, "response_out_of_order")
            self.bind_item(item.get("id"))
            if kind == "conversation.item.added":
                req(not self.assistant_added and not self.output_added, "assistant_item_out_of_order")
                item_transcript(item, req, initial=True)
                self.assistant_added = True
            else:
                req(self.output_done and not self.assistant_done, "assistant_item_out_of_order")
                self.check_transcript(item)
                self.assistant_done = True
            return True
        if not kind.startswith("response."):
            return False
        req(not self.done, "late_response_event")
        if kind == "response.listen":
            req(False, "voice_no_response")
        found = response_id(e, req)
        if kind == "response.created":
            response = obj(e.get("response"))
            req(found is not None and self.rid is None and found not in self.s.finished
                and found not in self.s.runner.responses
                and response.get("status") == "in_progress"
                and response.get("output_modalities") == ["audio"], "invalid_voice_response_created")
            self.rid = found
            self.s.runner.responses.add(found)
        else:
            req(self.rid is not None and found == self.rid, "foreign_response")
        self.input_ref_seen |= check_input_ref(e, self.input, req)
        if kind == "response.created":
            return True
        if kind == "response.speak":
            req(not self.speak, "duplicate_response_speak")
            # Optional Native extension, not a substitute for PCM or lifecycle.
            if e.get("item_id") is not None:
                self.bind_item(e["item_id"])
            self.speak = True
        elif kind in ("response.output_item.added", "response.output_item.done",
                      "response.content_part.added", "response.content_part.done",
                      "response.output_audio.delta", "response.output_audio.done",
                      "response.output_audio_transcript.delta", "response.output_audio_transcript.done"):
            ids = [x for x in (e.get("item_id"), item.get("id")) if x is not None]
            req(ids and all(ident(x) for x in ids) and len(set(ids)) == 1, "missing_output_item_id")
            self.bind_item(ids[0])
            req(type(e.get("output_index", 0)) is int and e.get("output_index", 0) == 0
                and type(e.get("content_index", 0)) is int and e.get("content_index", 0) == 0,
                "invalid_content_index")
            if kind == "response.output_item.added":
                req(self.assistant_added and not self.output_added, "output_item_out_of_order")
                item_transcript(item, req, initial=True)
                self.output_added = True
            elif kind == "response.content_part.added":
                req(self.output_added and not self.part_added, "content_part_out_of_order")
                req(not audio_part(e.get("part"), req, lifecycle=True), "unexpected_output_content")
                self.part_added = True
            elif kind == "response.output_audio.delta":
                req(self.part_added and not self.audio_done and not self.part_done,
                    "audio_after_terminal_or_out_of_order")
                req(e.get("format", "pcm16") == "pcm16"
                    and type(e.get("sample_rate_hz", OUTPUT_RATE)) is int
                    and e.get("sample_rate_hz", OUTPUT_RATE) == OUTPUT_RATE, "invalid_output_pcm_format")
                delta = e.get("delta")
                maximum = OUTPUT_RATE * 2 * MAX_OUTPUT_SECONDS
                req(isinstance(delta, str) and 0 < len(delta) <= (maximum + 2) // 3 * 4,
                    "invalid_output_pcm")
                try:
                    pcm = base64.b64decode(delta, validate=True)
                except (ValueError, binascii.Error):
                    req(False, "invalid_output_pcm")
                req(len(pcm) > 0 and len(pcm) % 2 == 0, "invalid_output_pcm")
                self.audio_bytes += len(pcm)
                req(self.audio_bytes <= maximum, "voice_output_budget_exhausted")
                self.nonzero_audio |= any(pcm)
                # A synthetic local sink only. Do not claim speaker playback.
                cursor = self.audio_bytes * 500 // OUTPUT_RATE
                await self.s.send("playback.ack", response_id=self.rid, item_id=self.item,
                                  played_ms=cursor, committed_ms=cursor)
            elif kind == "response.output_audio_transcript.delta":
                req(self.part_added and not self.transcript_done and not self.part_done,
                    "transcript_after_terminal_or_out_of_order")
                value = text_field(e.get("delta"), req)
                req(bool(value), "empty_transcript_delta")
                self.length += len(value)
                req(self.length <= MAX_TEXT, "text_budget_exhausted")
                self.transcript.append(value)
            elif kind == "response.output_audio.done":
                req(self.part_added and not self.audio_done and self.audio_bytes > 0, "invalid_audio_done")
                self.audio_done = True
            elif kind == "response.output_audio_transcript.done":
                req(self.part_added and self.audio_done and not self.transcript_done and self.transcript,
                    "invalid_transcript_done")
                req(text_field(e.get("transcript"), req) == "".join(self.transcript),
                    "output_transcript_mismatch")
                self.transcript_done = True
            elif kind == "response.content_part.done":
                req(self.part_added and self.audio_done and self.transcript_done and not self.part_done,
                    "content_part_out_of_order")
                req(audio_part(e.get("part"), req, lifecycle=True) == "".join(self.transcript),
                    "output_transcript_mismatch")
                self.part_done = True
            elif kind == "response.output_item.done":
                req(self.output_added and self.part_done and not self.output_done, "output_item_out_of_order")
                self.check_transcript(item)
                self.output_done = True
        elif kind == "response.done":
            response = obj(e.get("response"))
            outputs = response.get("output")
            req(response.get("status") == "completed" and self.audio_done and self.transcript_done
                and self.part_done and self.output_done and self.assistant_done
                and self.nonzero_audio and isinstance(outputs, list) and len(outputs) == 1,
                "incomplete_voice_response_lifecycle")
            self.bind_item(obj(outputs[0]).get("id"))
            self.check_transcript(outputs[0])
            req(bool("".join(self.transcript).strip()), "empty_output_transcript")
            if self.expected_reply is not None:
                req(normalized("".join(self.transcript)) == normalized(self.expected_reply), "answer_mismatch")
            self.done = True
            self.s.finished.add(self.rid)
        else:
            req(False, "unexpected_voice_response_event")
        return True

    def record(self):
        self.s.ev.turns.append({"session_ref": self.s.runner.anonymous(self.s.session_id),
                                "response_ref": self.s.runner.anonymous(self.rid),
                                "status": "completed", "output_pcm_bytes": self.audio_bytes,
                                "output_sample_rate_hz": OUTPUT_RATE,
                                "output_transcript_consistent": True,
                                "input_ref_observed": self.input_ref_seen,
                                "expected_answer_matched": True if self.expected_reply is not None else None})


async def audio_turn(session, fixture, require, *, mode="unspecified", prefix="voice"):
    validate_ready(session.session_readback, require)
    state = InputState(fixture.expected, mode, require)
    session.runner.budget.generation()
    session.phase = "voice_input"
    frames_sent = 0
    output = None
    pcm = fixture.pcm
    voiced_samples = len(pcm) // 2
    padded = pcm + bytes(int(RATE * TAIL_SECONDS) * 2)
    expected_frames = len(padded) // 2
    fully_sent = False
    async def feed():
        nonlocal frames_sent, fully_sent
        start = time.monotonic()
        for offset in range(0, expected_frames, FRAME_SAMPLES):
            if state.committed:
                break
            end = min(expected_frames, offset + FRAME_SAMPLES)
            await asyncio.sleep(max(0, start + end / RATE - time.monotonic()))
            if state.committed:
                break
            # WebSocket send can yield to the reader before it returns; the
            # cursor is reserved before send just as the global turn budget.
            frames_sent = end
            fully_sent = end >= voiced_samples
            chunk = padded[offset * 2:end * 2]
            await session.send("input_audio_buffer.append", audio=base64.b64encode(chunk).decode("ascii"),
                               format="pcm16", sample_rate_hz=RATE,
                               duration_ms=(end-offset)/16, audio_end_ms=end/16)
    async def read():
        nonlocal output
        while output is None or not output.done:
            e = await session.receive()
            require(no_tool(e), "unexpected_tool")
            kind = e["type"]
            if state.event(e, fully_sent):
                continue
            if kind == "response.created":
                state.before_response()
                require(state.item_id not in session.inputs, "duplicate_input")
                session.inputs.add(state.item_id)
                output = AudioOutput(session, require, state.item_id)
                session.phase = "voice_response"
            if kind in ("response.output_audio.delta", "response.output_audio_transcript.delta",
                        "response.output_audio.done", "response.done"):
                # Placeholder creation is allowed before ASR, actual output is not.
                state.complete()
            if output is not None and await output.event(e):
                continue
            require(not kind.startswith("response.") and kind not in
                    ("session.created", "session.updated", "session.resumed",
                     "output_audio_buffer.cleared", "conversation.item.truncated",
                     "conversation.item.deleted", "conversation.item.added", "conversation.item.done"),
                    "unexpected_voice_event")
        # Observe all tails, including ASR late lifecycle events, not just response IDs.
        try:
            async with asyncio.timeout(.25):
                while True:
                    e = await session.receive()
                    k = e["type"]
                    require(no_tool(e) and not k.startswith(("response.", "conversation.item."))
                            and k not in ("input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped",
                                          "input_audio_buffer.committed", "input_audio_buffer.cleared",
                                          "session.created", "session.updated", "session.resumed",
                                          "output_audio_buffer.cleared"), "late_voice_event")
        except TimeoutError:
            pass
    tasks = [asyncio.create_task(feed()), asyncio.create_task(read())]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        session.ev.checks.update({prefix + "_input_samples_sent": frames_sent,
                                 prefix + "_partial_count": state.partials,
                                 prefix + "_precommit_partial_count": state.precommit_partial,
                                 prefix + "_asr_final_matched": state.final})
    require(fully_sent and output is not None and output.done, "voice_turn_incomplete")
    output.record()
    session.phase = "ready"


async def voice_roundtrip(runner, ev, require):
    require(getattr(runner, "voice_fixture", None) is not None, "voice_fixture_required", blocked=True)
    key = runner.voice_keys.get("voice") or runner.key
    async with runner.session(ev, key=key, session_config=session_config(), expected_modalities=["audio"]) as s:
        await audio_turn(s, runner.voice_fixture, require)


async def streaming_batch_asr(runner, ev, require):
    require(getattr(runner, "voice_fixture", None) is not None, "voice_fixture_required", blocked=True)
    streaming, batch = runner.voice_keys.get("streaming"), runner.voice_keys.get("batch")
    require(bool(streaming) and bool(batch) and streaming != batch,
            "voice_route_keys_required", blocked=True)
    for mode, key in (("streaming", streaming), ("batch", batch)):
        async with runner.session(ev, key=key, session_config=session_config(), expected_modalities=["audio"]) as s:
            # The identities of the providers are not asserted from opaque Key
            # values; this tests observed streaming vs batch behavior.
            await audio_turn(s, runner.voice_fixture, require, mode=mode, prefix=mode)


async def change_output(s, modality, require):
    """Require an idle ordinary SDK session.update ACK on the same socket."""
    from websockets.exceptions import ConnectionClosed
    s.phase = "voice_output_update"
    try:
        await s.send("session.update", session={"type": "realtime", "output_modalities": [modality]})
    except ConnectionClosed as exc:
        if exc.rcvd is not None and exc.rcvd.code == 1008:
            require(False, "sdk_output_switch_rejected", blocked=True)
        raise
    while True:
        try:
            e = await s.receive(allow_error=True)
        except ConnectionClosed as exc:
            if exc.rcvd is not None and exc.rcvd.code == 1008:
                require(False, "sdk_output_switch_rejected", blocked=True)
            raise
        kind = e["type"]
        require(no_tool(e), "unexpected_tool")
        require(kind not in ("session.created", "session.resumed") and not kind.startswith("response."),
                "unexpected_switch_event")
        if kind == "error":
            require(False, "sdk_output_switch_rejected", blocked=True)
        if kind == "session.updated":
            readback = obj(e.get("session"))
            require(readback.get("id") == s.session_id, "switch_changed_session")
            validate_ready(readback, require, modality=modality)
            break


async def live_modality_switch(runner, ev, require):
    # Public SDK session.update only. An idle text->audio transition avoids
    # special Console-only output updates, audio-in-flight or semantic interruption.
    key = runner.voice_keys.get("voice") or runner.key
    async with runner.session(ev, key=key, session_config=session_config(modality="text", voice=False),
                              expected_modalities=["text"]) as s:
        validate_ready(s.session_readback, require, modality="text")
        await s.turn("Reply with exactly the integer 42 and nothing else.", "42")
        await change_output(s, "audio", require)
        s.phase = "input_ack"
        runner.budget.generation()
        item_id = "item_" + secrets.token_hex(12)
        s.inputs.add(item_id)
        await s.send("conversation.item.create", item={"id": item_id, "type": "message", "role": "user",
                     "content": [{"type": "input_text", "text": "Reply with exactly the English word blue, nothing else."}]})
        while True:
            e = await s.receive()
            require(no_tool(e) and not e["type"].startswith("response."), "response_before_input_ack")
            if e["type"] in ("conversation.item.added", "conversation.item.done"):
                require(e["type"] == "conversation.item.added" and obj(e.get("item")).get("id") == item_id
                        and obj(e.get("item")).get("role") == "user", "foreign_user_item")
                break
        s.phase = "voice_response"
        runner.budget.response_create()
        await s.send("response.create")
        output = AudioOutput(s, require, item_id, expected_reply="blue")
        user_done = False
        while not output.done:
            e = await s.receive()
            require(no_tool(e), "unexpected_tool")
            if e["type"] in ("conversation.item.added", "conversation.item.done") and obj(e.get("item")).get("role") == "user":
                require(not user_done and e["type"] == "conversation.item.done"
                        and e["item"].get("id") == item_id, "foreign_user_item")
                user_done = True
                continue
            if not await output.event(e):
                require(e["type"] not in ("session.created", "session.updated", "session.resumed",
                                         "conversation.item.added", "conversation.item.done",
                                         "output_audio_buffer.cleared"), "unexpected_switch_event")
        require(user_done, "input_item_done_missing")
        output.record()
        await s.observe_tail(response=output.rid)
        await change_output(s, "text", require)
        # No third generation: the return configuration was acknowledged,
        # only the first text and second audio outputs were measured.
        await s.observe_tail()
        s.phase = "ready"
        ev.checks["single_socket_output_modality_switch"] = True
        ev.checks["return_text_configuration_confirmed"] = True
