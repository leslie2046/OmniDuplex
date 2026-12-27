"""Shared wire contract for signed Gateway → Head TTS parameters."""
import base64
import hashlib
import json

# Do not reuse the private runtime key or the public Console client field.
TTS_WIRE_PARAMETERS = "omniduplex_tts_options"
TTS_PARAMETER_DIGEST = "tts_options_sha256"


def parameter_digest(parameters):
    if (not isinstance(parameters, dict) or len(parameters) > 20
            or any(not isinstance(k, str) or len(k) > 32
                   or type(v) not in (str, bool, int, float)
                   or isinstance(v, str) and len(v) > 1000 for k, v in parameters.items())):
        raise ValueError("Invalid TTS parameters")
    return hashlib.sha256(json.dumps(parameters, sort_keys=True, ensure_ascii=True,
                                     allow_nan=False, separators=(",", ":")).encode()).hexdigest()


# Private Console/Worker HTTP negotiation only; not part of signed Realtime
# route descriptors. Old Console versions ignore this header and return the
# original directory. The HTTP resolver token remains mandatory.
TTS_COMPACT_HEADER = "X-OD-TTS-Resolve-Voice"


def compact_voice_header(voice):
    if voice is not None and (not isinstance(voice, str) or not 1 <= len(voice) <= 1000):
        raise ValueError("Invalid TTS voice selection")
    return base64.urlsafe_b64encode(json.dumps(voice, ensure_ascii=False).encode()).decode()


def compact_voice_selection(value):
    if not isinstance(value, str) or not 1 <= len(value) <= 8192:
        raise ValueError("Invalid TTS voice selection")
    voice = json.loads(base64.b64decode(value, altchars=b"-_", validate=True))
    if compact_voice_header(voice) != value:
        raise ValueError("Invalid TTS voice selection")
    return voice
