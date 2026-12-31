"""Bounded READY-only speculation for a verified streaming ASR binding."""
import asyncio
from dataclasses import replace
import json
import logging
import os
from time import perf_counter

import httpx
from starlette.requests import ClientDisconnect
from starlette.responses import Response

from .api_asr_connections import session_scope, valid_session, MAX_PRECONNECT
from .api_asr_routes import asr_descriptor
from .api_resolver_cache import ResolverCache, PREWARM_LOOKUP
from .asr_model_profiles import ready_only_preconnect

ENV = "OMNI_ASR_PRECONNECT"
LOGGER = logging.getLogger("uvicorn.error")
DEADLINE = 3
HEAD_TASKS = set()


def enabled():
    return os.environ.get(ENV, "1") == "1"


def schedule(scope, route, *, socket_path="/run/omniduplex-api/asr-worker/stage.sock", transport=None):
    """Head only; caller owns the private scope and closes it on invalidation."""
    if not enabled() or len(HEAD_TASKS) >= MAX_PRECONNECT:
        return None
    if not ready_only_preconnect(route.get("model_id")):
        return None

    async def request():
        try:
            async with asyncio.timeout(DEADLINE+1), httpx.AsyncClient(
                transport=transport or httpx.AsyncHTTPTransport(uds=socket_path),
                timeout=DEADLINE+1, trust_env=False, follow_redirects=False,
            ) as client:
                await client.post("http://asr-api/session/preconnect",json={"session":scope,"route":route})
        except (httpx.HTTPError,OSError,TimeoutError):
            pass

    task=asyncio.create_task(request())
    HEAD_TASKS.add(task)
    task.add_done_callback(HEAD_TASKS.discard)
    return task


async def prepare(resolver, route, connector=None):
    from .api_asr_protocol import prepare_provider
    cache=getattr(resolver,"cache",None)
    temporary=None
    marker=None
    candidate=resolver
    if cache is not None:
        # No speculative lookup may occupy foreground singleflight or
        # republish an old credential after an authoritative invalidation.
        temporary=ResolverCache(ttl=cache.ttl,limit=1,now=cache.now)
        entry=cache.peek_warmed(route)
        if entry is not None:
            temporary.begin(route).slot.entry=entry
        else:
            marker=cache.reserve_warmup(route)
        candidate=replace(resolver,cache=temporary)
    token=PREWARM_LOOKUP.set(True)
    try:
        config=await candidate.select(route)
    finally:
        PREWARM_LOOKUP.reset(token)
        if marker is not None:
            cache.finish_warmup(marker,temporary.peek_warmed(route))
        if temporary is not None:
            temporary.clear()
    if not ready_only_preconnect(config.model,config.provider):
        return None
    # Compute the scope before ownership of a provider socket is acquired.
    scope=session_scope(route,config)
    connection=await prepare_provider(config,**({"connector":connector} if connector is not None else {}))
    return connection,scope


def endpoint(connections, capacity, resolver, *, connector=None, supported=True):
    async def handle(request):
        if not enabled() or not supported:
            return Response(status_code=204)
        try:
            raw=bytearray()
            async with asyncio.timeout(1):
                async for chunk in request.stream():
                    if len(raw)+len(chunk)>4096:
                        raise ValueError
                    raw.extend(chunk)
            d=json.loads(raw)
            if not isinstance(d,dict) or set(d)!={"session","route"} or not valid_session(d["session"]):
                raise ValueError
            route=asr_descriptor(d["route"])
            if not ready_only_preconnect(route["model_id"]):
                return Response(status_code=204)
        except (ValueError,TypeError,KeyError,AttributeError,ClientDisconnect,TimeoutError):
            return Response(status_code=400)
        async def run():
            LOGGER.info("stream_asr_preconnect outcome=attempt")
            active=getattr(request.app.state,"resolver",resolver)
            return await connections.preconnect(d["session"],lambda:prepare(active,route,connector),
                                                 limit=capacity.limit,active_count=lambda:capacity.active)
        async def disconnected():
            while (await request.receive())["type"]!="http.disconnect":
                pass
        started=perf_counter()
        task,watcher=asyncio.create_task(run()),asyncio.create_task(disconnected())
        outcome="failed"
        try:
            async with asyncio.timeout(DEADLINE):
                done,_=await asyncio.wait((task,watcher),return_when=asyncio.FIRST_COMPLETED)
                outcome="cancelled" if watcher in done or task.cancelled() else task.result()
        except Exception:
            pass
        finally:
            for t in (task,watcher):
                if not t.done() and not t.cancelling():t.cancel()
            await asyncio.gather(task,watcher,return_exceptions=True)
            LOGGER.info("stream_asr_preconnect outcome=%s elapsed_ms=%d",outcome,round((perf_counter()-started)*1000))
        return Response(status_code=204)
    return handle
