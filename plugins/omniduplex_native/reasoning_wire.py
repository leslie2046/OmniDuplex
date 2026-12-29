"""Dedicated response-scoped Native events; no text accessor or body repr."""
from dataclasses import dataclass, field
from vllm_omni.protocol.realtime.events import RealtimeEvent
from omniduplex_native.reasoning_display import DELTA, DONE, private_event


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class ReasoningDelta(RealtimeEvent):
    wire_type = DELTA
    response_id: str
    segment_id: str
    delta: str = field(repr=False)


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class ReasoningDone(RealtimeEvent):
    wire_type = DONE
    response_id: str
    segment_id: str
    status: str
    duration_ms: int


def typed_event(value, response_id):
    normalized = private_event(value)
    if normalized is None or not isinstance(response_id, str) or not response_id:
        raise ValueError("Invalid reasoning display event")
    kind = normalized.pop("type")
    return (ReasoningDelta if kind == DELTA else ReasoningDone)(response_id=response_id, **normalized)
