"""Observable final text decision controls. No private Stage verdict inferred."""
from __future__ import annotations

import asyncio
import secrets

try:
    from . import realtime_acceptance_voice as voice
    from .realtime_acceptance_interrupt import OldResponse
except ImportError:
    import realtime_acceptance_voice as voice
    from realtime_acceptance_interrupt import OldResponse

YES_PROMPT = "请只回答两个汉字：你好。"
IDLE_NO_PROMPT = "这条是备注，不用回复。"
OVERLAP_NO_PROMPT = "嗯，我只是附和，这条不用回复。"
# Ambiguous former NO stimulus is a separate manual model-quality observation,
# not a deterministic acceptance control (see REALTIME_TEST_CONFIG.md).
OLD_PROMPT = "请朗读一到十的中文数字，逐个读，不要解释。"
CONTROLS = ((False, True), (False, False), (True, True), (True, False))
DECISIONS = frozenset(("text_judging", "text_released", "text_listen", "text_interrupt",
                       "text_fallback", "text_cancelled"))


def control_label(overlap, positive):
    return ("overlap" if overlap else "idle") + ("_yes" if positive else "_no")


def observe(record, event, phase):
    """Bounded fixed counts only; observation never grants protocol success."""
    kind = event.get("type")
    cleanup = phase == "session_close"
    if cleanup and (not voice.no_tool(event) or
                    (isinstance(kind, str) and kind.startswith(
                        ("input_audio_buffer.", "conversation.item.input_audio_transcription.")))):
        record["cleanup_protocol_conflict"] = True
    if kind == "overlap.decision":
        reason = event.get("reason")
        label = reason if isinstance(reason, str) and reason in DECISIONS else "other"
        counts = record["cleanup_decisions" if cleanup else "decisions"]
        counts[label] = counts.get(label, 0) + 1
    elif cleanup and isinstance(kind, str) and kind.startswith("response."):
        record["cleanup_response_events"] += 1


def step(session, record, phase):
    record["phase"] = phase
    session.phase = "judge_" + phase


def config():
    body = voice.session_config(voice=False)
    body["audio"]["input"].pop("turn_detection")
    body.update(turn_detection=None, input_modalities=["text"],
                overlap_policy="semantic_interrupt", max_output_tokens=96)
    return body


def confirmed(session, require):
    readback = session.session_readback
    voice.validate_ready(readback, require)
    turns = [obj["turn_detection"] for obj in (readback, voice.obj(voice.obj(readback.get("audio")).get("input")))
             if "turn_detection" in obj]
    require(turns and all(value is None for value in turns), "manual_turn_unconfirmed", blocked=True)
    require(readback.get("input_modalities") == ["text"]
            and readback.get("overlap_policy") == "semantic_interrupt"
            and readback.get("playback_commit_policy") == "ack_only",
            "semantic_interrupt_unconfirmed", blocked=True)


async def send_text(session, prompt):
    session.runner.budget.generation()
    iid = "item_" + secrets.token_hex(12)
    session.inputs.add(iid)
    await session.send("conversation.item.create", item={"id": iid, "type": "message", "role": "user",
                       "content": [{"type": "input_text", "text": prompt}]})
    session.runner.budget.response_create()
    await session.send("response.create")
    return iid


