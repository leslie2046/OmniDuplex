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
TTS_ROUTE_FIELD = "omniduplex_tts_route_proof"
TTS_ACK_FIELD = "omniduplex_tts_bound_route"
PROOF_PREFIX = 'odr1_'
PROOF_PATTERN = re.compile(r'odr1_[A-Za-z0-9_-]{1,4096}\.[0-9a-f]{64}')
DOMAIN = b"omniduplex-api-route-v1\0"


def proof(binding, key, *, clock=time.time):
    payload = json.dumps({"route": binding.worker_route, "connection_ref": binding.connection_ref,
                          "model_id": binding.model_id, "exp": int(clock()) + 60,
                          "nonce": secrets.token_hex(16)}, separators=(",", ":"), ensure_ascii=True).encode()
    encoded = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    signature = hmac.new(key.encode(), DOMAIN + encoded.encode(), hashlib.sha256).hexdigest()
    return PROOF_PREFIX + encoded + "." + signature


def attach(event, binding, key, *, field=ROUTE_FIELD):
    event["session"].setdefault("extra_body", {})[field] = proof(binding, key)


def redact(raw):
    return PROOF_PATTERN.sub('[internal route proof removed]', raw)
