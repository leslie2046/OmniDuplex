"""Per-emitter suppression of repeated passive overlap states, not decisions."""
from collections.abc import Mapping

# Only the two known unassociated passive frame decisions are coalesced.
# Unknown, semantic, positive, explicitly associated, and all media/control/
# terminal events continue to be published without changing runtime decisions.
_SILENT_FIELDS = frozenset(("type", "session_id", "epoch", "policy", "action",
                            "reason", "duration_ms", "overlap_speech_ms", "buffer_audio"))
_LISTEN_FIELDS = _SILENT_FIELDS | {"defer_runtime_append"}
_BOUNDARIES = frozenset(("session.created", "session.updated", "session.closed",
                        "session.expired", "session.resumed", "session.replaced",
                        "session.resync_required", "response.created", "response.done",
                        "response.listen", "input_audio_buffer.speech_started",
                        "input_audio_buffer.speech_stopped", "input_audio_buffer.committed",
                        "input_audio_buffer.cleared", "output_audio_buffer.cleared",
                        "conversation.item.added", "conversation.item.done",
                        "conversation.item.deleted", "conversation.item.truncated"))


def _passive_key(emitter, event):
    details = getattr(event, "details", None)
    if not isinstance(details, Mapping):
        return None
    action, reason = getattr(event, "action", None), getattr(event, "reason", None)
    if (details.get("action") != action or details.get("reason") != reason
            or details.get("type") != "overlap.decision"
            # Duration is progress, not a new state. Fail open on malformed
            # or unknown payloads so they never suppress real evidence.
            or type(details.get("overlap_speech_ms")) not in (int, float)
            or not 0 <= details["overlap_speech_ms"] < float("inf")
            or type(details.get("duration_ms")) not in (int, float)
            or not 0 < details["duration_ms"] < float("inf")):
        return None
    if (action, reason) == ("drop", "silence_or_noise"):
        if details.keys() != _SILENT_FIELDS or details.get("buffer_audio") is not False:
            return None
    elif (action, reason) == ("listen", "policy_listen_only"):
        if (details.keys() != _LISTEN_FIELDS or details.get("policy") != "listen_only"
                or details.get("buffer_audio") is not True
                or details.get("defer_runtime_append") is not True):
            return None
    else:
        return None
    try:
        session = emitter._ctx.session
        config = session.config
        if (details["session_id"] != session.session_id or details["epoch"] != session.epoch
                or details["policy"] != config.overlap_policy or event.policy != config.overlap_policy):
            return None
        context = _context_key(emitter)
        return (context, action, reason) if context is not None else None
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
    """Publish first passive notice per ownership/state; durations stay internal.

    Existing patch entry point; no filter on ACK, media or semantic decisions.
    """
    last = getattr(emitter, "_od_overlap_silence_key", None)
    # A gate/owner may change on an ACK or other output between two silent
    # notices. Observe the context even for empty/non-overlap event batches.
    if last is not None and _context_key(emitter) != last[0]:
        last = None
    result = []
    for event in events:
        kind = getattr(event, "wire_type", None)
        if kind == "overlap.decision":
            key = _passive_key(emitter, event)
            if key is not None and key == last:
                continue
            last = key
        elif kind in _BOUNDARIES:
            last = None
        result.append(event)
    emitter._od_overlap_silence_key = last
    return result
