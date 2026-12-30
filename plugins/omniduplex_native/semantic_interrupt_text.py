"""Explicit text turns share Native's playback gate and cancellation fence."""
import asyncio
import logging
import re
from dataclasses import dataclass
from time import monotonic

from .semantic_interrupt_native_port import NativeSemanticProbeStages
from .stage_io import ENABLED
from .semantic_interrupt import Owner, Verdict, judge_verdict

# Head runs in the vLLM API process, whose console handler is configured on
# the vllm logger tree (not on arbitrary plugin module names). Do not depend
# on root/lastResort handler behavior or change process-wide logging config.
log = logging.getLogger("vllm.omniduplex.semantic_interrupt_text")

TEXT_POLICY = "omniduplex_text_overlap"
DEADLINE_S = 1.0
_ROLE = "auxiliary-semantic-text"
_REQUEST = re.compile(r"(?:^|\.r\.)auxiliary-semantic-text-[0-9a-f]{32}$")


def is_text_request(request_id):
    return isinstance(request_id, str) and _ROLE in request_id and bool(_REQUEST.search(request_id))


@dataclass(frozen=True, slots=True)
class TextTurn:
    owner: Owner
    response_id: str | None
    sources: tuple[int, ...]
    input_ids: tuple[str, ...]
    event_id: str | None
    deadline: float

    @property
    def input_id(self):
        return self.input_ids[-1]


