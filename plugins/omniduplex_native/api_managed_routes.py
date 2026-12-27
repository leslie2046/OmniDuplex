"""Version-pinned lookup through a deployment-owned Console endpoint."""
import asyncio
from dataclasses import dataclass, field, replace
from contextlib import asynccontextmanager
import json
import os
import re
from urllib.parse import urlsplit

import httpx

from omniduplex_native.api_resolver_http import request_client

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
        async with request_client(transport=self.transport) as client:
            yield replace(self, http_client=client)

    async def select(self, descriptor):
        try:
            descriptor = route_descriptor(descriptor)
            if not managed_route(descriptor) or not descriptor["connection_ref"].startswith("model:"):
                raise ValueError
            async with asyncio.timeout(RESOLVE_TIMEOUT):
                async with request_client(self.http_client, transport=self.transport) as client:
                    async with client.stream("POST", self.endpoint, json=descriptor,
                            headers={"Authorization": "Bearer " + self.token,
                                     "Accept": "application/json"}) as response:
                        if response.status_code != 200:
                            raise ApiLLMError("Managed API model unavailable or stale")
                        raw = bytearray()
                        async for chunk in response.aiter_bytes(chunk_size=4096):
                            if len(raw) + len(chunk) > MAX_RESPONSE:
                                raise ValueError
                            raw.extend(chunk)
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
            return ApiLLMConfig(**config, timeout=self.timeout, include_usage=self.include_usage)
        except (TimeoutError, httpx.TimeoutException):
            raise ApiLLMTimeout("Managed API resolver timeout") from None
        except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError):
            raise ApiLLMError("Managed API resolver unavailable or invalid response") from None


def resolver_from_env(spec):
    endpoint = os.environ.get("OMNI_LLM_API_RESOLVE_URL", "")
    token = os.environ.get("OMNI_LLM_API_RESOLVE_TOKEN", "")
    return ManagedResolver(endpoint, token, float(spec.get("timeout", 60)),
                           bool(spec.get("include_usage", True)))
