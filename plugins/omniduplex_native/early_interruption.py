"""Bounded, provisional streaming-ASR interruption judgement.

This controller never commits input, cancels a response, or schedules LLM work.
The runner's serialized mailbox must independently fence the eventual decision.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
from time import monotonic
from typing import Callable, Awaitable, Hashable
import unicodedata


class EarlyVerdict(str, Enum):
    INTERRUPT = "INTERRUPT"
    KEEP = "KEEP"
    WAIT = "WAIT"


@dataclass(frozen=True)
class EarlyEvidence:
    owner: Hashable
    revision: int
    text: str


def _meaning(text: str) -> str:
    # Ignore punctuation-only ASR revisions, but preserve word boundaries.
    return " ".join("".join(
        ch for ch in text.casefold() if unicodedata.category(ch)[0] not in "PS"
    ).split())


_FAST_COMMANDS = frozenset((
    "等一下", "等一等", "停一下", "请停一下", "先停一下", "暂停一下",
    "wait a second", "hold on", "please stop", "stop talking",
))


class EarlyInterruptionGate:
    """One asynchronous probe per owner, debounced and rate limited.

    The stable window is local evidence quiescence, not provider confidence.
    Two affirmative votes must concern genuinely distinct, extending text.
    A stable exact stop command still requires an affirmative model vote.
    No retry for the same semantic snapshot; final judgement stays independent.
    """

    def __init__(
        self,
        probe: Callable[[EarlyEvidence], Awaitable[EarlyVerdict]],
        decided: Callable[[EarlyEvidence], None],
        *,
        now=monotonic,
        min_interval_s=.3,
        stable_s=.15,
        timeout_s=.4,
        max_probes=4,
    ):
        self._probe = probe
        self._decided = decided
        self._now = now
        self._min_interval = min_interval_s
        self._stable = stable_s
        self._timeout = timeout_s
        self._max_probes = max_probes
        self._latest = None
        self._meaning = ""
        self._changed_at = 0.0
        self._last_started = float("-inf")
        self._last_probed = ""
        self._yes = None
        self._attempts = 0
        self._task = None
        self._confirmed = None
        self._generation = 0

    def reset(self):
        # Detach the old worker, but do not permit a second concurrent RPC
        # until it has actually acknowledged cancellation.
        self._generation += 1
        self._latest = None
        self._meaning = ""
        self._last_probed = ""
        self._last_started = float("-inf")
        self._yes = self._confirmed = None
        self._attempts = 0
        if self._task is not None:
            self._task.cancel()

    def observe(self, owner: Hashable, revision: int, text: str):
        if type(revision) is not int or revision < 0 or not isinstance(text, str):
            return
        if len(text) > 65536:
            return
        previous = self._latest
        if previous is not None and previous.owner != owner:
            self.reset()
            previous = None
        if previous is not None and revision <= previous.revision:
            return
        meaning = _meaning(text)
        self._latest = EarlyEvidence(owner, revision, text)
        if previous is not None and text != previous.text:
            self._confirmed = None
            self._changed_at = self._now()
            if meaning == self._meaning:
                # Punctuation-only changes can alter intent. They don't count
                # as a second affirmative vote or warrant another RPC.
                self._yes = None
        if meaning != self._meaning:
            self._meaning = meaning
            self._changed_at = self._now()
            self._confirmed = None
            if self._yes is not None and not meaning.startswith(self._yes):
                self._yes = None
        self._schedule()

    def is_current(self, evidence: EarlyEvidence) -> bool:
        return bool(
            self._confirmed == evidence
            and self._latest is not None
            and self._latest.owner == evidence.owner
            and self._latest.text == evidence.text
        )

    def _ready(self):
        return (
            self._latest is not None
            and self._meaning
            and self._meaning != self._last_probed
            and self._confirmed is None
            and self._attempts < self._max_probes
        )

    def _schedule(self):
        if self._task is None and self._ready():
            gen = self._generation
            task = asyncio.create_task(self._run(gen), name="early-interruption")
            self._task = task
            task.add_done_callback(self._finished)

    def _finished(self, task):
        if self._task is task:
            self._task = None
            if not task.cancelled():
                # Retrieving terminal exceptions avoids an unhandled-task log.
                task.exception()
            self._schedule()

    async def _run(self, generation):
        while generation == self._generation and self._ready():
            remain = max(self._changed_at + self._stable,
                         self._last_started + self._min_interval) - self._now()
            if remain > 0:
                await asyncio.sleep(remain)
                continue
            evidence, meaning = self._latest, self._meaning
            self._last_started = self._now()
            self._last_probed = meaning
            self._attempts += 1
            try:
                verdict = await asyncio.wait_for(self._probe(evidence), self._timeout)
            except asyncio.CancelledError:
                raise
            except Exception:
                verdict = EarlyVerdict.WAIT
            if generation != self._generation:
                return
            if self._latest.text != evidence.text or self._latest.owner != evidence.owner:
                # A vote on obsolete text is not usable, even if it was YES.
                self._yes = None
                continue
            if verdict is EarlyVerdict.INTERRUPT:
                if evidence.text.strip().casefold().rstrip("。！？!?").strip() in _FAST_COMMANDS or (
                    self._yes is not None and meaning != self._yes
                    and meaning.startswith(self._yes)
                ):
                    self._confirmed = evidence
                    self._decided(evidence)
                    return
                self._yes = meaning
            else:
                self._yes = None
