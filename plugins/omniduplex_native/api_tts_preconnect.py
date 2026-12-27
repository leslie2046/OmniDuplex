"""Opt-in, session-bound, READY-only Seed3 speculative upstream connection."""
import asyncio
from dataclasses import replace
import json
import logging
import os

from starlette.requests import ClientDisconnect
from starlette.responses import Response

from omniduplex_native.api_resolver_cache import ResolverCache, PREWARM_LOOKUP
from omniduplex_native.api_tts_connections import Idle, connection_scope
from omniduplex_native.api_tts_profile import parameter_rules, resolve_parameters, voice_profile
from omniduplex_native.api_tts_routes import descriptor
from omniduplex_native.tts_route_parameters import compact_voice_header

ENV = "OMNI_TTS_SEED3_PRECONNECT"
logger = logging.getLogger("uvicorn.error")
DEADLINE = 3
MAX_BODY = 8192


def enabled():
    # This is not a public application/client knob. Explicit opt-in only.
    return os.environ.get(ENV, "0") == "1"


def supported(profile):
    return (profile.name == "volcengine_seed3" and profile.session_reuse is True
            and voice_profile(profile.name, profile.model).get("ready_only_preconnect") is True)


def parameters(selected, voices, overrides):
    profile, voice, language, instruct, mode, fallback = selected
    overrides = dict(overrides)
    if overrides:
        voice = overrides.pop("voice", voice)
        if voice not in voices:
            raise ValueError("Unsupported TTS voice")
        rules = parameter_rules(profile.name, profile.model, voice)
        baseline = {k:v for k,v in profile.parameters.items() if k in rules and v is not None}
        values = resolve_parameters(profile.name, profile.model, voice, {**baseline, **overrides})
        profile = replace(profile, parameters=values)
        language, instruct = values.get("language"), values.get("instructions", "")
    return profile, voice, language, instruct, mode, fallback


async def prepare(app, resolver, route, overrides, connections):
    # Independent speculative cache slot: never hold the foreground's
    # singleflight. Existing unexpired configuration/proof may be copied,
    # but the resolver still performs its authoritative HTTP check now.
    cache = app.state.resolver_cache
    variant = compact_voice_header(overrides.get("voice"))
    temporary = ResolverCache(ttl=cache.ttl, limit=1, now=cache.now) if cache else None
    marker = None
    if cache is not None:
        entry = cache.peek_warmed(route, variant)
        if entry is not None:
            # Immutable proof + config snapshot; never publish it back.
            temporary.begin(route, variant).slot.entry = entry
        else:
            marker = cache.reserve_warmup(route, variant)
    token = PREWARM_LOOKUP.set(True)
    try:
        selected, env, voices = await resolver.select(route, app.state.resolver_http, compact=True,
                                                      requested_voice=overrides.get("voice"), cache=temporary)
    finally:
        PREWARM_LOOKUP.reset(token)
        if marker is not None:
            cache.finish_warmup(marker, temporary.peek_warmed(route, variant))
        if temporary is not None:
            temporary.clear()
    profile, voice, language, instruct, *_ = parameters(selected, voices, overrides)
    if not supported(profile):
        return None
    from omniduplex_native.api_tts import ADAPTERS
    pool, meta = {}, {}
    started = connections.now()
    adapter = ADAPTERS[profile.name](profile, voice, language, instruct, pool, env=env,
                                     http=app.state.http, managed=True, reuse_meta=meta)
    try:
        # Adapter start sends only init and checks ready. No text/flush/close
        # event or synthetic audio is sent. Idle retirement closes transport.
        await adapter.start()
        await adapter.release()
        if not pool:
            return None
        meta.update(preconnected=True, preconnected_at=connections.now(), close=lambda ws: ws.close())
        scope = connection_scope(route, profile, voice, language, instruct, env)
        result = Idle(pool, meta, started, connections.now(), profile.name, scope)
        pool = {}
        return result
    finally:
        await adapter.cancel()
        if pool:
            await connections._close(pool, profile.name, "preconnect_failed", meta)


def endpoint(connections, resolver, capacity):
    async def preconnect(request):
        if not enabled():
            return Response(status_code=204)
        try:
            raw = bytearray()
            async with asyncio.timeout(1):
                async for chunk in request.stream():
                    if len(raw)+len(chunk)>MAX_BODY:
                        raise ValueError
                    raw.extend(chunk)
            data = json.loads(raw)
            if set(data) != {"session","route","parameters"}:
                raise ValueError
            session, route, overrides = data["session"], descriptor(data["route"]), data["parameters"]
            if not isinstance(session,str) or not 1<=len(session)<=256 or not isinstance(overrides,dict):
                raise ValueError
            if "voice" in overrides and not isinstance(overrides["voice"],str):
                raise ValueError
            compact_voice_header(overrides.get("voice"))
            # The actual resolver-selected adapter must also match below.
            if voice_profile("volcengine_seed3", route["model_id"]).get("ready_only_preconnect") is not True:
                return Response(status_code=204)
        except (ValueError,TypeError,KeyError,AttributeError,TimeoutError,ClientDisconnect):
            return Response(status_code=400)
        async def run():
            logger.info("API TTS preconnect provider=volcengine_seed3 outcome=attempt")
            return await connections.preconnect(session,
                lambda: prepare(request.app,resolver,route,overrides,connections),
                limit=capacity.limit)
        async def disconnected():
            while (await request.receive())["type"] != "http.disconnect":
                pass
        task, watcher = asyncio.create_task(run()), asyncio.create_task(disconnected())
        outcome = "failed"
        try:
            async with asyncio.timeout(DEADLINE):
                done, _ = await asyncio.wait((task,watcher),return_when=asyncio.FIRST_COMPLETED)
                if watcher in done or task.cancelled():
                    outcome = "cancelled"
                else:
                    outcome = task.result()
        except Exception:
            outcome = "failed"
        finally:
            for t in (task,watcher):
                if not t.done() and not t.cancelling():
                    t.cancel()
            await asyncio.gather(task,watcher,return_exceptions=True)
            logger.info("API TTS preconnect provider=volcengine_seed3 outcome=%s",outcome)
        return Response(status_code=204)

    async def cancel(request):
        try:
            raw=bytearray()
            async with asyncio.timeout(1):
                async for chunk in request.stream():
                    if len(raw)+len(chunk)>1024:
                        raise ValueError
                    raw.extend(chunk)
            d=json.loads(raw)
            if set(d)!={"session"} or not isinstance(d["session"],str) or not 1<=len(d["session"])<=256:
                raise ValueError
        except (ValueError,TypeError,KeyError,ClientDisconnect,TimeoutError):
            return Response(status_code=400)
        await connections.cancel_preconnect(d["session"])
        return Response(status_code=204)
    return preconnect,cancel
