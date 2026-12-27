"""Managed TTS route authorization and private worker lookup."""
import asyncio
import hashlib
import json
import os
import re
from urllib.parse import urlsplit

import httpx

from omniduplex_native.api_routes import route_descriptor, verify
from omniduplex_native.api_tts import TTSError, settings_from_config
from omniduplex_native.api_resolver_cache import cache_event, PROOF_HEADER
from omniduplex_native.api_resolver_cache_policy import TTL_HEADER
from omniduplex_native.tts_route_parameters import parameter_digest, TTS_COMPACT_HEADER, compact_voice_header

TTS_FIELD = "omniduplex_tts_route_proof"
TTS_INFO = "omniduplex_api_tts_route"
TTS_HASH = "_api_tts_route_proof_hash"
TTS_ACK = "omniduplex_tts_bound_route"
TTS_PARAMETERS = "tts_parameters"
PATH = "/internal/omniduplex/api-tts/resolve"


def descriptor(value):
    route = route_descriptor(value)
    if not re.fullmatch(r"odt_[0-9a-f]{60}", route["route"]) or not route["connection_ref"].startswith("tts:"):
        raise ValueError("Invalid API TTS route")
    return route


def bound_route(runtime):
    return runtime[TTS_INFO]["route"] if TTS_INFO in runtime else None


def tts_route_for_update(token, parameters, current, key):
    digest = parameter_digest(parameters)
    fingerprint = hashlib.sha256(token.encode()).hexdigest() if isinstance(token, str) else None
    existing = current.get(TTS_INFO)
    if existing and fingerprint and fingerprint == current.get(TTS_HASH):
        # An existing session may retain the original proof beyond expiry.
        # Treat it as unchanged only when the already verified options match.
        if digest != parameter_digest(current.get(TTS_PARAMETERS)):
            raise ValueError("Invalid API TTS parameter authorization")
        return {}
    route = descriptor(verify(token, key, tts_parameter_digest=digest))
    if existing and route != existing:
        raise ValueError("API TTS route cannot change within a session")
    return {TTS_INFO: route, TTS_HASH: fingerprint, TTS_PARAMETERS: dict(parameters)}


