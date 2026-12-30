"""Bind isolated semantic overlap probes to the pinned Native Cascade runner."""
from copy import copy, deepcopy
from dataclasses import dataclass
import logging
from uuid import uuid4

from .api_asr_routes import ASR_INFO
from .asr_stream_binding import committed_recognition, forget_item
from .stage_io import ENABLED, WIRE
from .semantic_interrupt import Owner
from .semantic_interrupt_text import TextOverlap, is_text_request
from .semantic_interrupt_mailbox import SemanticInterruptMailbox
from .semantic_interrupt_native_port import NativeSemanticProbeStages

FIELD = "omniduplex_semantic_interrupt"
RUNTIME = "_semantic_interrupt_enabled"
TIMEOUT_S = 4.0
PREFLIGHT_EVENT = "omniduplex.semantic_preflight.observed"
log = logging.getLogger(__name__)


@dataclass
class Retained:
    operation_id: str
    input_id: str
    response_id: str
    payload: dict
    bytes: int
    transcript: str | None = None
    stages: NativeSemanticProbeStages | None = None


@dataclass(frozen=True)
class SpeechOwner:
    owner: Owner
    input_id: str
    response_id: str | None


@dataclass(frozen=True)
class EarlyOwner:
    owner: Owner
    input_id: str
    response_id: str
    stream: int
    route: str


