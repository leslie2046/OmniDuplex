"""Opportunistic configuration warmup over private Unix sockets only.

The configuration-only endpoint never constructs a provider adapter. The
separate, configurable provider preconnect endpoint is scheduled for authorized audio
sessions. Every actual synthesis/recognition/generation still goes through its
original fresh authoritative lookup.
"""
import asyncio
import json
import logging

import httpx
from starlette.requests import ClientDisconnect
from starlette.responses import Response

from omniduplex_native.api_resolver_cache_policy import cache_ttl_from_env

logger = logging.getLogger("uvicorn.error")
MAX_SESSIONS = 256
MAX_HEAD_INFLIGHT = 6
MAX_WORKER_INFLIGHT = 2
SOCKETS = {"llm": "/run/omniduplex-api/worker/stage.sock",
           "asr": "/run/omniduplex-api/asr-worker/stage.sock",
           "tts": "/run/omniduplex-api/tts/stage.sock"}
_sessions = {}
_tasks = set()
_preconnect_tasks = set()
_preconnect_state = {}


class WarmupEndpoint:
    def __init__(self, get_cache, resolve, validate):
        self.get_cache, self.resolve, self.validate = get_cache, resolve, validate
        self.active = 0

    async def __call__(self, request):
        # Starlette Route wraps this callable below in an async endpoint.
        cache = self.get_cache(request.app)
        if cache is None or not cache.ttl or self.active >= MAX_WORKER_INFLIGHT:
            return Response(status_code=204)
        try:
            raw = bytearray()
            async with asyncio.timeout(1):
                async for chunk in request.stream():
                    if len(raw)+len(chunk) > 4096:
                        raise ValueError
                    raw.extend(chunk)
            route, variant, voice = self.validate(json.loads(raw))
        except (TimeoutError, ClientDisconnect, ValueError, TypeError, KeyError, RecursionError):
            return Response(status_code=400)
        # No new slot, no renewal or authority query on an already warm/filling
        # entry. This is a hint only, never a successful task admission.
        if self.active >= MAX_WORKER_INFLIGHT:
            return Response(status_code=204)
        reservation = cache.reserve_warmup(route, variant)
        if reservation is None:
            return Response(status_code=204)
        # The speculative lookup uses an isolated one-entry cache. A slow,
        # failed or cancelled prewarm may neither block nor invalidate a real
        # request. Publish only if the reserved generation is still untouched.
        from omniduplex_native.api_resolver_cache import ResolverCache, PREWARM_LOOKUP
        temporary = ResolverCache(ttl=cache.ttl, limit=1, now=cache.now)
        entry = None
        self.active += 1
        async def disconnected():
            while True:
                if (await request.receive())["type"] == "http.disconnect":
                    return
        async def speculative():
            purpose = PREWARM_LOOKUP.set(True)
            try:
                return await self.resolve(request.app, route, voice, temporary)
            finally:
                PREWARM_LOOKUP.reset(purpose)
        tasks = (asyncio.create_task(speculative()),
                 asyncio.create_task(disconnected()))
        try:
            async with asyncio.timeout(3):
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                if tasks[1] in done:
                    return Response(status_code=204)
                tasks[0].result()
                entry = temporary.peek_warmed(route, variant)
            return Response(status_code=204)
        except Exception:
            # No provider, no retry and no raw exception information. Foreground
            # resolver retains all normal status/auth/error behavior.
            return Response(status_code=409)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            cache.finish_warmup(reservation, entry)
            temporary.clear()
            self.active -= 1

    async def endpoint(self, request):
        return await self(request)


def route_input(validate):
    def parse(data):
        if not isinstance(data, dict) or set(data) != {"route"}:
            raise ValueError
        return validate(data["route"]), None, None
    return parse


def tts_input(data):
    from omniduplex_native.api_tts_routes import descriptor
    from omniduplex_native.tts_route_parameters import compact_voice_header
    if not isinstance(data, dict) or set(data) != {"route", "voice"}:
        raise ValueError
    voice = data["voice"]
    return descriptor(data["route"]), compact_voice_header(voice), voice


def _routes(runtime):
    from omniduplex_native.api_asr_routes import ASR_INFO, asr_descriptor
    from omniduplex_native.api_routes import ROUTE_INFO, route_descriptor
    from omniduplex_native.api_managed_routes import managed_route
    from omniduplex_native.api_tts_routes import TTS_INFO, TTS_PARAMETERS
    result = {}
    try:
        if route := runtime.get(ASR_INFO):
            result["asr"] = {"route": asr_descriptor(json.loads(route))}
        if route := runtime.get(ROUTE_INFO):
            route = route_descriptor(json.loads(route))
            if managed_route(route):
                result["llm"] = {"route": route}
        if route := runtime.get(TTS_INFO):
            candidate = {"route": route, "voice": runtime.get(TTS_PARAMETERS, {}).get("voice")}
            tts_input(candidate)
            result["tts"] = candidate
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        # Normal foreground validation remains decisive.
        return {}
    return result