class TextDecision:
    """Public protocol semantics; no reliance on absence of private IJ calls."""

    def __init__(self, iid, old, require):
        self.iid, self.old, self.require = iid, old, require
        self.added = self.done = self.judging = self.released = self.ignored = self.interrupted = False

    def event(self, e):
        kind = e["type"]
        req = self.require
        item = voice.obj(e.get("item"))
        if kind in ("conversation.item.added", "conversation.item.done") and item.get("role") == "user":
            if item.get("id") != self.iid:
                return False
            req(item.get("type") == "message" and any(voice.obj(p).get("type")=="input_text"
                for p in item.get("content", [])), "judge_wrong_text_item")
            if kind.endswith(".added"):
                req(not self.added, "judge_duplicate_text_item")
                self.added = True
            else:
                req(self.added and not self.done, "judge_text_item_order")
                self.done = True
            return True
        if kind != "overlap.decision":
            return False
        reason = e.get("reason")
        meta = voice.obj(e.get("metadata"))
        req(reason in ("text_judging", "text_released", "text_listen", "text_interrupt",
                       "text_fallback", "text_cancelled"), "judge_unexpected_text_decision")
        req(meta.get("input_item_id") == self.iid and meta.get("response_id") == self.old,
            "judge_foreign_decision")
        if reason == "text_judging":
            req(self.added and not self.judging, "judge_duplicate_or_early_decision")
            self.judging = True
        else:
            req(self.judging and not self.ignored and not self.released, "judge_decision_order")
            req(reason not in ("text_fallback", "text_cancelled"),
                "judge_final_decision_unconfirmed", blocked=True)
            if reason == "text_interrupt":
                req(self.old is not None and not self.interrupted and e.get("action") == "barge_in",
                    "judge_invalid_text_interrupt")
                self.interrupted = True
            elif reason == "text_released":
                self.released = True
            elif reason == "text_listen":
                req(not self.interrupted and e.get("action")=="listen", "judge_invalid_ignore")
                self.ignored = True
        return True


def require_text_only(e, require):
    require(voice.no_tool(e), "unexpected_tool")
    require(not e["type"].startswith(("input_audio_buffer.", "conversation.item.input_audio_transcription.")),
            "judge_text_unexpected_audio_input")


async def run_control(session, require, *, overlap, positive, record):
    label = control_label(overlap, positive)
    session.judge_observation = lambda event, phase: observe(record, event, phase)
    step(session, record, "readback")
    confirmed(session, require)
    old, old_input, decision, new = None, None, None, None
    if overlap:
        step(session, record, "seed_submit")
        old_input = TextDecision(await send_text(session, OLD_PROMPT), None, require)
        old = OldResponse(session, require, old_input.iid)
        step(session, record, "seed_generation")
    else:
        step(session, record, "stimulus_submit")
        decision = TextDecision(await send_text(session, YES_PROMPT if positive else IDLE_NO_PROMPT), None, require)
        step(session, record, "await_final_decision")
    old_pcm_at_decision = None
    while True:
        e = await session.receive()
        require_text_only(e, require)
        kind = e["type"]
        if decision and decision.event(e):
            if decision.ignored:
                step(session, record, "verify_ignored")
                require(not positive and new is None, "judge_expected_reply")
                # Definitive NO, not a timeout or generic listen notification.
                if old:
                    require(not old.done, "judge_overlap_ended_before_ignore", blocked=True)
                    old_pcm_at_decision = old.audio_bytes
                else:
                    break
            if decision.released:
                step(session, record, "verify_reply")
                require(positive, "judge_expected_ignore")
            continue
        if old_input and not old_input.released and old_input.event(e):
            require(not old_input.ignored, "judge_old_prompt_ignored", blocked=True)
            continue
        if old_input and kind in ("conversation.item.added", "conversation.item.done") and voice.obj(e.get("item")).get("id")==old_input.iid:
            require(old_input.event(e), "judge_old_input_order")
            continue
        if old and not old.done:
            if kind == "output_audio_buffer.cleared":
                require(positive and decision is not None and voice.response_id(e, require)==old.rid,
                        "judge_unexpected_clear")
                continue
            require(old_input.released, "judge_seed_not_released")
            if await old.event(e):
                if decision is None and old.audio_bytes and old.nonzero_audio and old.transcript and not old.done:
                    step(session, record, "stimulus_submit")
                    decision = TextDecision(await send_text(session, YES_PROMPT if positive else OVERLAP_NO_PROMPT),
                                            old.rid, require)
                    step(session, record, "await_final_decision")
                if old.done:
                    old.record()
                    require(decision is not None, "judge_overlap_not_observed", blocked=True)
                    if positive:
                        require(old.status=="cancelled" and old.reason=="text_interrupt",
                                "judge_old_not_semantically_cancelled", blocked=old.status=="completed")
                    else:
                        require(old.status=="completed", "judge_unexpected_negative_cancel")
                        require(decision.ignored and old_pcm_at_decision is not None
                                and old.audio_bytes > old_pcm_at_decision,
                                "judge_overlap_keep_unconfirmed", blocked=True)
                        break
                continue
        if kind == "response.created":
            require(decision is not None and positive and decision.released and not decision.ignored,
                    "judge_unexpected_reply")
            if old:
                require(old.status=="cancelled" and decision.interrupted, "judge_interrupt_not_confirmed")
            require(new is None, "judge_duplicate_reply")
            new = voice.AudioOutput(session, require, decision.iid, expected_reply="你好")
        if new is not None and await new.event(e):
            if new.done:
                new.record()
                break
            continue
        require(not kind.startswith(("response.", "conversation.item.")) and kind != "output_audio_buffer.cleared",
                "judge_unexpected_event")
    require(decision is not None and decision.added and decision.judging,
            "judge_final_decision_unconfirmed", blocked=True)
    # NO is a public, associated terminal decision, not a missing response.
    require((positive and new is not None and new.done and decision.done)
            or (not positive and decision.ignored), "judge_final_effect_missing")
    step(session, record, "quiet_tail")
    try:
        async with asyncio.timeout(.55):
            while True:
                e = await session.receive()
                require_text_only(e, require)
                require(not e["type"].startswith(("response.", "conversation.item."))
                        and e["type"] not in ("overlap.decision", "output_audio_buffer.cleared"),
                        "judge_late_or_extra_event")
    except TimeoutError:
        pass
    step(session, record, "verified")
    session.ev.checks[label] = {"final_decision": "reply" if positive else "ignore",
                               "old_stream_cancelled": bool(old and old.status=="cancelled"),
                               "old_stream_completed": bool(old and old.status=="completed"),
                               "public_decision_only": True}


