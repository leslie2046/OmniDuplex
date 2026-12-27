"""ASR authorization uses an ASR-only descriptor and private resolver token."""
import asyncio
from dataclasses import dataclass, field, replace
from contextlib import asynccontextmanager
import hashlib
import json
import os
import re
from urllib.parse import urlsplit

import httpx

from omniduplex_native.api_resolver_http import request_client, ResolverTiming
from omniduplex_native.api_resolver_cache import ResolverCache, cache_lifespan, cache_event, PROOF_HEADER
from omniduplex_native.api_resolver_cache_policy import TTL_HEADER
from omniduplex_native.api_asr import ASRConfig, ApiASRError, ApiASRTimeout
from omniduplex_native.api_routes import verify, route_descriptor

ASR_FIELD = "omniduplex_asr_route_proof"
ASR_INFO = "omniduplex_api_asr_route"
ASR_HASH = "_api_asr_route_proof_hash"
ASR_ACK_FIELD = "omniduplex_asr_bound_route"
PATH = "/internal/omniduplex/api-asr/resolve"
MAX_RESPONSE = 16384


def enabled():
    value = os.environ.get("OMNI_ASR_API_ENABLED", "0")
    if value not in ("0", "1"):
        raise ValueError("Invalid API ASR enablement")
    return value == "1"


def asr_descriptor(value):
    params = None
    if isinstance(value, dict) and "parameters" in value:
        from omniduplex_native.volcengine_asr import streaming_model, validate_parameters
        value = dict(value)
        params = value.pop("parameters")
        if not streaming_model(value.get("model_id")):
            raise ValueError("Invalid streaming ASR model")
        validate_parameters(params, value["model_id"])
    route = route_descriptor(value)
    from omniduplex_native.asr_model_profiles import reserved_streaming_id
    from omniduplex_native.volcengine_asr import streaming_model
    if reserved_streaming_id(route["model_id"]) and not streaming_model(route["model_id"]):
        raise ValueError("Invalid streaming ASR model identity")
    if streaming_model(route["model_id"]):
        if params is None:
            raise ValueError("Streaming ASR parameters missing")
        route["parameters"] = params
    if not re.fullmatch(r"oda_[0-9a-f]{60}", route["route"]) or not route["connection_ref"].startswith("asr:"):
        raise ValueError("Invalid API ASR route")
    return route


def bound_route(runtime):
    raw = runtime.get(ASR_INFO)
    return asr_descriptor(json.loads(raw))["route"] if raw is not None else None


def asr_route_for_update(extra, current, key):
    if ASR_FIELD not in extra:
        return {}
    token = extra[ASR_FIELD]
    fingerprint = hashlib.sha256(token.encode()).hexdigest() if isinstance(token, str) else None
    existing = current.get(ASR_INFO)
    if existing is not None and fingerprint and fingerprint == current.get(ASR_HASH):
        return {}
    route = asr_descriptor(verify(token, key, allow_asr_parameters=True))
    if existing is not None and route != json.loads(existing):
        raise ValueError("API ASR route cannot change within a session")
    return {ASR_INFO: json.dumps(route, separators=(",", ":")), ASR_HASH: fingerprint}


@dataclass(frozen=True)
class ASRResolver:
    endpoint: str = field(repr=False)
    token: str = field(repr=False)
    transport: object = field(default=None, repr=False, compare=False)
    http_client: httpx.AsyncClient | None = field(default=None, repr=False, compare=False)
    cache: ResolverCache | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        u = urlsplit(self.endpoint)
        if (not u.hostname or u.username is not None or u.query or u.fragment or u.path != PATH
                or u.port == 0 or not (u.scheme == "https" or
                (u.scheme == "http" and u.hostname in ("127.0.0.1", "::1", "localhost")))
                or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", self.token)):
            raise ValueError("Invalid ASR resolver configuration")

    @asynccontextmanager
    async def lifespan(self):
        async with request_client(transport=self.transport) as client, cache_lifespan() as cache:
            yield replace(self, http_client=client, cache=cache)

    async def select(self, descriptor):
        timing = ResolverTiming("asr")
        ticket = None
        try:
            descriptor = asr_descriptor(descriptor)
            deadline = asyncio.get_running_loop().time() + 3
            if self.cache is not None:
                timing.mark("cache_wait_start_ms")
                async with asyncio.timeout_at(deadline):
                    ticket = await self.cache.acquire(descriptor)
                timing.mark("cache_wait_end_ms")
            headers = {"Authorization": "Bearer " + self.token, "Accept": "application/json"}
            if ticket is not None:
                headers.update(ticket.headers())
            hit = False
            proof = None
            ttl_headers = ()
            timing.mark("http_dispatch_ms")
            async with asyncio.timeout_at(deadline):
                async with request_client(self.http_client, transport=self.transport) as client:
                    async with client.stream("POST", self.endpoint, json=descriptor,
                            headers=headers, extensions={"trace": timing.trace}) as response:
                        timing.headers(response)
                        if response.status_code not in (200, 204):
                            failure = ApiASRError("ASR model unavailable or stale")
                            failure.http_status = response.status_code
                            raise failure
                        raw = bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=4096):
                            if len(raw) + len(chunk) > MAX_RESPONSE:
                                raise ValueError
                            raw.extend(chunk)
                        timing.mark("body_ms")
                        timing.points["body_bytes"] = len(raw)
                        hit = response.status_code == 204
                        if hit:
                            if ticket is None:
                                raise ValueError
                            raw = ticket.hit(response, raw)
                        proof = response.headers.get(PROOF_HEADER)
                        ttl_headers = response.headers.get_list(TTL_HEADER)
            value = json.loads(raw)
            if not isinstance(value, dict) or set(value) != {"descriptor", "config"} or value["descriptor"] != descriptor:
                raise ValueError
            config = value["config"]
            fields = {"provider", "base_url", "model", "api_key"}
            if "parameters" in descriptor:
                fields.add("parameters")
            if (not isinstance(config, dict) or set(config) != fields
                    or config["model"] != descriptor["model_id"]
                    or config.get("parameters") != descriptor.get("parameters")):
                raise ValueError
            selected = ASRConfig(**config)
            if ticket is not None:
                ticket.check_current()
                if not hit:
                    ticket.commit(raw, config, proof, ttl_headers)
                cache_event("asr", "hit" if hit else "full")
            timing.outcome = "hit" if hit else "full"
            timing.mark("validated_ms")
            return selected
        except (TimeoutError, httpx.TimeoutException):
            if ticket is not None:
                ticket.invalidate()
            raise ApiASRTimeout("ASR resolver timeout") from None
        except ApiASRError:
            if ticket is not None:
                ticket.invalidate()
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError):
            if ticket is not None:
                ticket.invalidate()
            raise ApiASRError("ASR resolver unavailable or invalid response") from None
        finally:
            if ticket is not None:
                ticket.release()
            timing.finish()


def resolver_from_env():
    return ASRResolver(os.environ.get("OMNI_ASR_API_RESOLVE_URL", ""),
                       os.environ.get("OMNI_ASR_API_RESOLVE_TOKEN", ""))
