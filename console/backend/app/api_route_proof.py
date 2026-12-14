"""Short-lived internal route authorization. Never accepted from public frames."""
import base64
import hashlib
import hmac
import json
import secrets
import time

ROUTE_FIELD = "omniduplex_route_proof"
DOMAIN = b"omniduplex-api-route-v1\0"


def proof(binding, key, *, clock=time.time):
    payload = json.dumps({"route": binding.worker_route, "connection_ref": binding.connection_ref,
                          "model_id": binding.model_id, "exp": int(clock()) + 60,
                          "nonce": secrets.token_hex(16)}, separators=(",", ":"), ensure_ascii=True).encode()
    encoded = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    signature = hmac.new(key.encode(), DOMAIN + encoded.encode(), hashlib.sha256).hexdigest()
    return encoded + "." + signature


def attach(raw, binding, key):
    event = json.loads(raw)
    if event["type"] == "session.update":
        event["session"].setdefault("extra_body", {})[ROUTE_FIELD] = proof(binding, key)
        return json.dumps(event, allow_nan=False, separators=(",", ":"))
    return raw
