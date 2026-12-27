"""Private correlation metadata, independent of OpenTelemetry configuration."""
import hashlib
import math
import re
from collections.abc import Mapping

FIELDS = frozenset({
    "omni_observed_submit_ms", "omni_observed_first_ms", "omni_observed_last_ms",
    "omni_observed_finish_ms", "omni_codec_first_ms", "omni_codec_last_ms",
    "omni_codec_recv_ms", "serving_time_to_first_output_ms", "stage_gen_time_ms",
    "omni_llm_decode_ms", "omni_llm_tps", "omni_llm_tpot_ms",
    "omni_llm_input_tokens", "omni_llm_output_tokens",
})


def request_trace_snapshot(result):
    """Use the model result's OWN stage snapshot, not response aggregate metrics."""
    rid = result.get("data_plane_request_id")
    stages = result.get("stage_metrics")
    if not isinstance(rid, str) or not 1 <= len(rid) <= 256 or not isinstance(stages, Mapping):
        return None
    try:
        ref = hashlib.sha256(("omniduplex-native-request-v1\0" + rid).encode()).hexdigest()
    except UnicodeError:
        return None
    rows = {}
    for key, values in stages.items():
        key = str(key)
        if not re.fullmatch(r"(?:[0-9]|[12][0-9]|3[01])", key) or not isinstance(values, Mapping):
            continue
        row = {}
        for field in FIELDS:
            value = values.get(field)
            if type(value) in (int, float) and 0 <= value <= 86400000 and math.isfinite(value):
                row[field] = value
        if key == "5":
            from omniduplex_native.tts_performance import sanitize
            row.update(sanitize(dict(values)))
        if key == "0" and values.get("omni_api_asr_completed") is True:
            elapsed = values.get("omni_api_asr_total_ms")
            if type(elapsed) in (int, float) and 0 <= elapsed <= 60000 and math.isfinite(elapsed):
                row["omni_api_asr_completed"] = True
                row["omni_api_asr_total_ms"] = elapsed
                if type(values.get("omni_asr_streaming")) is bool:
                    row["omni_asr_streaming"] = values["omni_asr_streaming"]
        if values.get("omni_api_request_completed") is True:
            row["omni_api_request_completed"] = True
            pair = (values.get("omni_api_input_tokens"), values.get("omni_api_output_tokens"))
            if all(type(v) is int and 0 <= v <= 10_000_000 for v in pair):
                row["omni_api_input_tokens"], row["omni_api_output_tokens"] = pair
        if type(values.get("omni_api_reasoning_observed")) is bool:
            row["omni_api_reasoning_observed"] = values["omni_api_reasoning_observed"]
        if values.get("omni_llm_token_count_invalid") is True:
            row["omni_llm_token_count_invalid"] = True
        if row:
            rows[key] = row
    return {"request_ref": ref, "stages": rows} if rows else None



def request_input_item_id(payload):
    """Only report the unique input item explicitly owned by this voice append.

    Multiple distinct committed audio segments deliberately have no single
    alias. Never consult chronological history or a different request.
    """
    if not isinstance(payload, Mapping):
        return None
    values = set()
    direct = payload.get("realtime_item_id")
    if direct is not None:
        if not isinstance(direct, str) or not 1 <= len(direct) <= 256:
            return None
        values.add(direct)
    segments = payload.get("committed_audio_segments")
    if isinstance(segments, list):
        for segment in segments:
            key = segment.get("item_id") if isinstance(segment, Mapping) else None
            if not isinstance(key, str) or not 1 <= len(key) <= 256:
                return None
            values.add(key)
    return next(iter(values)) if len(values) == 1 else None


def cascade_input(payload, session_config, runtime_config, *, following):
    """Resolve only the current append's source, before the send to workers."""
    if "_cascade_typed_sources" in payload:
        sources = payload["_cascade_typed_sources"]
        if not isinstance(sources, tuple) or len(sources) != 1:
            return None
        owners = session_config.get("conversation_user_source_ids", {})
        keys = [key for key, source in owners.items() if source == sources[0]]
        return request_input_item_id({"realtime_item_id": keys[0]}) if len(keys) == 1 else None
    if following:
        return runtime_config.get("cascade_input_item_id")
    return request_input_item_id(payload)


def tool_metadata(result):
    """Tool-only replies may have no text/audio event to carry the input ID."""
    metadata = {}
    snapshot = request_trace_snapshot(result)
    if snapshot:
        metadata["omniduplex_request_trace"] = snapshot
    from .stage_io import WIRE
    private = result.get(WIRE)
    if isinstance(private, list) and private:
        metadata[WIRE] = private[:5]
    item = result.get("omniduplex_input_item_id")
    if isinstance(item, str) and 1 <= len(item) <= 256:
        metadata["omniduplex_input_item_id"] = item
    return metadata
