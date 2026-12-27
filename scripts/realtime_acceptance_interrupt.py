"""V04 observable semantic interruption, with positive and negative controls.

No private judge internals, artificial cancels, retry, or AI scoring. A negative
KEEP verdict is not public OD-v2 evidence; only preserved active generation,
the same-input restore, and normal completion can establish behavior.
"""
from __future__ import annotations

import asyncio
import base64
from dataclasses import dataclass, field
import secrets
import time
from types import SimpleNamespace

try:
    from . import realtime_acceptance_voice as voice
except ImportError:  # direct script invocation
    import realtime_acceptance_voice as voice

# At least the configured Native debounce (150ms) plus decision timeout
# (400ms) after a matching negative partial while generation continues.
# This is a client-observed window, NOT evidence of a private KEEP decision.
NEGATIVE_WINDOW = .55
OLD_PROMPT = (
    "Please read aloud the numbers from one through twenty-four in their full "
    "English names at a normal pace, without any introduction or commentary."
)
TAIL_SECONDS = voice.TAIL_SECONDS
MAX_AUDIO_INPUT_SECONDS = voice.MAX_INPUT_SECONDS + TAIL_SECONDS


@dataclass(frozen=True)
class InterruptFixtures:
    positive: voice.VoiceFixture = field(repr=False)
    negative: voice.VoiceFixture = field(repr=False)


def preflight(args, voice_keys, require):
    """Validate two local approved fixtures before any network connection."""
    require(bool(voice_keys.get("streaming")), "interrupt_api_key_required", blocked=True)
    fixtures = []
    for mode in ("positive", "negative"):
        path = getattr(args, "interrupt_" + mode + "_wav", None)
        expected = getattr(args, "interrupt_" + mode + "_expected_asr", None)
        require(bool(path) and bool(expected), "interrupt_fixtures_required", blocked=True)
        fixture = voice.preflight(SimpleNamespace(voice_wav=path, voice_expected_asr=expected),
                                  {}, ("V01",), require)
        fixtures.append(fixture)
    require(fixtures[0].pcm != fixtures[1].pcm and fixtures[0].expected != fixtures[1].expected,
            "interrupt_controls_must_differ", blocked=True)
    return InterruptFixtures(*fixtures)


def config():
    body = voice.session_config()
    body.update(input_modalities=["text", "audio"], overlap_policy="semantic_interrupt",
                max_output_tokens=192)
    return body


def confirmed(readback, require):
    voice.validate_ready(readback, require)
    require(readback.get("overlap_policy") == "semantic_interrupt"
            and readback.get("input_modalities") == ["text", "audio"]
            and readback.get("omniduplex_semantic_interrupt") is True,
            "semantic_interrupt_unconfirmed", blocked=True)


class OldResponse(voice.AudioOutput):
    """Actual old audio generation; cancelled item snapshots may be truncated."""
    def __init__(self, session, require, input_id):
        super().__init__(session, require, input_id)
        self.snapshots = []
        self.status = None
        self.reason = None

    def check_transcript(self, item):
        value = voice.item_transcript(item, self.require)
        # Terminal status comes after item.done. Verify snapshots at terminal,
        # permitting only a truncated prefix on an actual cancellation.
        self.snapshots.append(value)

    async def event(self, e):
        if e["type"] != "response.done":
            return await super().event(e)
        req = self.require
        response = voice.obj(e.get("response"))
        status = response.get("status")
        detail = voice.obj(response.get("status_details"))
        req(not self.done and self.rid is not None and voice.response_id(e, req) == self.rid,
            "foreign_or_duplicate_interrupt_terminal")
        req(status in ("cancelled", "completed"), "interrupt_old_response_failed")
        outputs = response.get("output")
        req(self.audio_done and self.transcript_done and self.part_done and self.output_done
            and self.assistant_done and isinstance(outputs, list) and len(outputs) == 1,
            "incomplete_interrupt_old_response")
        self.bind_item(voice.obj(outputs[0]).get("id"))
        self.check_transcript(outputs[0])
        source = "".join(self.transcript)
        if status == "completed":
            req(self.nonzero_audio and bool(source.strip())
                and all(v == source for v in self.snapshots), "interrupt_old_transcript_mismatch")
        else:
            req(all(source.startswith(v) for v in self.snapshots), "interrupt_cancelled_snapshot_mismatch")
        self.status = status
        self.reason = detail.get("reason")
        self.done = True
        self.s.finished.add(self.rid)
        return True

    def record(self):
        self.s.ev.turns.append({"session_ref": self.s.runner.anonymous(self.s.session_id),
                                "response_ref": self.s.runner.anonymous(self.rid),
                                "status": self.status, "output_pcm_bytes": self.audio_bytes,
                                "output_sample_rate_hz": voice.OUTPUT_RATE,
                                "terminal_is_semantic_early_cancel": (
                                    self.status == "cancelled" and self.reason == "semantic_early_interrupt")})


