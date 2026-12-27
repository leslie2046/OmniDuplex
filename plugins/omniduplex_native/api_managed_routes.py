"""Version-pinned lookup through a deployment-owned Console endpoint."""
import asyncio
from dataclasses import dataclass, field, replace
from contextlib import asynccontextmanager
import json
import os
import re
from urllib.parse import urlsplit

import httpx

from omniduplex_native.api_resolver_http import request_client, ResolverTiming
from omniduplex_native.api_resolver_cache import ResolverCache, cache_lifespan, cache_event, PROOF_HEADER
from omniduplex_native.api_resolver_cache_policy import TTL_HEADER

from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMError, ApiLLMTimeout
from omniduplex_native.api_routes import route_descriptor

PATH = "/internal/omniduplex/api-llm/resolve"
MANAGED_ROUTE = re.compile(r"odm_[0-9a-f]{60}")
MAX_RESPONSE = 16384
RESOLVE_TIMEOUT = 3


def managed_route(value):
    return (isinstance(value, dict) and isinstance(value.get("route"), str)
            and MANAGED_ROUTE.fullmatch(value["route"]) is not None)


@dataclass(frozen=True)
class ManagedResolver:
    endpoint: str = field(repr=False)
    token: str = field(repr=False)
    timeout: float = 60
    include_usage: bool = True
    transport: object = field(default=None, repr=False, compare=False)
    http_client: httpx.AsyncClient | None = field(default=None, repr=False, compare=False)
    cache: ResolverCache | None = field(default=None, repr=False, compare=False)

    def __post_init__(self):
        url = urlsplit(self.endpoint)
        if (not url.hostname or url.username is not None or url.query or url.fragment
                or url.path != PATH or url.port == 0
                or not (url.scheme == "https" or (url.scheme == "http"
                        and url.hostname in ("127.0.0.1", "::1", "localhost")))
                or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", self.token)):
            raise ValueError("Invalid managed API resolver")

    @asynccontextmanager
    async def lifespan(self):
        async with request_client(transport=self.transport) as client, cache_lifespan() as cache:
            yield replace(self, http_client=client, cache=cache)

    async def select(self, descriptor):
        timing = ResolverTiming("llm")
        ticket = None
        try:
            descriptor = route_descriptor(descriptor)
            if not managed_route(descriptor) or not descriptor["connection_ref"].startswith("model:"):
                raise ValueError
            deadline = asyncio.get_running_loop().time() + RESOLVE_TIMEOUT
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
                            raise ApiLLMError("Managed API model unavailable or stale")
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
            if (not isinstance(value, dict) or set(value) != {"descriptor", "config"}
                    or value["descriptor"] != descriptor):
                raise ValueError
            config = value["config"]
            if (not isinstance(config, dict)
                    or set(config) != {"base_url", "model", "api_key", "provider", "enable_thinking"}
                    or not all(isinstance(config[k], str) for k in ("base_url", "model", "api_key", "provider"))
                    or config["model"] != descriptor["model_id"]
                    or not config["base_url"] or len(config["base_url"]) > 1024
                    or len(config["api_key"]) > 8192):
                raise ValueError
            selected = ApiLLMConfig(**config, timeout=self.timeout, include_usage=self.include_usage)
            if ticket is not None:
                ticket.check_current()
                if not hit:
                    ticket.commit(raw, config, proof, ttl_headers)
                cache_event("llm", "hit" if hit else "full")
            timing.outcome = "hit" if hit else "full"
            timing.mark("validated_ms")
            return selected
        except (TimeoutError, httpx.TimeoutException):
            if ticket is not None:
                ticket.invalidate()
            raise ApiLLMTimeout("Managed API resolver timeout") from None
        except ApiLLMError:
            if ticket is not None:
                ticket.invalidate()
            raise
        except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError):
            if ticket is not None:
                ticket.invalidate()
            raise ApiLLMError("Managed API resolver unavailable or invalid response") from None
        finally:
            if ticket is not None:
                ticket.release()
            timing.finish()


def resolver_from_env(spec):
    endpoint = os.environ.get("OMNI_LLM_API_RESOLVE_URL", "")
    token = os.environ.get("OMNI_LLM_API_RESOLVE_TOKEN", "")
    return ManagedResolver(endpoint, token, float(spec.get("timeout", 60)),
                           bool(spec.get("include_usage", True)))
