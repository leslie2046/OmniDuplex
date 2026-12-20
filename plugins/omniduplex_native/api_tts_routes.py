"""Managed TTS route authorization and private worker lookup."""
import asyncio
import hashlib
import json
import os
import re
from urllib.parse import urlsplit

import httpx

from omniduplex_native.api_routes import route_descriptor, verify
from omniduplex_native.api_tts import TTSError, settings_from_env
from omniduplex_native.api_tts_profile import SOCKET_PATH

TTS_FIELD = "omniduplex_tts_route_proof"
TTS_INFO = "omniduplex_api_tts_route"
TTS_HASH = "_api_tts_route_proof_hash"
TTS_ACK = "omniduplex_tts_bound_route"
TTS_PARAMETERS = "tts_parameters"
TTS_CATALOG = "_api_tts_catalog"
PATH = "/internal/omniduplex/api-tts/resolve"


def descriptor(value):
    route = route_descriptor(value)
    if not re.fullmatch(r"odt_[0-9a-f]{60}", route["route"]) or not route["connection_ref"].startswith("tts:"):
        raise ValueError("Invalid API TTS route")
    return route


def bound_route(runtime):
    return runtime[TTS_INFO]["route"] if TTS_INFO in runtime else None


def tts_route_for_update(token, current, key):
    fingerprint = hashlib.sha256(token.encode()).hexdigest() if isinstance(token, str) else None
    existing = current.get(TTS_INFO)
    if existing and fingerprint and fingerprint == current.get(TTS_HASH):
        return {}
    route = descriptor(verify(token, key))
    if existing and route != existing:
        raise ValueError("API TTS route cannot change within a session")
    return {TTS_INFO: route, TTS_HASH: fingerprint}


class TTSResolver:
    def __init__(self, endpoint, token):
        u = urlsplit(endpoint)
        if (not u.hostname or u.username is not None or u.query or u.fragment or u.path != PATH
                or u.port == 0 or not (u.scheme == "https" or
                (u.scheme == "http" and u.hostname in ("127.0.0.1", "::1", "localhost")))
                or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token)):
            raise ValueError("Invalid TTS resolver configuration")
        self.endpoint, self.token = endpoint, token

    async def select(self, value, http):
        try:
            route = descriptor(value)
            async with asyncio.timeout(3), http.stream("POST", self.endpoint, json=route,
                    headers={"Authorization":"Bearer " + self.token}) as response:
                response.raise_for_status()
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    if len(raw) + len(chunk) > 2**20:
                        raise ValueError("TTS directory too large")
                    raw.extend(chunk)
            result = json.loads(raw)
            config = result["config"]
            env, voices = config["env"], config["voices"]
            if (result["descriptor"] != route or env["OMNI_TTS_API_MODEL"] != route["model_id"]
                    or not isinstance(voices, list) or any(not isinstance(voice, str) for voice in voices)):
                raise ValueError("Invalid TTS route response")
            return settings_from_env(env), env, voices
        except (httpx.HTTPError, TimeoutError, TypeError, KeyError, ValueError, AttributeError, RecursionError):
            raise TTSError("TTS model unavailable or stale") from None


def resolver_from_env():
    endpoint = os.environ.get("OMNI_TTS_API_RESOLVE_URL")
    token = os.environ.get("OMNI_TTS_API_RESOLVE_TOKEN", "")
    return TTSResolver(endpoint or "", token) if endpoint or token else None


async def deployment_catalog():
    try:
        async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=SOCKET_PATH),
                                     timeout=0.8, trust_env=False) as client:
            response = await client.get("http://tts-api/parameters")
            response.raise_for_status()
            return response.json()
    except (httpx.HTTPError, ValueError):
        return None
