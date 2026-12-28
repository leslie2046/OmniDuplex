"""Short-lived internal route authorization. Never accepted from public frames."""
import base64
import hashlib
import hmac
import json
import secrets
import re
import time

ROUTE_FIELD = "omniduplex_route_proof"
ASR_ROUTE_FIELD = "omniduplex_asr_route_proof"
ASR_ACK_FIELD = "omniduplex_asr_bound_route"
LOCAL_ASR_PROOF = "omniduplex_local_asr_proof"
LOCAL_ASR_ACK = "omniduplex_local_asr_options"
TTS_ROUTE_FIELD = "omniduplex_tts_route_proof"
# Console must be able to import and redact the wire protocol without loading
# Native modules. The cross-package test checks the Head sees the same field.
TTS_WIRE_PARAMETERS = "omniduplex_tts_options"
TTS_ACK_FIELD = "omniduplex_tts_bound_route"
PROOF_PREFIX = 'odr1_'
PROOF_PATTERN = re.compile(r'odr1_[A-Za-z0-9_-]{1,4096}\.[0-9a-f]{64}')
DOMAIN = b"omniduplex-api-route-v1\0"


def proof(binding, key, *, clock=time.time, tts_parameters=None, asr_parameters=None, llm_thinking_parameters=None):
    claims = {"route": binding.worker_route, "connection_ref": binding.connection_ref,
              "model_id": binding.model_id, "exp": int(clock()) + 60, "nonce": secrets.token_hex(16)}
    if llm_thinking_parameters:
        claims["llm_thinking_parameters"] = llm_thinking_parameters
    if asr_parameters is not None:
        claims["parameters"] = asr_parameters
    if tts_parameters is not None:
        # Only the managed TTS runtime needs the shared codec. Settings and the
        # offline OpenAPI exporter import this module before the TTS catalog.
        from omniduplex_native.tts_route_parameters import TTS_PARAMETER_DIGEST, parameter_digest
        claims[TTS_PARAMETER_DIGEST] = parameter_digest(tts_parameters)
    payload = json.dumps(claims, separators=(",", ":"), ensure_ascii=True).encode()
    encoded = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    signature = hmac.new(key.encode(), DOMAIN + encoded.encode(), hashlib.sha256).hexdigest()
    return PROOF_PREFIX + encoded + "." + signature


def attach(event, binding, key, *, field=ROUTE_FIELD, asr_parameters=None, llm_thinking_parameters=None):
    event["session"].setdefault("extra_body", {})[field] = proof(binding, key, asr_parameters=asr_parameters, llm_thinking_parameters=llm_thinking_parameters)


def attach_tts(event, binding, key, parameters):
    token = proof(binding, key, tts_parameters=parameters)
    extra = event["session"].setdefault("extra_body", {})
    extra[TTS_ROUTE_FIELD] = token
    extra[TTS_WIRE_PARAMETERS] = parameters


def redact(raw):
    return PROOF_PATTERN.sub('[internal route proof removed]', raw)