class RunnerSemanticInterrupt:
    """One independently reserved audio item, never a listen-only promotion.

    Ordinary user history only receives a Judge-accepted transcript. VAD and
    regular response events retain their existing owners and wire messages.
    """

    def __init__(self, runner, helpers, post):
        self.r = runner
        self.helpers = helpers
        self._post = post
        self.retained = None
        self.speech = None
        self.stages = None
        self.coord = SemanticInterruptMailbox(self)
        self.text = TextOverlap(self)
        self.early = None
        self.early_port = None
        self.early_owner = None

    def semantic_enabled(self):
        return self.r.session.runtime_config.get(RUNTIME) is True

    def emit_preflight(self, input_id, stages, *, text_outcome=None):
        # Only the mailbox can confirm ownership. Send before starting a
        # response, including when an ignored text has no response at all.
        if stages is None or not stages.observations:
            return
        try:
            event = {"type": PREFLIGHT_EVENT, "epoch": self.r.session.epoch,
                     "input_item_id": input_id, "requests": stages.timed_requests()}
            if text_outcome is not None:
                event["text_outcome"] = text_outcome
            if stages.stage_io_observations:
                event["metadata"] = {"vllm_omni": {WIRE: stages.stage_io_observations}}
            self.r.emit(event)
        except Exception:
            log.warning("semantic interrupt performance observation unavailable")

    def post_text(self, turn, verdict, *, probe_finished_at):
        # Private monotonic clock used only for bounded fallback diagnostics.
        self._post("semantic_text_verdict", {"turn": turn, "verdict": verdict,
                                             "probe_finished_at": probe_finished_at})

    def owner(self):
        return Owner(self.r.session.epoch, self.r.session.config_revision)

    def response_id(self):
        session = self.r.session
        return session.active_response_id or (
            session.last_response_id if self.helpers.assistant_playback_active(session) else None
        )

    def _owned(self, probe):
        item = self.retained
        if (item is not None and item.operation_id == probe.request_id
                and item.input_id == probe.input_id and item.response_id == probe.old_response_id):
            return item
        return None

    def has_input(self, probe):
        return self._owned(probe) is not None

    def post(self, result):
        self._post("semantic_interrupt_verdict", {"result": result})

    def offer_output(self, request_id, *, stage_id, fence, finished, output):
        if (self.text.ports or is_text_request(request_id)) and self.text.offer(
            request_id, stage_id=stage_id, fence=fence, finished=finished, output=output,
        ):
            return True
        if self.early_port is not None and self.early_port.offer_output(
            request_id, stage_id=stage_id, fence=fence, finished=finished, output=output,
        ):
            return True
        return self.stages is not None and self.stages.offer_output(
            request_id, stage_id=stage_id, fence=fence, finished=finished, output=output,
        )

    def offer_error(self, request_id):
        if (self.text.ports or is_text_request(request_id)) and self.text.offer(request_id):
            return True
        if self.early_port is not None and self.early_port.offer_error(request_id):
            return True
        return self.stages is not None and self.stages.offer_error(request_id)

    def _early_current(self, owner):
        r = self.r
        speech = self.speech
        if (r.run.closing or r._input_clock is not None
                or not r.session.runtime_config.get(RUNTIME)
                or self.owner() != owner.owner or self.response_id() != owner.response_id
                or speech != SpeechOwner(owner.owner, owner.input_id, owner.response_id)
                or self.retained is not None or (self.stages is not None and self.stages.waiting)
                or r.session.runtime_config.get(ASR_INFO) != owner.route):
            return False
        live = getattr(r.model_state.audio_buffer, "early_live", None)
        return (live is not None and live(owner.input_id, owner.stream, owner.route)
                and getattr(r.out.projector, "active_input_item_id", None) == owner.input_id)

    def observe_early(self, item, stream, route, revision, text):
        response = self.response_id()
        if response is None:
            return
        owner = EarlyOwner(self.owner(), item, response, stream, route)
        if not self._early_current(owner):
            return
        if self.early is None:
            from .early_interruption import EarlyInterruptionGate
            from .early_interruption_native_port import EarlyNativeProbe
            self.early_port = EarlyNativeProbe(self.r.ctx, self.r.plugin, history=self._early_history)
            self.early = EarlyInterruptionGate(
                self._early_decide,
                lambda evidence: self._post("semantic_early_stop_verdict", {"evidence": evidence}),
            )
        self.early_owner = owner
        self.early.observe(owner, revision, text)

    def _early_history(self, evidence):
        if not self._early_current(evidence.owner):
            return []
        return self.prompt_history()

    def prompt_history(self):
        session = self.r.session
        history, item_ids = session.history_for_prompt()
        user_ids = tuple(id_ for msg, id_ in zip(history, item_ids, strict=True)
                         if id_ is not None and msg.get("role") == "user")
        # Cascade's history filter prunes rejected-user bookkeeping. Apply
        # it to a detached snapshot, not the real session state.
        state = copy(self.r.model_state)
        if hasattr(state, "rejected_user_sources"):
            state.rejected_user_sources = set(state.rejected_user_sources)
        prompt_history = self.r.plugin.prepare_prompt_config(
            {"conversation": history, "conversation_item_ids": item_ids,
             "conversation_user_source_ids": dict(zip(user_ids, session.user_source_ids_for_items(user_ids)))},
            state=state, payload={},
        )
        return deepcopy(prompt_history["conversation"])

    async def _early_decide(self, evidence):
        from .early_interruption import EarlyVerdict
        if not self._early_current(evidence.owner):
            return EarlyVerdict.WAIT
        return await self.early_port.decide(evidence)

    def reset_early(self):
        self.early_owner = None
        if self.early is not None:
            self.early.reset()

    def retire_early(self, item, stream):
        owner = self.early_owner
        if owner is not None and owner.input_id == item and owner.stream == stream:
            self.reset_early()

    async def early_stop(self, evidence):
        # Only this mailbox action may mutate output. Never commit the input
        # or call the final Judge here. A newer revision, final boundary,
        # cancellation, replacement or finished response invalidates it.
        owner = evidence.owner
        if (self.early is None or self.early_owner != owner
                or not self.early.is_current(evidence) or not self._early_current(owner)):
            return False
        self.reset_early()
        stopped = await self.r._barge_in_for_overlap(
            {}, {"cancel_reason": "semantic_early_interrupt", "preserve_live_input": True},
        )
        if not stopped or self.r.run.closing:
            return False
        live = getattr(self.r.model_state.audio_buffer, "early_live", None)
        if live is not None and live(owner.input_id, owner.stream, owner.route):
            # Rebase just the captured microphone item onto the new epoch.
            # It now goes through ordinary ASR final + independent Judge.
            self.speech = SpeechOwner(self.owner(), owner.input_id, None)
        return True

    def note_events(self, events):
        if not self.r.session.runtime_config.get(RUNTIME):
            return
        for event in events:
            if getattr(event, "wire_type", None) == "input_audio_buffer.speech_started":
                input_id = getattr(event, "item_id", None)
                if isinstance(input_id, str) and 0 < len(input_id) <= 256:
                    self.reset_early()
                    self.speech = SpeechOwner(self.owner(), input_id, self.response_id())

    def commit(self, event, *, input_id, create_response):
        r = self.r
        session, state = r.session, r.model_state
        if (not session.runtime_config.get(RUNTIME) or r.run.closing or r._input_clock is not None
                or not create_response or not state.speech_since_commit
                or event.get("type") != "input_audio_buffer.commit"
                or not isinstance(input_id, str) or not 0 < len(input_id) <= 256):
            return False
        speech = self.speech
        if speech is None or speech.input_id != input_id or speech.owner != self.owner():
            return False
        self.reset_early()
        self.speech = None
        response = speech.response_id
        if response is None:
            # An older probe cannot acquire a new reply after a newer commit.
            self.invalidate()
            return False
        current = self.response_id()
        if current is None:
            # Original reply already played before the utterance was committed.
            # Normal independent turn admission still makes its own Judge decision.
            self.invalidate()
            return False

        operation_id = uuid4().hex
        reservation = state.audio_buffer.prepare_commit(
            operation_id=operation_id, chunk_period_ms=session.capabilities.chunk_period_ms or 1000,
        )
        if not reservation.payload or reservation.payload.get("is_speech") is not True:
            reservation.rollback()
            return False
        reservation.commit()
        state.input_since_commit = state.speech_since_commit = False
        # Acknowledge the existing projected commit, but avoid history or the
        # regular deferred append slot while the answer is still unknown.
        committed = self.helpers.audio_committed_payload(session, realtime_item_id=input_id)
        committed["semantic_interrupt_pending"] = True
        if isinstance(event.get("realtime_event_id"), str):
            committed["realtime_event_id"] = event["realtime_event_id"]
        r.emit(committed)

        if current != response or self.retained is not None or (self.stages is not None and self.stages.waiting):
            # Bounded first-probe wins. A second commit has no vote over the
            # existing response; its reservation and duck are released.
            session.release_input_bytes(reservation.byte_count)
            forget_item(state.audio_buffer, input_id, discarded=True)
            self._restore_ids(input_id, response)
            return True

        item = Retained(operation_id, input_id, response, reservation.payload, reservation.byte_count)
        self.retained = item
        try:
            def asr_prompt(probe):
                if self._owned(probe) is not item:
                    raise RuntimeError("semantic_interrupt_input_retired")
                return r.plugin.semantic_asr_prompt(item.payload)

            # Capture specifically the same committed history contract as the
            # ordinary Judge. Never add unplayed generated assistant text.
            history, item_ids = session.history_for_prompt()
            user_ids = tuple(id_ for msg, id_ in zip(history, item_ids, strict=True)
                             if id_ is not None and msg.get("role") == "user")
            prompt_history = r.plugin.prepare_prompt_config(
                {"conversation": history, "conversation_item_ids": item_ids,
                 "conversation_user_source_ids": dict(zip(user_ids, session.user_source_ids_for_items(user_ids)))},
                state=state, payload=item.payload,
            )
            history = deepcopy(prompt_history["conversation"])

            def judge_prompt(probe, transcript):
                if self._owned(probe) is not item:
                    raise RuntimeError("semantic_interrupt_input_retired")
                item.transcript = transcript
                return r.plugin.semantic_judge_prompt(transcript, history, **({"capture": True} if session.runtime_config.get(ENABLED) is True else {}))

            asr_route = session.runtime_config.get(ASR_INFO)

            async def remote_transcribe(probe):
                # Route and retained PCM are exclusively session-owned. Use
                # the ordinary Worker transport, but do not emit a transcript
                # or submit a normal turn before the Judge votes.
                from .api_asr_observation import observe_committed
                from .api_asr_worker import EmptyASRTranscript

                async def recognize_owned(route, audio):
                    return await committed_recognition(state.audio_buffer, route, audio)

                def current():
                    return (not r.run.closing and self.owner() == probe.owner
                            and self._owned(probe) is item
                            and session.runtime_config.get(ASR_INFO) == asr_route)

                if not current():
                    return None
                try:
                    text = await observe_committed(
                        recognize_owned, asr_route, {**item.payload, "realtime_item_id": item.input_id},
                        r.emit, epoch=probe.owner.epoch,
                    )
                except EmptyASRTranscript:
                    # Existing no-verdict path restores the owned old reply.
                    # Never promote this input or call Judge for empty text.
                    return None
                return text if current() else None

            self.stages = NativeSemanticProbeStages(
                r.ctx, asr_stage=0, judge_stage=r.plugin.judge, asr_prompt=asr_prompt,
                judge_prompt=judge_prompt, asr_text=r.plugin.semantic_asr_text,
                judge_text=r.plugin.semantic_judge_text,
                remote_transcribe=remote_transcribe if asr_route else None,
            )
            item.stages = self.stages
            yes, no = r.plugin.semantic_judge_labels()
            started = self.coord.start(
                request_id=operation_id, input_id=input_id, old_response_id=response,
                timeout_s=TIMEOUT_S, stages=self.stages, yes_label=yes, no_label=no,
            )
            if started is not None:
                return True
        except Exception:
            log.warning("semantic interrupt preflight could not start")
        self._release(item)
        self._restore_ids(input_id, response)
        return True

    async def cancel_owned(self, probe):
        if (self.r.run.closing or self.owner() != probe.owner
                or self.response_id() != probe.old_response_id or not self.has_input(probe)):
            return False
        return await self.r._barge_in_for_overlap(
            {}, {"cancel_reason": "semantic_interrupt_accepted"},
        )

    async def next_reply(self, probe):
        r = self.r
        item = self._owned(probe)
        if item is None:
            return
        transcript = item.transcript
        self._release(item, discard_partial=False)
        if r.run.closing or not transcript or self.response_id() is not None:
            forget_item(r.model_state.audio_buffer, item.input_id, discarded=True)
            return
        session = r.session
        if session.config_revision != probe.owner.config_revision or session.epoch not in (
            probe.owner.epoch, probe.owner.epoch + 1,
        ):
            forget_item(r.model_state.audio_buffer, item.input_id, discarded=True)
            return
        if not session.runtime_config.get(RUNTIME):
            forget_item(r.model_state.audio_buffer, item.input_id, discarded=True)
            return
        self.helpers.commit_audio_input(session, realtime_item_id=item.input_id)
        if not session.update_input_transcript(
            item.input_id, transcript, audio_part=session.input_audio_part(item.input_id),
        ):
            forget_item(r.model_state.audio_buffer, item.input_id, discarded=True)
            return
        forget_item(r.model_state.audio_buffer, item.input_id)
        r.emit({"type": "input.transcribed", "transcript": transcript, "epoch": session.epoch,
                "realtime_item_id": item.input_id})
        self.emit_preflight(item.input_id, item.stages)
        # Stage 2, not a second ASR/Judge trip. Cascade builds this prompt
        # from the authenticated conversation, including the accepted audio item.
        await r._start_append({"type": "semantic_interrupt", "realtime_item_id": item.input_id},
                              final=True, precreate_response=True, operation_id=item.operation_id)

    def _release(self, item, *, discard_partial=True):
        if self.retained is item:
            self.retained = None
            if discard_partial:
                forget_item(self.r.model_state.audio_buffer, item.input_id, discarded=True)
            self.r.session.release_input_bytes(item.bytes)

    def discard(self, probe):
        item = self._owned(probe)
        if item is not None:
            self._release(item)

    def restore(self, probe):
        self._restore_ids(probe.input_id, probe.old_response_id)

    def _restore_ids(self, input_id, response_id):
        self.r._emit_events([self.helpers.overlap_decision_event(
            self.r.session, {"action": "listen", "reason": "semantic_interrupt_restore",
                             "input_item_id": input_id, "response_id": response_id},
        )])

    def invalidate(self, *, restore=True):
        self.reset_early()
        self.speech = None
        item = self.retained
        task = self.coord.cancel_pending()
        if item is not None:
            self._release(item)
            if restore and self.response_id() == item.response_id:
                self._restore_ids(item.input_id, item.response_id)
        return task