class TTSResolver:
    def __init__(self, endpoint, token):
        u = urlsplit(endpoint)
        if (not u.hostname or u.username is not None or u.query or u.fragment or u.path != PATH
                or u.port == 0 or not (u.scheme == "https" or
                (u.scheme == "http" and u.hostname in ("127.0.0.1", "::1", "localhost")))
                or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token)):
            raise ValueError("Invalid TTS resolver configuration")
        self.endpoint, self.token = endpoint, token

    async def select(self, value, http, *, timing=None, compact=False, requested_voice=None, cache=None):
        # httpcore trace events carry transport metadata. Map only fixed
        # lifecycle names; never inspect or log the trace info object.
        trace_marks = {
            "connection.connect_tcp.started": "resolver_tcp_start_ms",
            "connection.connect_tcp.complete": "resolver_tcp_end_ms",
            "connection.start_tls.started": "resolver_tls_start_ms",
            "connection.start_tls.complete": "resolver_tls_end_ms",
            "http11.send_request_body.complete": "resolver_request_sent_ms",
            "http2.send_request_body.complete": "resolver_request_sent_ms",
        }

        async def trace(name, _info):
            phase = trace_marks.get(name)
            if phase is not None:
                timing.mark(phase)

        ticket = None
        try:
            route = descriptor(value)
            if timing is not None:
                timing.mark("resolver_http_start_ms")
            deadline = asyncio.get_running_loop().time() + 3
            headers = {"Authorization": "Bearer " + self.token}
            if compact:
                headers[TTS_COMPACT_HEADER] = compact_voice_header(requested_voice)
                if cache is not None:
                    if timing is not None:
                        timing.mark("resolver_cache_wait_start_ms")
                    async with asyncio.timeout_at(deadline):
                        ticket = await cache.acquire(route, headers[TTS_COMPACT_HEADER])
                    if timing is not None:
                        timing.mark("resolver_cache_wait_end_ms")
                    headers.update(ticket.headers())
            hit = False
            proof = None
            ttl_headers = ()
            if timing is not None:
                timing.mark("resolver_http_dispatch_ms")
            async with asyncio.timeout_at(deadline), http.stream("POST", self.endpoint, json=route,
                    headers=headers,
                    extensions={"trace": trace} if timing is not None else None) as response:
                if timing is not None:
                    timing.mark("resolver_headers_ms")
                response.raise_for_status()
                if response.status_code not in (200, 204):
                    raise ValueError("Invalid resolver status")
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    if len(raw) + len(chunk) > 2**20:
                        raise ValueError("TTS directory too large")
                    raw.extend(chunk)
                if timing is not None:
                    timing.mark("resolver_body_ms")
                    timing.points["resolver_body_bytes"] = len(raw)
                    # Server timings are durations, not client-clock offsets.
                    server_headers = {}
                    for name, field in (("encode", "resolver_server_encode_ms"),
                                        ("handler", "resolver_server_handler_ms"),
                                        ("queue", "resolver_queue_ms"),
                                        ("lookup", "resolver_lookup_ms"),
                                        ("input", "resolver_server_input_ms"),
                                        ("return", "resolver_server_return_ms")):
                        value = response.headers.get("X-OD-Resolver-" + name + "-Ms", "")
                        if re.fullmatch(r"[0-9]{1,8}", value):
                            server_headers[field] = int(value)
                    timing.resolver(server_headers)
                hit = response.status_code == 204
                if hit:
                    if ticket is None:
                        raise ValueError
                    raw = ticket.hit(response, raw)
                proof = response.headers.get(PROOF_HEADER)
                ttl_headers = response.headers.get_list(TTL_HEADER)
            result = json.loads(raw)
            if timing is not None:
                timing.mark("resolver_json_ms")
            config = result["config"]
            env = config["env"]
            if result["descriptor"] != route or env["OMNI_TTS_API_MODEL"] != route["model_id"]:
                raise ValueError("Invalid TTS route response")
            selected = settings_from_config(env)
            chosen = selected[1] if requested_voice is None else requested_voice
            if compact and set(config) == {"env", "voice"}:
                if not isinstance(config["voice"], str) or config["voice"] != chosen:
                    raise ValueError("Invalid TTS voice confirmation")
                voices = [config["voice"]]
            elif set(config) == {"env", "voices"}:
                # Old Console ignores the compact header. Verify membership
                # normally; no retry / fallback on an authentication failure.
                voices = config["voices"]
                if not isinstance(voices, list) or any(not isinstance(v, str) for v in voices):
                    raise ValueError("Invalid TTS route response")
                if compact and chosen not in voices:
                    raise ValueError("Unsupported TTS voice")
            else:
                raise ValueError("Invalid TTS route response")
            if timing is not None:
                if not hit:
                    timing.resolver(result.get("timings"))
                timing.mark("resolver_validated_ms")
            if ticket is not None:
                ticket.check_current()
                if not hit:
                    ticket.commit(raw, config, proof, ttl_headers)
                cache_event("tts", "hit" if hit else "full")
                if timing is not None:
                    timing.cache_hit = hit if (hit or ticket.slot.entry is not None) else None
            return selected, env, voices
        except (httpx.HTTPError, TimeoutError, TypeError, KeyError, ValueError, AttributeError, RecursionError):
            if ticket is not None:
                ticket.invalidate()
            raise TTSError("TTS model unavailable or stale") from None
        finally:
            if ticket is not None:
                ticket.release()


def resolver_from_env():
    endpoint = os.environ.get("OMNI_TTS_API_RESOLVE_URL", "")
    token = os.environ.get("OMNI_TTS_API_RESOLVE_TOKEN", "")
    if not endpoint or not token:
        raise ValueError("API TTS requires OMNI_TTS_API_RESOLVE_URL and OMNI_TTS_API_RESOLVE_TOKEN")
    return TTSResolver(endpoint, token)
