"""Server-owned per-app sampling for supported local ASR models."""
import base64
import hashlib
import hmac
import json
import re
import time

from .api_routes import DOMAIN

PROOF = "omniduplex_local_asr_proof"
ACK = "omniduplex_local_asr_options"
PARAMETERS = "_local_asr_parameters"
FINGERPRINT = "_local_asr_proof_hash"
from .asr_model_profiles import local_asr_profile, local_asr_supported, local_asr_values

MODEL = local_asr_profile()[0][0]


def validate(values):
    if not values:
        raise ValueError("Invalid local ASR options")
    return local_asr_values(values)


def verify(token, key, actual_model, *, clock=time.time):
    # Distinct local route identity: this proof can never authorize a
    # provider Worker route or be confused with the remote ASR proof.
    if not local_asr_supported(actual_model) or not key or not isinstance(token, str) or len(token) > 4096 or not token.startswith("odr1_"):
        raise ValueError("Local ASR model options unsupported or unauthorized")
    try:
        payload64, signature = token.removeprefix("odr1_").split(".")
        expected = hmac.new(key.encode(), DOMAIN + payload64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        claims = json.loads(base64.urlsafe_b64decode(payload64 + "=" * (-len(payload64) % 4)))
        if not isinstance(claims, dict) or set(claims) != {"route", "connection_ref", "model_id", "exp", "nonce", "parameters"}:
            raise ValueError
        now = int(clock())
        if (claims["route"] != "local_asr" or claims["connection_ref"] != "asr:local" or claims["model_id"] != actual_model
                or type(claims["exp"]) is not int or not now <= claims["exp"] <= now + 65
                or not isinstance(claims["nonce"], str) or not re.fullmatch("[0-9a-f]{32}", claims["nonce"])):
            raise ValueError
        return validate(claims["parameters"])
    except (ValueError, TypeError, KeyError, UnicodeError, OverflowError, RecursionError):
        raise ValueError("Invalid or expired local ASR authorization") from None


def update(token, key, actual_model, current):
    fingerprint = hashlib.sha256(token.encode()).hexdigest() if isinstance(token, str) else None
    if PARAMETERS in current and fingerprint and current.get(FINGERPRINT) == fingerprint:
        return {}
    values = verify(token, key, actual_model)
    if PARAMETERS in current and current[PARAMETERS] != values:
        raise ValueError("Local ASR options cannot change within a session")
    return {PARAMETERS: values, FINGERPRINT: fingerprint}
