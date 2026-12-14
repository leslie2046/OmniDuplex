"""Private route authorization and worker-side allowlist.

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
from dataclasses import dataclass, field

from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMError

ROUTE_FIELD = "omniduplex_route_proof"
ROUTE_INFO = "omniduplex_api_route"
SECRET_ENV = "OMNI_LLM_API_ROUTE_SECRET"
CATALOG_ENV = "OMNI_LLM_API_ROUTES"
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


def verify(token, key, *, clock=time.time):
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
    route = verify(token, key)
    if existing is not None and route != json.loads(existing):
        raise ValueError("API route cannot change within a session")
    return {ROUTE_INFO: json.dumps(route, separators=(",", ":")), "_api_route_proof_hash": fingerprint}


@dataclass(frozen=True)
class Route:
    connection_ref: str
    config: ApiLLMConfig = field(repr=False)


@dataclass(frozen=True)
class RouteCatalog:
    entries: dict[str, Route] = field(repr=False)

    def select(self, descriptor):
        try:
            route = route_descriptor(descriptor)
            entry = self.entries[route["route"]]
            if entry.connection_ref != route["connection_ref"] or entry.config.model != route["model_id"]:
                raise ValueError
            return entry.config
        except (ValueError, KeyError, TypeError):
            raise ApiLLMError("API route unavailable or mismatched") from None


def catalog_from_env(spec):
    raw = os.environ.get(CATALOG_ENV, "")
    if not raw:
        return None
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not 1 <= len(data) <= 16:
            raise ValueError
        entries = {}
        for alias, value in data.items():
            if (not ALIAS.fullmatch(alias) or not isinstance(value, dict)
                    or set(value) - {"connection_ref", "base_url", "model", "api_key", "provider", "enable_thinking"}
                    or not all(isinstance(v, str) for k, v in value.items() if k != "enable_thinking")
                    or ("enable_thinking" in value and type(value["enable_thinking"]) is not bool)):
                raise ValueError
            ref, model = value["connection_ref"], value["model"]
            route_descriptor({"route": alias, "connection_ref": ref, "model_id": model})
            entries[alias] = Route(ref, ApiLLMConfig(value.get("base_url", ""), model, value.get("api_key", ""),
                                    timeout=float(spec.get("timeout", 60)), include_usage=bool(spec.get("include_usage", True)),
                                    provider=value.get("provider", "openai"),
                                    enable_thinking=value.get("enable_thinking")))
        return RouteCatalog(entries)
    except (ValueError, KeyError, TypeError):
        raise ValueError("Invalid API worker route catalog") from None