class TextOverlap:
    """Only the runner mailbox may consume input, stop playback or start a reply."""

    def __init__(self, bridge):
        self.bridge = bridge
        self.r = bridge.r
        self.pending = None
        self.task = None
        self.ports = ()

    def offer(self, request_id, **output):
        for port in self.ports:
            handled = port.offer_output(request_id, **output) if output else port.offer_error(request_id)
            if handled:
                return True
        # Cancellation can race a late stage result. Never project it to the client.
        return is_text_request(request_id)

    def _notify(self, turn, reason, action="listen"):
        self.r._emit_events([self.bridge.helpers.overlap_decision_event(self.r.session, {
            "action": action, "reason": "text_" + reason, "input_item_id": turn.input_id,
            "response_id": turn.response_id,
            **({"ignored_input_item_ids": list(turn.input_ids)}
               if reason == "listen" and len(turn.input_ids) > 1 else {}),
        })])

    def _retire(self):
        self.pending = None
        self.ports = ()
        if self.task is not None:
            self.task.cancel()
            self.task = None

    async def accept(self, event):
        r, session = self.r, self.r.session
        old = self.bridge.response_id()
        policy = session.runtime_config.get(TEXT_POLICY, getattr(session.config, "overlap_policy", None))
        semantic = self.bridge.semantic_enabled() or policy == "semantic_interrupt"
        if (not (old or self.pending or semantic) or r.run.closing or
                not session.capabilities.supports_text_only_turn
                or r.model_state.committed_audio_payload is not None or event.get("response")
                or not session.unanswered_user_items()):
            return False
        sources = session.pending_user_source_ids()
        if not sources:
            return False
        if self.pending and self.pending.sources == sources:
            # A repeated create cannot submit the same turn or restart its deadline.
            return True
        history, ids = session.history_for_prompt()
        inputs = [(key, msg["content"]) for msg, key in zip(history, ids, strict=True)
                  if key and msg.get("role") == "user" and isinstance(msg.get("content"), str)
                  and (source := session.user_source_ids_for_items((key,))) and source[0] in sources]
        if len(inputs) != len(sources):
            return False
        self._retire()
        turn = TextTurn(self.bridge.owner(), old, sources, tuple(key for key, _ in inputs),
                        event.get("realtime_event_id"), monotonic() + DEADLINE_S)
        self.pending = turn
        r.memory.note_committed_input(event, has_new_user_input=True)
        if semantic:
            self._notify(turn, "judging")
            self.task = asyncio.create_task(self._judge(turn, "\n".join(t for _, t in inputs)))
            r._background_tasks.add(self.task)
            self.task.add_done_callback(r._background_tasks.discard)
        elif policy == "barge_in_on_speech":
            await self.decide(turn, Verdict.YES)
        elif old:
            self._notify(turn, "queued")
        # Explicit listen-only creates arriving just after the old reply ends
        # retain the pending set; the mailbox releases it normally.
        return True

    async def _judge(self, turn, text):
        # Full text has no early acoustic decision. Use exactly the same
        # final RJ prompt/labels as the committed-audio semantic preflight.
        # This private request is isolated from streaming microphone probes.
        verdict = Verdict.UNKNOWN
        try:
            r = self.r
            history = self.bridge.prompt_history()
            port = NativeSemanticProbeStages(
                r.ctx, asr_stage=0, judge_stage=r.plugin.judge,
                asr_prompt=lambda _: {}, judge_prompt=lambda *_: {},
                asr_text=lambda _: None, judge_text=r.plugin.semantic_judge_text,
            )
            self.ports = (port,)
            yes, no = r.plugin.semantic_judge_labels()
            async with asyncio.timeout(turn.deadline - monotonic()):
                capture = {"capture": True} if r.session.runtime_config.get(ENABLED) is True else {}
                prompt = r.plugin.semantic_judge_prompt(text, history, **capture)
                output = await port._submit(turn, r.plugin.judge, prompt, request_role=_ROLE)
            verdict = judge_verdict(r.plugin.semantic_judge_text(output), yes_label=yes, no_label=no)
        except Exception as exc:
            log.warning("text overlap judge fallback exception_class=%s", type(exc).__name__)
        self.bridge.post_text(turn, verdict, probe_finished_at=monotonic())

    async def decide(self, turn, verdict, *, probe_finished_at=None):
        if self.pending is not turn:
            return
        self.task = None
        ports, self.ports = self.ports, ()
        if self.r.run.closing or self.r.session.pending_user_source_ids() != turn.sources:
            return
        current = self.bridge.response_id()
        # Preserve the existing ordered fallback predicates. Emit one fixed
        # classification only when a fallback is actually published; no
        # prompt, verdict text, item ID, or new wire fields.
        now = monotonic()
        cause = None
        if turn.owner != self.bridge.owner():
            cause = "owner_changed"
        elif current not in (None, turn.response_id):
            cause = "response_changed"
        elif now >= turn.deadline:
            cause = "deadline_expired"
        elif verdict is not Verdict.YES and verdict is not Verdict.NO:
            cause = "unknown_verdict"
        if ports and cause not in ("owner_changed", "response_changed"):
            # A fallback can have only a submit observation. Never classify
            # it as an RJ NO or report the deadline as a finish time.
            outcome = "fallback" if cause else "ignore" if verdict is Verdict.NO else "reply"
            self.bridge.emit_preflight(turn.input_id, ports[0], text_outcome=outcome)
        if cause is not None:
            remaining = turn.deadline - now
            bucket = ("expired" if remaining <= 0 else
                      "remaining_le_500ms" if remaining <= .5 else "remaining_gt_500ms")
            probe_budget = ("unknown" if probe_finished_at is None else
                            "expired" if probe_finished_at >= turn.deadline else "within")
            log.warning("text overlap judge fallback cause=%s budget=%s probe_budget=%s",
                        cause, bucket, probe_budget)
            self._notify(turn, "fallback")
            return
        if verdict is Verdict.NO:
            # Final RJ NO never cancels old audio. Keep the submitted messages
            # in history, retiring only their eligibility for a new answer.
            self.r.session.reset_unanswered_user_items()
            self.pending = None
            self._notify(turn, "listen")
            return
        if current is not None and current == turn.response_id:
            stopped = await self.r._barge_in_for_overlap(
                {}, {"cancel_reason": "text_interrupt", "preserve_live_input": True})
            if not stopped or self.r.run.closing:
                return
            self._notify(turn, "interrupt", "barge_in")

    async def release(self):
        turn, r = self.pending, self.r
        if not turn or r.run.closing:
            return
        session = r.session
        # The standard append consumes the whole pending set. A subsequent
        # create must own any changed set, including a newly added item.
        if turn.sources != session.pending_user_source_ids():
            self._retire()
            self._notify(turn, "cancelled")
            return
        if self.task is not None or self.bridge.helpers.response_in_progress(session, r.tasks) or r.tasks.append_tasks:
            return
        if r.model_state.committed_audio_payload is not None:
            return
        self.pending = None
        self._notify(turn, "released")
        await r._start_response_from_committed_audio(event_id=turn.event_id)
