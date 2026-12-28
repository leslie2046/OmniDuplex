"""Explicit text turns share Native's playback gate and cancellation fence."""
import asyncio
import logging
import re
from dataclasses import dataclass
from time import monotonic

from .early_interruption import EarlyVerdict
from .early_interruption_native_port import EarlyNativeProbe, _prompt, _sampling, interruption_verdict
from .semantic_interrupt import Owner, Verdict, judge_verdict

log = logging.getLogger(__name__)

TEXT_POLICY = "omniduplex_text_overlap"
DEADLINE_S = 1.0
_ROLE = "auxiliary-semantic-text"
_REQUEST = re.compile(r"(?:^|\.r\.)auxiliary-semantic-text-[0-9a-f]{32}$")


def is_text_request(request_id):
    return isinstance(request_id, str) and _ROLE in request_id and bool(_REQUEST.search(request_id))


@dataclass(frozen=True, slots=True)
class TextTurn:
    owner: Owner
    response_id: str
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
        for probe in self.ports:
            port = probe.port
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
        if self.pending and not old:
            # Playback finished while the verdict is in flight. The pending
            # create still owns this input until the mailbox sees the result.
            return self.pending.sources == session.pending_user_source_ids()
        if (not old or r.run.closing or not session.capabilities.supports_text_only_turn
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
        policy = session.runtime_config.get(TEXT_POLICY, session.config.overlap_policy)
        if self.bridge.semantic_enabled() or policy == "semantic_interrupt":
            self._notify(turn, "judging")
            self.task = asyncio.create_task(self._judge(turn, "\n".join(t for _, t in inputs)))
            r._background_tasks.add(self.task)
            self.task.add_done_callback(r._background_tasks.discard)
        elif policy == "barge_in_on_speech":
            await self.decide(turn, True, True)
        else:
            self._notify(turn, "queued")
        return True

    async def _judge(self, turn, text):
        # Both probes use the configured Judge stage, never ASR, LLM or TTS.
        # Dedicated slots keep microphone probes and their late events isolated.
        interrupt = reply = None
        try:
            r = self.r
            history = self.bridge.prompt_history()
            stop, respond = self.ports = tuple(EarlyNativeProbe(r.ctx, r.plugin) for _ in range(2))
            yes, no = r.plugin.semantic_judge_labels()
            async with asyncio.timeout(turn.deadline - monotonic()):
                async with asyncio.TaskGroup() as group:
                    a = group.create_task(stop.port._submit(
                        turn, r.plugin.judge, _prompt(r.plugin, text, history, final_text=True),
                        sampling_transform=_sampling, observe=False, request_role=_ROLE))
                    b = group.create_task(respond.port._submit(
                        turn, r.plugin.judge, r.plugin.semantic_judge_prompt(text, history, typed=True),
                        observe=False, request_role=_ROLE))
            label = interruption_verdict(r.plugin.semantic_judge_text(a.result()))
            verdict = judge_verdict(r.plugin.semantic_judge_text(b.result()), yes_label=yes, no_label=no)
            if label != EarlyVerdict.WAIT and verdict != Verdict.UNKNOWN:
                interrupt, reply = label == EarlyVerdict.INTERRUPT, verdict == Verdict.YES
        except Exception as exc:
            # Never include user text, provider payloads or exception messages.
            log.warning("text overlap judge fallback exception_class=%s", type(exc).__name__)
        self.bridge.post_text(turn, interrupt, reply)

    async def decide(self, turn, interrupt, reply):
        if self.pending is not turn:
            return
        self.task = None
        self.ports = ()
        if self.r.run.closing or self.r.session.pending_user_source_ids() != turn.sources:
            return
        current = self.bridge.response_id()
        if (turn.owner != self.bridge.owner() or current not in (None, turn.response_id)
                or monotonic() >= turn.deadline or reply is None):
            self._notify(turn, "fallback")
            return
        stopped = False
        if interrupt and current == turn.response_id:
            stopped = await self.r._barge_in_for_overlap(
                {}, {"cancel_reason": "text_interrupt", "preserve_live_input": True})
            if not stopped or self.r.run.closing:
                return
        if not reply:
            # Leave the actual user message in history. Only retire reply eligibility.
            self.r.session.reset_unanswered_user_items()
            self.pending = None
            self._notify(turn, "stop" if stopped else "listen", "barge_in" if stopped else "listen")
        elif stopped:
            self._notify(turn, "interrupt", "barge_in")
        elif self.bridge.response_id():
            self._notify(turn, "queued")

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
