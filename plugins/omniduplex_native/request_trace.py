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
        if key == "0" and values.get("omni_api_asr_completed") is True:
            elapsed = values.get("omni_api_asr_total_ms")
            if type(elapsed) in (int, float) and 0 <= elapsed <= 60000 and math.isfinite(elapsed):
                row["omni_api_asr_completed"] = True
                row["omni_api_asr_total_ms"] = elapsed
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
