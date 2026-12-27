"""Bounded private Stage5 performance fields: no secret, IDs or body."""
import math

CACHE_HIT = "omni_api_tts_config_cache_hit"
WS_REUSED = "omni_api_tts_ws_reused"
WS_PRECONNECTED = "omni_api_tts_ws_preconnected"
TEXT = "omni_api_tts_provider_first_text_ms"
AUDIO = "omni_api_tts_provider_first_audio_ms"
DELAY = "omni_api_tts_provider_text_to_audio_ms"
DURATION_FIELDS = (TEXT, AUDIO, DELAY)
STATE_FIELDS = (CACHE_HIT, WS_REUSED, WS_PRECONNECTED)


def sanitize(value):
    if not isinstance(value, dict):
        return {}
    result = {name: value[name] for name in STATE_FIELDS if type(value.get(name)) is bool}
    if result.get(WS_PRECONNECTED) is True and result.get(WS_REUSED) is not True:
        result.pop(WS_PRECONNECTED, None)
    # All three values refer to one Worker monotonic baseline. Reject inconsistent
    # or incomplete triplets; no wall clock or inferred zero.
    first, audio, delay = (value.get(name) for name in DURATION_FIELDS)
    if (all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 86400000
            for v in (first, audio, delay)) and audio >= first and abs(audio-first-delay) < 1e-6):
        result.update(zip(DURATION_FIELDS, (first, audio, delay)))
    return result


def from_worker(diagnostic):
    text, audio = diagnostic.points.get("wire_text_sent_ms"), diagnostic.points.get("first_pcm_ms")
    return sanitize({CACHE_HIT: diagnostic.cache_hit, WS_REUSED: diagnostic.reused, WS_PRECONNECTED: getattr(diagnostic, "preconnected", None),
                     TEXT: text, AUDIO: audio,
                     DELAY: audio-text if text is not None and audio is not None else None})
