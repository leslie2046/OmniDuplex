"""Head-side ownership and verdict rules for a private semantic interrupt probe.

The coordinator must run this on the session owner mailbox. These objects do
not dispatch a model request, change a session's policy, or accept a browser
verdict. An isolated ASR/Judge probe and the runner's targeted cancel/forward
operations must bind to this contract before it can be advertised.
"""
from dataclasses import dataclass
from enum import Enum
from math import isfinite


class Verdict(str, Enum):
    YES = "yes"
    NO = "no"
    UNKNOWN = "unknown"


class Effect(str, Enum):
    IGNORE = "ignore"
    RESTORE = "restore"
    DISCARD = "discard"
    REPLACE = "replace"
    NEW_REPLY = "new_reply"


def judge_verdict(text: object, *, yes_label: str, no_label: str) -> Verdict:
    """Only an explicit configured YES permits a destructive action.

    The normal pipeline's judge_rejects-only interface is intentionally not
    used: its fail-open false also represents missing or malformed output.
    """
    if not isinstance(text, str) or len(text) > 128:
        return Verdict.UNKNOWN
    yes, no = yes_label.strip().casefold(), no_label.strip().casefold()
    if not yes or not no or yes == no:
        return Verdict.UNKNOWN
    value = text.strip().casefold()
    if value == yes:
        return Verdict.YES
    if value == no:
        return Verdict.NO
    return Verdict.UNKNOWN


@dataclass(frozen=True, slots=True)
class Owner:
    """Immutable lineage; keys come from the runner, never client JSON."""

    epoch: int
    config_revision: int


@dataclass(frozen=True, slots=True)
class Probe:
    owner: Owner
    request_id: str
    input_id: str
    old_response_id: str
    deadline: float


@dataclass(frozen=True, slots=True)
class Conclusion:
    effect: Effect
    old_response_id: str | None = None
    input_id: str | None = None


def _identifier(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 256


class SemanticInterruptGate:
    """One overlap probe per session. Call only from its serialized mailbox.

    The caller owns the audio reservation and cleanup. IGNORE never changes it;
    other outcomes consume exactly the matched reservation. REPLACE explicitly
    authorizes stopping the matched old response, not a session-wide cancel.
    NEW_REPLY means the captured old response already finished, so the caller
    must not clear playback or issue a cancel.
    """

    def __init__(self) -> None:
        self.pending: Probe | None = None

    def begin(self, owner: Owner, *, request_id: str, input_id: str,
              old_response_id: str, now: float, timeout_s: float) -> Probe | None:
        if (
            self.pending is not None
            or not all(_identifier(v) for v in (request_id, input_id, old_response_id))
            or not isfinite(now)
            or not isfinite(timeout_s)
            or not 0 < timeout_s <= 30
            or not isfinite(now + timeout_s)
        ):
            return None
        self.pending = Probe(owner, request_id, input_id, old_response_id, now + timeout_s)
        return self.pending

    def invalidate(self) -> Probe | None:
        """Invalidate on hangup, policy/epoch change, or an explicit clear."""
        old = self.pending
        self.pending = None
        return old

    def complete(self, probe: Probe, verdict: Verdict, *, owner: Owner,
                 playing_response_id: str | None, now: float) -> Conclusion:
        # Identity check protects against retries carrying equal fields and new
        # input reusing an ID. Do not clear a newer probe on stale completion.
        if probe is not self.pending:
            return Conclusion(Effect.IGNORE)
        if owner != probe.owner:
            self.pending = None
            return Conclusion(Effect.DISCARD, input_id=probe.input_id)
        self.pending = None
        if playing_response_id is not None and playing_response_id != probe.old_response_id:
            return Conclusion(Effect.DISCARD, input_id=probe.input_id)
        if not isfinite(now) or now >= probe.deadline:
            verdict = Verdict.UNKNOWN
        if verdict is Verdict.YES:
            if playing_response_id == probe.old_response_id:
                return Conclusion(Effect.REPLACE, probe.old_response_id, probe.input_id)
            return Conclusion(Effect.NEW_REPLY, input_id=probe.input_id)
        if playing_response_id == probe.old_response_id:
            return Conclusion(Effect.RESTORE, probe.old_response_id, probe.input_id)
        return Conclusion(Effect.DISCARD, input_id=probe.input_id)

    def expire(self, probe: Probe, *, owner: Owner,
               playing_response_id: str | None, now: float) -> Conclusion:
        if isfinite(now) and now < probe.deadline:
            return Conclusion(Effect.IGNORE)
        return self.complete(
            probe, Verdict.UNKNOWN, owner=owner,
            playing_response_id=playing_response_id, now=now,
        )
