"""Private route authorization.

Console and Head share a signing key, but only the API worker owns provider
credentials. Route selection is immutable inside a native realtime session.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import time

from omniduplex_native.tts_route_parameters import TTS_PARAMETER_DIGEST

ROUTE_FIELD = "omniduplex_route_proof"
ROUTE_INFO = "omniduplex_api_route"
LLM_THINKING_INFO = "omniduplex_llm_thinking_parameters"
LLM_THINKING_CLAIM = "llm_thinking_parameters"
SECRET_ENV = "OMNI_LLM_API_ROUTE_SECRET"
DOMAIN = b"omniduplex-api-route-v1\0"
ALIAS = re.compile(r"[A-Za-z0-9_-]{1,64}")


def signing_key():
    value = os.environ.get(SECRET_ENV, "")
    if value and len(value.encode()) < 32:
        raise ValueError("API route signing key is too short")
    return value


def route_descriptor(value):
    if (not isinstance(value, dict) or set(value) != {"route", "connection_ref", "model_id"}
            or not isinstance(value["route"], str) or not ALIAS.fullmatch(value["route"])
            or not isinstance(value["connection_ref"], str) or not 1 <= len(value["connection_ref"]) <= 64
            or not isinstance(value["model_id"], str) or not 1 <= len(value["model_id"]) <= 120):
        raise ValueError("Invalid API route descriptor")
    return {k: value[k] for k in ("route", "connection_ref", "model_id")}


def verify(token, key, *, clock=time.time, tts_parameter_digest=None, allow_asr_parameters=False, allow_llm_thinking=False):
    if not key or not isinstance(token, str) or len(token) > 4096 or not token.startswith("odr1_"):
        raise ValueError("API route authorization required")
    try:
        encoded, signature = token.removeprefix("odr1_").split(".")
        expected = hmac.new(key.encode(), DOMAIN + encoded.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        payload = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        exp, nonce = payload.pop("exp"), payload.pop("nonce")
        now = int(clock())
        if (type(exp) is not int or not now <= exp <= now + 65
                or not isinstance(nonce, str) or not re.fullmatch(r"[0-9a-f]{32}", nonce)):
            raise ValueError
        if tts_parameter_digest is not None:
            if payload.pop(TTS_PARAMETER_DIGEST) != tts_parameter_digest:
                raise ValueError
        if allow_asr_parameters and "parameters" in payload:
            from omniduplex_native.asr_model_profiles import streaming_model
            from omniduplex_native.api_asr_protocol import validate_parameters
            params = payload.pop("parameters")
            route = route_descriptor(payload)
            if not streaming_model(route["model_id"]):
                raise ValueError
            validate_parameters(params, route["model_id"])
            return {**route, "parameters": params}
        if allow_llm_thinking and LLM_THINKING_CLAIM in payload:
            from omniduplex_native.llm_thinking_profiles import validate_claim
            parameters = validate_claim(payload.pop(LLM_THINKING_CLAIM))
            return {**route_descriptor(payload), LLM_THINKING_CLAIM: parameters}
        return route_descriptor(payload)
    except (ValueError, TypeError, KeyError, AttributeError, UnicodeError, RecursionError):
        raise ValueError("Invalid or expired API route authorization") from None


def route_for_update(extra, current, key):
    token = extra.get(ROUTE_FIELD)
    existing = current.get(ROUTE_INFO)
    if ROUTE_FIELD not in extra:
        return {}
    # Native configuration can retain the original extra_body on later updates.
    # Only accept that exact already verified proof within its existing session.
    fingerprint = hashlib.sha256(token.encode()).hexdigest() if isinstance(token, str) else None
    if existing is not None and fingerprint and fingerprint == current.get("_api_route_proof_hash"):
        return {}
    route = verify(token, key, allow_llm_thinking=True)
    thinking = route.pop(LLM_THINKING_CLAIM, {})
    if existing is not None and (route != json.loads(existing) or
                                 thinking != json.loads(current.get(LLM_THINKING_INFO, "{}"))):
        raise ValueError("API route cannot change within a session")
    result = {ROUTE_INFO: json.dumps(route, separators=(",", ":")), "_api_route_proof_hash": fingerprint}
    if thinking:
        result[LLM_THINKING_INFO] = json.dumps(thinking, separators=(",", ":"))
    return result