async def _warm(kind, payload):
    try:
        async with asyncio.timeout(3), httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=SOCKETS[kind]),
                timeout=3, trust_env=False, follow_redirects=False) as client:
            response = await client.post("http://worker/resolver/prewarm", json=payload)
            if response.status_code == 404:
                return  # old worker in rolling upgrade
            logger.info("API resolver prewarm kind=%s outcome=%s", kind,
                        "processed" if response.status_code == 204 else "unavailable")
    except (httpx.HTTPError, OSError, TimeoutError):
        return


async def _preconnect(payload, path="/session/preconnect"):
    try:
        async with asyncio.timeout(4), httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=SOCKETS["tts"]),
                timeout=4, trust_env=False, follow_redirects=False) as client:
            await client.post("http://worker"+path,json=payload)
    except (httpx.HTTPError,OSError,TimeoutError):
        pass


def _schedule_preconnect(session, routes):
    from omniduplex_native.api_tts_preconnect import enabled
    from omniduplex_native.api_tts_routes import TTS_PARAMETERS
    if not enabled():
        return False
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    sid = session.session_id
    candidate = routes.get("tts")
    audio = "audio" in getattr(getattr(session,"config",None),"resolved_modalities",())
    previous = _preconnect_state.get(sid)
    if not candidate or not audio:
        if previous is not None:
            task = previous[1]
            if not task.done():
                task.cancel()
            # The worker discards only unused speculative sockets. Never
            # terminate a real active response on a modality-only update.
            _preconnect_state.pop(sid,None)
            if len(_preconnect_tasks)<MAX_HEAD_INFLIGHT:
                task=asyncio.create_task(_preconnect({"session":sid},"/session/preconnect/cancel"))
                _preconnect_tasks.add(task)
                task.add_done_callback(_preconnect_tasks.discard)
        return False
    payload={"session":sid,"route":candidate["route"],"parameters":dict(session.runtime_config.get(TTS_PARAMETERS,{}))}
    if previous is not None:
        if previous[0] != payload:
            # Hot parameters are no longer the same authorized initialization.
            # Retire the unused socket; use normal foreground resolution for
            # the new parameters rather than generating another speculative task.
            previous[1].cancel()
            if len(_preconnect_tasks)<MAX_HEAD_INFLIGHT:
                task=asyncio.create_task(_preconnect({"session":sid},"/session/preconnect/cancel"))
                _preconnect_tasks.add(task)
                task.add_done_callback(_preconnect_tasks.discard)
                _preconnect_state[sid]=(payload,task)
            return False
        return True
    if len(_preconnect_tasks)>=MAX_HEAD_INFLIGHT or len(_preconnect_state)>=MAX_SESSIONS:
        return False
    task=asyncio.create_task(_preconnect(payload))
    _preconnect_state[sid]=(payload,task)
    _preconnect_tasks.add(task)
    task.add_done_callback(_preconnect_tasks.discard)
    return True


def output_mode_changed(session):
    from omniduplex_native.api_tts_preconnect import enabled
    if enabled():
        _schedule_preconnect(session,_routes(session.runtime_config))


def schedule(session, *, defer_streaming_asr=False):
    # Called solely after committed Native runtime configuration. The
    # server-owned descriptor already passed normal route proof validation.
    # No new work on duplicate ACKs; shed background work instead of queuing.
    routes = _routes(session.runtime_config)
    if defer_streaming_asr and "asr" in routes:
        from .api_asr_preconnect import enabled as asr_preconnect_enabled
        from .asr_model_profiles import ready_only_preconnect
        if asr_preconnect_enabled() and ready_only_preconnect(routes["asr"]["route"]["model_id"]):
            routes.pop("asr")
    if _schedule_preconnect(session,routes):
        # The speculative resolver also warms the configuration, so
        # avoid a duplicate independent TTS background resolver.
        routes.pop("tts",None)
    if not routes:
        return
    try:
        loop = asyncio.get_running_loop()
        enabled = cache_ttl_from_env()
    except (RuntimeError, ValueError):
        return
    sid = session.session_id
    if not enabled or (sid not in _sessions and len(_sessions) >= MAX_SESSIONS):
        return
    seen, tasks = _sessions.setdefault(sid, ({}, set()))
    for kind, payload in routes.items():
        if seen.get(kind) == payload or len(_tasks) >= MAX_HEAD_INFLIGHT:
            continue
        seen[kind] = payload
        task = loop.create_task(_warm(kind, payload))
        _tasks.add(task)
        tasks.add(task)
        task.add_done_callback(_tasks.discard)
        task.add_done_callback(tasks.discard)


async def close(session):
    pending = _preconnect_state.pop(session.session_id,None)
    if pending is not None:
        pending[1].cancel()
        await asyncio.gather(pending[1],return_exceptions=True)
    state = _sessions.pop(session.session_id, None)
    if state:
        tasks = tuple(state[1])
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
