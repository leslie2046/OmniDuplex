"""Select the new ASR transport only from the verified server-owned route."""
import json

from .asr_model_profiles import reserved_streaming_id, streaming_model


def streaming_route(route_json):
    if not isinstance(route_json, str):
        return None
    try:
        route = json.loads(route_json)
        if isinstance(route, dict) and streaming_model(route.get("model_id")):
            from .api_asr_routes import asr_descriptor
            return asr_descriptor(route)
    except (ValueError, TypeError, RecursionError):
        pass
    return None


async def committed_recognition(buffer, route_json, payload):
    """Never fall back to a second upload for an admitted streaming route."""
    from .api_asr_worker import committed_transcript, ManagedASRRequestFailure
    try:
        declared = isinstance(route_json, str) and isinstance(route := json.loads(route_json), dict) and reserved_streaming_id(route.get("model_id"))
    except (ValueError, TypeError, RecursionError):
        declared = False
    if not declared:
        return await committed_transcript(route_json, payload)
    if streaming_route(route_json) is None:
        raise ManagedASRRequestFailure("Streaming ASR route unavailable")
    resolve = getattr(buffer, "resolve_managed", None)
    if resolve is None:
        raise ManagedASRRequestFailure("Streaming ASR not available for this turn")
    return await resolve(route_json, payload)


def forget_item(buffer, item, *, discarded=False):
    forget = getattr(buffer, "forget_managed_item", None)
    if forget is not None and isinstance(item, str):
        forget(item, discarded=discarded)


def payload_items(payload):
    """Extract only the explicit input IDs a retained payload owns."""
    if not isinstance(payload, dict):
        return set()
    direct = payload.get("realtime_item_id")
    result = {direct} if isinstance(direct, str) else set()
    segments = payload.get("committed_audio_segments")
    if isinstance(segments, list):
        result.update(seg["item_id"] for seg in segments if isinstance(seg, dict) and isinstance(seg.get("item_id"), str))
    return result


def retire_payload(buffer, payload, *, keep=()):
    for item in payload_items(payload) - set(keep):
        forget_item(buffer, item, discarded=True)


def stream_identity(runner):
    """Input-side configuration only: output or response policy updates do
    not invalidate captured audio. Route and provider parameters are signed
    into the opaque ASR runtime snapshot.
    """
    from .api_asr_routes import ASR_INFO
    return (runner.session.runtime_config.get(ASR_INFO),
            getattr(runner.control, "_config", None))
