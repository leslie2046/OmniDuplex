"""Per-emitter suppression of identical passive silence notices, not decisions."""
from collections.abc import Mapping

# No broad event coalescing: unknown reasons, semantic/positive/associated
# decisions and all media/control/terminal events continue to be published.
_SILENT_FIELDS = frozenset(("type", "session_id", "epoch", "policy", "action",
                            "reason", "duration_ms", "overlap_speech_ms", "buffer_audio"))
_BOUNDARIES = frozenset(("session.created", "session.updated", "session.closed",
                        "session.expired", "session.resumed", "session.replaced",
                        "session.resync_required", "response.created", "response.done",
                        "response.listen", "input_audio_buffer.speech_started",
                        "input_audio_buffer.speech_stopped", "input_audio_buffer.committed",
                        "input_audio_buffer.cleared", "output_audio_buffer.cleared",
                        "conversation.item.added", "conversation.item.done"))


def _silence_key(emitter, event):
    details = getattr(event, "details", None)
    if not isinstance(details, Mapping) or details.keys() != _SILENT_FIELDS:
        return None
    if (getattr(event, "action", None) != "drop"
            or getattr(event, "reason", None) != "silence_or_noise"
            or details.get("action") != "drop" or details.get("reason") != "silence_or_noise"
            or details.get("type") != "overlap.decision"
            or details.get("buffer_audio") is not False
            # Native retains cumulative overlap speech duration after an
            # utterance; identical post-speech silence is also a passive drop.
            or type(details.get("overlap_speech_ms")) not in (int, float)
            or not 0 <= details["overlap_speech_ms"] < float("inf")
            or type(details.get("duration_ms")) not in (int, float)
            or not 0 < details["duration_ms"] < float("inf")):
        return None
    try:
        session = emitter._ctx.session
        config = session.config
        if (details["session_id"] != session.session_id or details["epoch"] != session.epoch
                or details["policy"] != config.overlap_policy or event.policy != config.overlap_policy):
            return None
        context = _context_key(emitter)
        return (context, details["duration_ms"], details["overlap_speech_ms"]) if context is not None else None
    except (AttributeError, TypeError, KeyError):
        return None


def _context_key(emitter):
    try:
        session = emitter._ctx.session
        projector = emitter.projector
        config = session.config
        # Use ownership and gate state, not changing per-frame PCM counters.
        # Missing/unknown context deliberately does not suppress any notice.
        return (session.session_id, session.epoch, session.config_generation,
                session.turn_id, session.active_request_id, session.active_response_id,
                session.last_response_id, config.overlap_policy, config.playback_commit_policy,
                session.playback.sent_ms > session.playback.committed_ms,
                id(projector), projector.active_input_item_id, projector.input_speech_started)
    except (AttributeError, TypeError):
        return None


def filter_overlap_silence(emitter, events):
    """Keep the first silent notice per identical context; state lives on emitter."""
    last = getattr(emitter, "_od_overlap_silence_key", None)
    # A gate/owner may change on an ACK or other output between two silent
    # notices. Observe the context even for empty/non-overlap event batches.
    if last is not None and _context_key(emitter) != last[0]:
        last = None
    result = []
    for event in events:
        kind = getattr(event, "wire_type", None)
        if kind == "overlap.decision":
            key = _silence_key(emitter, event)
            if key is not None and key == last:
                continue
            last = key
        elif kind in _BOUNDARIES:
            last = None
        result.append(event)
    emitter._od_overlap_silence_key = last
    return result