class ControlInput:
    """Track the same overlapped mic Item and public partial revisions."""
    def __init__(self, expected, positive, require):
        self.expected, self.positive, self.require = expected, positive, require
        self.item_id = None
        self.started = self.stopped = self.committed = self.final = False
        self.item_added = self.item_done = self.discarded = self.pending = False
        self.revision = self.partials = self.precommit = 0
        self.last_partial_matches = False
        self.match_tick = None
        self.partial_after_cancel = False

    def bind(self, item):
        self.require(voice.ident(item) and self.item_id in (None, item), "interrupt_foreign_input")
        self.item_id = item

    def event(self, e, *, old_active, old_cancelled, fully_sent, now):
        req = self.require
        kind = e["type"]
        if kind == "input_audio_buffer.speech_started":
            req(not self.started and not self.committed, "interrupt_duplicate_speech_start")
            req(old_active, "interrupt_overlap_not_observed", blocked=True)
            self.bind(e.get("item_id"))
            req(type(e.get("audio_start_ms")) is int and e["audio_start_ms"] >= 0, "invalid_speech_offset")
            self.started = True
        elif kind == "input_audio_buffer.speech_stopped":
            req(self.started and not self.stopped and not self.committed, "interrupt_speech_order")
            self.bind(e.get("item_id"))
            req(type(e.get("audio_end_ms")) is int and e["audio_end_ms"] >= 0, "invalid_speech_offset")
            self.stopped = True
        elif kind == "input_audio_buffer.committed":
            req(self.started and self.stopped and not self.committed and fully_sent,
                "interrupt_commit_order")
            self.bind(e.get("item_id"))
            detail = voice.obj(e.get("event"))
            self.pending = detail.get("semantic_interrupt_pending") is True
            req(detail.get("no_response") is not True, "interrupt_no_response_commit")
            self.committed = True
        elif kind == "conversation.item.input_audio_transcription.partial":
            self.bind(e.get("item_id"))
            revision, discarded = e.get("revision"), e.get("discarded")
            req(self.started and not self.final and not self.discarded
                and type(revision) is int and revision > self.revision
                and type(discarded) is bool and e.get("content_index", 0) == 0,
                "interrupt_invalid_partial")
            self.revision = revision
            value = voice.text_field(e.get("partial_transcript"), req)
            self.partials += 1
            if discarded:
                req(not self.positive and self.committed and value == "", "interrupt_discarded_input")
                self.discarded = True
            elif value.strip():
                if not self.committed and old_active:
                    self.precommit += 1
                    # A revision is a replacement snapshot; a contradictory
                    # later snapshot invalidates the previous matching one.
                    match = voice.normalized(value) == self.expected
                    if not match or not self.last_partial_matches:
                        self.match_tick = now if match else None
                    self.last_partial_matches = match
                elif self.positive and old_cancelled and not self.committed:
                    self.partial_after_cancel = True
                elif not self.positive and voice.normalized(value) != self.expected:
                    # A later contradictory provisional snapshot makes the
                    # negative stimulus ambiguous, even after commit.
                    self.last_partial_matches = False
                    self.match_tick = None
        elif kind == "conversation.item.input_audio_transcription.completed":
            self.bind(e.get("item_id"))
            req(self.committed and not self.final and e.get("content_index", 0) == 0,
                "interrupt_asr_final_order")
            req(voice.normalized(voice.text_field(e.get("transcript"), req)) == self.expected,
                "interrupt_asr_transcript_mismatch")
            self.final = True
        elif kind == "conversation.item.input_audio_transcription.failed":
            req(False, "interrupt_asr_failed")
        elif kind in ("conversation.item.added", "conversation.item.done"):
            item = voice.obj(e.get("item"))
            if item.get("role") != "user":
                return False
            self.bind(item.get("id"))
            req(item.get("type") == "message" and isinstance(item.get("content"), list)
                and any(voice.obj(part).get("type") == "input_audio" for part in item["content"]),
                "interrupt_invalid_input_item")
            if kind == "conversation.item.added":
                req(not self.item_added, "interrupt_duplicate_input_item")
                self.item_added = True
            else:
                req(self.item_added and self.committed and not self.item_done, "interrupt_input_item_order")
                self.item_done = True
        elif kind == "input_audio_buffer.cleared":
            req(False, "interrupt_input_cleared")
        else:
            return False
        return True


