"""Route private preflight results onto one Native session owner's mailbox.

This controller owns decision identity, not audio/turn resources. The runner's
callbacks must apply a commit or cleanup to the captured audio reservation and
must check that downstream work is still fenced when a cancellation awaits.
"""
import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from typing import Protocol

from .semantic_interrupt import Effect, Owner, Probe, SemanticInterruptGate, Verdict
from .semantic_interrupt_probe import InterruptProbeStages, run_judge_preflight


@dataclass(frozen=True, slots=True)
class ProbeResult:
    probe: Probe
    verdict: Verdict


class InterruptMailbox(Protocol):
    def owner(self) -> Owner: ...

    def response_id(self) -> str | None:
        """Active generation or still-playing response, never bare last ID."""

    def has_input(self, probe: Probe) -> bool:
        """Verify the same retained input and operation still belong to this probe."""

    def post(self, result: ProbeResult) -> None:
        """Enqueue onto this session's ordinary mailbox; never apply directly."""

    async def cancel_owned(self, probe: Probe) -> bool:
        """Cancel only the still-active response captured by the probe."""

    async def next_reply(self, probe: Probe) -> None:
        """Consume exactly the retained, already-judged input once."""

    def discard(self, probe: Probe) -> None:
        """Release only that input's retained bytes, not the live microphone buffer."""

    def restore(self, probe: Probe) -> None:
        """Emit an ID-scoped result; must not reschedule any consumed audio."""


class SemanticInterruptMailbox:
    """Serial coordination with independent, deadline-limited stage requests."""

    def __init__(self, mailbox: InterruptMailbox, *, now: Callable[[], float] = monotonic):
        self.mailbox = mailbox
        self.now = now
        self.gate = SemanticInterruptGate()
        self._task: asyncio.Task | None = None

    def start(self, *, request_id: str, input_id: str, old_response_id: str,
              timeout_s: float, stages: InterruptProbeStages,
              yes_label: str = "YES", no_label: str = "NO") -> Probe | None:
        if self._task is not None and not self._task.done():
            return None
        if self.mailbox.response_id() != old_response_id:
            return None
        probe = self.gate.begin(
            self.mailbox.owner(), request_id=request_id, input_id=input_id,
            old_response_id=old_response_id, now=self.now(), timeout_s=timeout_s,
        )
        if probe is None:
            return None
        self._task = asyncio.create_task(
            self._run(stages, probe, yes_label=yes_label, no_label=no_label),
            name="semantic-interrupt-preflight",
        )
        return probe

    async def _run(self, stages, probe: Probe, *, yes_label: str, no_label: str) -> None:
        verdict = await run_judge_preflight(
            probe, stages, yes_label=yes_label, no_label=no_label, now=self.now,
        )
        if self.gate.pending is probe:
            self.mailbox.post(ProbeResult(probe, verdict))

    async def result(self, event: ProbeResult) -> Effect:
        """Must run on the Native owner mailbox, not on the Stage callback."""
        probe = event.probe
        if self.gate.pending is not probe:
            return Effect.IGNORE
        if not self.mailbox.has_input(probe):
            self.gate.invalidate()
            return Effect.IGNORE
        action = self.gate.complete(
            probe, event.verdict, owner=self.mailbox.owner(),
            playing_response_id=self.mailbox.response_id(), now=self.now(),
        )
        if action.effect is Effect.REPLACE:
            if not await self.mailbox.cancel_owned(probe):
                self.mailbox.discard(probe)
                if self.mailbox.response_id() == probe.old_response_id:
                    self.mailbox.restore(probe)
                return Effect.DISCARD
            if self.mailbox.has_input(probe):
                await self.mailbox.next_reply(probe)
        elif action.effect is Effect.NEW_REPLY:
            await self.mailbox.next_reply(probe)
        elif action.effect is Effect.RESTORE:
            self.mailbox.discard(probe)
            self.mailbox.restore(probe)
        elif action.effect is Effect.DISCARD:
            self.mailbox.discard(probe)
        return action.effect

    def cancel_pending(self) -> asyncio.Task | None:
        """Invalidate synchronously on mailbox close; teardown can join the task."""
        probe = self.gate.invalidate()
        if probe is not None and self.mailbox.has_input(probe):
            self.mailbox.discard(probe)
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
        return task