async def run_case(runner, ev, require):
    key = runner.voice_keys.get("streaming")
    require(bool(key), "judge_api_key_required", blocked=True)
    records = {control_label(overlap, positive): {
        "status":"NOT_RUN", "phase":"not_started", "decisions":{},
        "cleanup_decisions":{}, "cleanup_response_events":0,
    } for overlap, positive in CONTROLS}
    ev.checks["judge_controls"] = records
    first_mismatch = None
    for overlap, positive in CONTROLS:
        record = records[control_label(overlap, positive)]
        record.update(status="RUNNING", phase="admission")
        ready_before = ev.ready_connections
        close_attempts_before = ev.graceful_close_attempts
        close_acks_before = ev.graceful_close_acks
        errors_before = len(ev.server_errors)
        try:
            async with runner.session(ev, key=key, session_config=config(), expected_modalities=["audio"]) as session:
                await run_control(session, require, overlap=overlap, positive=positive, record=record)
                record["phase"] = "closing"
            record.update(status="PASS", phase="closed", session_close_confirmed=True)
        except Exception as exc:
            # Report status is observational; the original error propagates
            # unchanged to the existing case classifier.
            blocked = getattr(exc, "blocked", None)
            record["status"] = ("BLOCKED" if blocked is True else
                                "FAIL" if blocked is False else "INCOMPLETE")
            # Only a definitive, correctly associated verdict opposite to
            # the expectation may permit the next independent session.
            # The original FAIL is retained; all other failures stop.
            code = getattr(exc, "code", None)
            mismatch = (blocked is False and
                        code in ("judge_expected_ignore", "judge_expected_reply"))
            close_confirmed = (
                ev.ready_connections == ready_before + 1
                and ev.graceful_close_attempts == close_attempts_before + 1
                and ev.graceful_close_acks == close_acks_before + 1
            )
            record["session_close_confirmed"] = close_confirmed
            if mismatch:
                record["reason"] = code
                if (close_confirmed and len(ev.server_errors) == errors_before
                        and not record["cleanup_decisions"]
                        and not record.get("cleanup_protocol_conflict")):
                    if first_mismatch is None:
                        first_mismatch = exc
                    continue
            raise
        finally:
            if record["status"] == "RUNNING":
                record["status"] = "INCOMPLETE"
    if first_mismatch is not None:
        raise first_mismatch