async def _start_old(session, require):
    runner = session.runner
    runner.budget.generation()
    session.phase = "interrupt_old_input_ack"
    iid = "item_" + secrets.token_hex(12)
    session.inputs.add(iid)
    await session.send("conversation.item.create", item={"id": iid, "type": "message", "role": "user",
                       "content": [{"type": "input_text", "text": OLD_PROMPT}]})
    while True:
        e = await session.receive()
        require(voice.no_tool(e) and not e["type"].startswith("response."), "interrupt_early_response")
        if e["type"] in ("conversation.item.added", "conversation.item.done"):
            require(e["type"] == "conversation.item.added" and voice.obj(e.get("item")).get("id") == iid
                    and voice.obj(e.get("item")).get("role") == "user", "interrupt_foreign_old_input")
            break
    runner.budget.response_create()
    await session.send("response.create")
    session.phase = "interrupt_old_generation"
    return iid


async def one_control(session, fixture, require, *, positive, now=time.monotonic):
    label = "positive" if positive else "negative"
    proof = getattr(session.runner,"interrupt_proof",None)
    old_label = label + "_old"
    confirmed(session.session_readback, require)
    started_at = now()
    milestones = dict.fromkeys(("first_old_audio_ms", "first_uplink_attempt_ms", "speech_onset_ms",
                                "first_valid_partial_ms", "input_commit_ms", "old_cancelled_ms",
                                "restore_ms", "old_terminal_ms", "first_new_audio_ms", "new_terminal_ms",
                                "last_old_audio_ms", "last_new_audio_ms"))

    def observe(name, tick=None):
        if milestones[name] is None:
            milestones[name] = round(((now() if tick is None else tick) - started_at) * 1000, 3)

    iid = await _start_old(session, require)
    old = OldResponse(session, require, iid)
    inp = ControlInput(fixture.expected, positive, require)
    new = None
    feed_started = asyncio.Event()
    frames_sent = 0
    sent_after_cancel = False
    cancel_sample = None
    old_input_done = False
    last_negative_audio_tick = None
    negative_output_after = False
    negative_restore = False
    negative_audio_after_restore = False
    voiced_samples = len(fixture.pcm) // 2
    padded = fixture.pcm + bytes(int(voice.RATE * TAIL_SECONDS) * 2)

    async def feed():
        nonlocal frames_sent, sent_after_cancel
        await feed_started.wait()
        # Reserve every possible automatic generation before the first append,
        # even on a negative control whose expected behavior is no response.
        session.runner.budget.generation()
        start = time.monotonic()
        for offset in range(0, len(padded) // 2, voice.FRAME_SAMPLES):
            if inp.committed:
                break
            end = min(len(padded) // 2, offset + voice.FRAME_SAMPLES)
            await asyncio.sleep(max(0, start + end / voice.RATE - time.monotonic()))
            if inp.committed:
                break
            # If old finishes before any observed overlap, no retry / cleanup
            # generation: reader will return explicit BLOCKED.
            if old.done and not inp.started:
                return
            frames_sent = end
            if cancel_sample is not None and offset < voiced_samples:
                sent_after_cancel = True
            observe("first_uplink_attempt_ms")
            await session.send("input_audio_buffer.append", format="pcm16", sample_rate_hz=voice.RATE,
                               duration_ms=(end-offset)/16, audio_end_ms=end/16,
                               audio=base64.b64encode(padded[offset*2:end*2]).decode("ascii"))

    async def read():
        nonlocal old_input_done, cancel_sample, new, last_negative_audio_tick
        nonlocal negative_output_after, negative_restore, negative_audio_after_restore
        while True:
            e = await session.receive()
            require(voice.no_tool(e), "unexpected_tool")
            kind = e["type"]
            tick = now()
            if kind in ("conversation.item.added", "conversation.item.done") and voice.obj(e.get("item")).get("id") == iid:
                require(not old_input_done and kind == "conversation.item.done"
                        and e["item"].get("role") == "user", "interrupt_duplicate_old_input")
                old_input_done = True
                continue
            if kind == "overlap.decision":
                if e.get("reason") == "semantic_interrupt_restore":
                    meta = voice.obj(e.get("metadata"))
                    require(not positive and not negative_restore and e.get("action") == "listen"
                            and inp.committed and inp.pending and old.rid is not None
                            and meta.get("input_item_id") == inp.item_id and meta.get("response_id") == old.rid,
                            "interrupt_unexpected_restore")
                    require(not old.done, "interrupt_negative_restore_after_old_done", blocked=True)
                    negative_restore = True
                    observe("restore_ms", tick)
                continue
            # An output clear is not itself proof that generation was active.
            if kind == "output_audio_buffer.cleared":
                require(positive and voice.response_id(e, require) == old.rid,
                        "interrupt_unexpected_output_clear")
                continue
            previous_precommit = inp.precommit
            if inp.event(e, old_active=(old.rid is not None and not old.done and old.audio_bytes > 0
                                        and feed_started.is_set()),
                         old_cancelled=old.status == "cancelled", fully_sent=frames_sent >= voiced_samples, now=tick):
                if kind == "input_audio_buffer.speech_started":
                    observe("speech_onset_ms", tick)
                elif kind == "input_audio_buffer.committed":
                    observe("input_commit_ms", tick)
                elif inp.precommit > previous_precommit:
                    observe("first_valid_partial_ms", tick)
                continue
            rid = voice.response_id(e, require)
            if kind == "response.created" and old.rid is not None:
                require(positive and old.done and old.status == "cancelled" and cancel_sample is not None
                        and inp.committed and inp.item_added and inp.item_done and new is None,
                        "interrupt_unexpected_new_response")
                require(inp.item_id not in session.inputs, "interrupt_duplicate_input")
                session.inputs.add(inp.item_id)
                new = voice.AudioOutput(session, require, inp.item_id)
            if old.done:
                require(rid != old.rid and voice.obj(e.get("item")).get("id") != old.item,
                        "interrupt_late_old_event")
                if new is not None:
                    if kind in ("response.output_audio.delta", "response.output_audio_transcript.delta",
                                "response.output_audio.done", "response.done"):
                        require(inp.final, "interrupt_final_before_new_audio_missing")
                    if proof is not None:
                        proof.observe("positive_new",e)
                    before = new.audio_bytes
                    try:
                        consumed = await new.event(e)
                    finally:
                        if new.audio_bytes > before:
                            observe("first_new_audio_ms", tick)
                            milestones["last_new_audio_ms"] = round((tick - started_at) * 1000, 3)
                    if consumed:
                        if new.done:
                            observe("new_terminal_ms", tick)
                            if proof is not None:
                                proof.finish("positive_new","completed",new.audio_bytes)
                            new.record()
                            break
                        continue
                require(not kind.startswith("response.") and not kind.startswith("conversation.item."),
                        "interrupt_unexpected_event")
            else:
                if proof is not None:
                    proof.observe(old_label,e)
                before = old.audio_bytes
                try:
                    consumed = await old.event(e)
                finally:
                    # The output guard counts valid decoded PCM before raising
                    # on the cap; record the observed chunk even on failure.
                    if old.audio_bytes > before:
                        observe("first_old_audio_ms", tick)
                        milestones["last_old_audio_ms"] = round((tick - started_at) * 1000, 3)
                if consumed:
                    if (old.audio_bytes and old.nonzero_audio and old.transcript
                            and not feed_started.is_set() and not old.done
                            and (proof is None or proof.proven(old_label))):
                        require(old_input_done, "interrupt_old_input_done_missing")
                        feed_started.set()
                    if not positive and kind == "response.output_audio.delta":
                        last_negative_audio_tick = tick
                        if negative_restore:
                            negative_audio_after_restore = True
                    if not old.done:
                        continue
                    observe("old_terminal_ms", tick)
                    if old.status == "cancelled":
                        observe("old_cancelled_ms", tick)
                    old.record()
                    require(feed_started.is_set() and inp.started and inp.precommit > 0,
                            "interrupt_overlap_not_observed", blocked=True)
                    if positive:
                        require(old.status == "cancelled", "interrupt_positive_old_completed", blocked=True)
                        require(old.reason == "semantic_early_interrupt", "interrupt_wrong_cancel_reason")
                        require(not inp.committed and not inp.final, "interrupt_cancel_not_early")
                        require(frames_sent < voiced_samples, "interrupt_positive_after_fixture", blocked=True)
                        cancel_sample = frames_sent
                        if proof is not None:
                            proof.finish(old_label,old.status,old.audio_bytes)
                        continue
                    require(old.status == "completed", "interrupt_negative_cancelled")
                    negative_output_after = (last_negative_audio_tick is not None and inp.match_tick is not None
                                             and last_negative_audio_tick - inp.match_tick >= NEGATIVE_WINDOW)
                    require(inp.last_partial_matches and negative_output_after and negative_restore
                            and negative_audio_after_restore and inp.committed and inp.pending,
                            "interrupt_negative_evidence_missing", blocked=True)
                    if proof is not None:
                        proof.finish(old_label,old.status,old.audio_bytes)
                    break
                require(kind not in ("session.created", "session.updated", "session.resumed",
                                     "conversation.item.added", "conversation.item.done"),
                        "interrupt_unexpected_event")
        # Strict quiet tail on the same connected session. A stale old reply,
        # duplicate terminal, or new generation on the negative cannot PASS.
        try:
            async with asyncio.timeout(.5):
                while True:
                    e = await session.receive()
                    kind = e["type"]
                    require(voice.no_tool(e) and not kind.startswith(("response.", "conversation.item."))
                            and kind not in ("input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped",
                                             "input_audio_buffer.committed", "input_audio_buffer.cleared",
                                             "output_audio_buffer.cleared", "session.created", "session.updated",
                                             "session.resumed"), "interrupt_late_or_extra_event")
        except TimeoutError:
            pass

    tasks = [asyncio.create_task(feed()), asyncio.create_task(read())]
    try:
        await asyncio.gather(*tasks)
        require(frames_sent >= voiced_samples and inp.committed and inp.started and inp.stopped,
                "interrupt_input_incomplete")
        if positive:
            require(sent_after_cancel and inp.final and inp.item_done and new is not None and new.done,
                    "interrupt_input_did_not_continue")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        checks = session.ev.checks
        checks.update({label+"_input_samples_sent": frames_sent,
                       label+"_fixture_samples": voiced_samples,
                       label+"_input_duration_ms": round(frames_sent * 1000 / voice.RATE, 3),
                       label+"_precommit_partial_count": inp.precommit,
                       label+"_final_asr_observed": inp.final,
                       label+"_old_audio_bytes": old.audio_bytes,
                       label+"_old_audio_samples": old.audio_bytes // 2,
                       label+"_old_audio_duration_ms": round(old.audio_bytes * 500 / voice.OUTPUT_RATE, 3),
                       label+"_new_audio_bytes": new.audio_bytes if new is not None else 0,
                       label+"_new_audio_samples": new.audio_bytes // 2 if new is not None else 0,
                       label+"_new_audio_duration_ms": round(new.audio_bytes * 500 / voice.OUTPUT_RATE, 3) if new is not None else 0,
                       label+"_milestones_ms": milestones})
        if positive:
            checks.update(positive_early_cancel_observed=cancel_sample is not None,
                          positive_post_cancel_fixture_sent=sent_after_cancel,
                          positive_same_input_partial_after_cancel=inp.partial_after_cancel,
                          positive_new_response_completed=new is not None and new.done)
        else:
            checks.update(negative_reference_partial_matched=inp.last_partial_matches,
                          negative_old_audio_after_reference_window=negative_output_after,
                          negative_associated_restore_observed=negative_restore,
                          negative_old_audio_after_restore=negative_audio_after_restore,
                          negative_final_not_observed=not inp.final,
                          negative_private_keep_not_observed=True)
    session.phase = "ready"


async def semantic_interruption(runner, ev, require):
    fixtures = getattr(runner, "interrupt_fixtures", None)
    require(fixtures is not None, "interrupt_fixtures_required", blocked=True)
    controlled = getattr(runner,"interrupt_proof",None) is not None
    key = runner.voice_keys.get("interrupt" if controlled else "streaming")
    require(bool(key), "interrupt_api_key_required", blocked=True)
    for positive, fixture in ((True, fixtures.positive), (False, fixtures.negative)):
        async with runner.session(ev, key=key, session_config=config(), expected_modalities=["audio"]) as session:
            await one_control(session, fixture, require, positive=positive)
