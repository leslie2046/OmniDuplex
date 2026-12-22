"""Shared wire contract for signed Gateway → Head TTS parameters."""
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
