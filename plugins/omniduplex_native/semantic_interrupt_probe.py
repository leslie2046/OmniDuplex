"""Boundaries of a private ASR-then-Judge admission probe.

No main LLM, TTS, app-supplied endpoint, or browser vote is accepted here. The
Native runner must supply a bounded, session-owned isolated Stage port and feed
its result back to the session mailbox. Do not use the public generation path
to implement the two methods: it releases model and playback lifecycle events.
"""
import asyncio
from collections.abc import Callable
from math import isfinite
from time import monotonic
from typing import Protocol

from .semantic_interrupt import Probe, Verdict, judge_verdict


class InterruptProbeStages(Protocol):
    async def transcribe_only(self, probe: Probe) -> str | None:
        """Run stage 0 only on this retained speech and release its resources."""

    async def judge_only(self, probe: Probe, transcript: str) -> str | None:
        """Run the configured Judge stage only; never forward to LLM/TTS."""


async def run_judge_preflight(
    probe: Probe,
    stages: InterruptProbeStages,
    *,
    yes_label: str,
    no_label: str,
    now: Callable[[], float] = monotonic,
) -> Verdict:
    """Return no authority to cancel on timeout, missing output or failure.

    The deadline is shared across both stages. The isolated port owns abort and
    cleanup; the caller must still check Probe identity and wall-clock deadline
    in its mailbox before applying the result. Task cancellation is allowed to
    propagate so session teardown can join port cleanup.
    """
    remaining = probe.deadline - now()
    if not isfinite(remaining) or not 0 < remaining <= 30:
        return Verdict.UNKNOWN
    try:
        async with asyncio.timeout(remaining):
            transcript = await stages.transcribe_only(probe)
            if not isinstance(transcript, str) or not 0 < len(transcript) <= 8000:
                return Verdict.UNKNOWN
            transcript = transcript.strip()
            if not transcript or now() >= probe.deadline:
                return Verdict.UNKNOWN
            answer = await stages.judge_only(probe, transcript)
    except Exception:
        return Verdict.UNKNOWN
    if now() >= probe.deadline:
        return Verdict.UNKNOWN
    return judge_verdict(answer, yes_label=yes_label, no_label=no_label)
