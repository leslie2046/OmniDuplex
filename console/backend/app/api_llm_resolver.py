"""Private worker configuration lookup; excluded from public Admin/Gateway schema."""
import json
import secrets
from time import monotonic

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from .api_binding import managed_route_config
from omniduplex_native.tts_route_parameters import TTS_COMPACT_HEADER, compact_voice_selection

PATH = "/internal/omniduplex/api-llm/resolve"
MAX_BODY = 4096


def resolver_router(cfg, engine, *, path=PATH, lookup_config=managed_route_config, token=None, tts_timing=False):
    api = APIRouter(include_in_schema=False)

    def lookup(descriptor, queued, timings, compact, voice):
        started = monotonic()
        if tts_timing:
            timings["resolver_queue_ms"] = round((started - queued) * 1000)
        with Session(engine) as db:
            if tts_timing:
                options = {"compact": True, "requested_voice": voice} if compact else {}
                result = lookup_config(db, cfg, descriptor, timings=timings, **options)
            else:
                result = lookup_config(db, cfg, descriptor)
        finished = monotonic()
        if tts_timing:
            timings["resolver_lookup_ms"] = round((finished - started) * 1000)
        return result, finished

    @api.post(path, include_in_schema=False)
    async def resolve_route(request: Request):
        entered = monotonic()
        if not cfg.cascade_managed_upstream:
            return Response(status_code=404)
        expected = cfg.api_llm_resolve_token.get_secret_value() if token is None else token
        supplied = request.headers.getlist("authorization")
        if (not expected or "origin" in request.headers or len(supplied) != 1
                or not secrets.compare_digest(supplied[0].encode(), ("Bearer " + expected).encode())):
            return Response(status_code=401)
        try:
            if request.url.query:
                raise ValueError
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > MAX_BODY:
                    return Response(status_code=413)
                raw.extend(chunk)
            descriptor = json.loads(raw)
            compact_headers = request.headers.getlist(TTS_COMPACT_HEADER)
            compact = tts_timing and bool(compact_headers)
            voice = None
            if compact:
                if len(compact_headers) != 1:
                    raise ValueError
                voice = compact_voice_selection(compact_headers[0])
        except (ValueError, TypeError, RecursionError):
            return Response(status_code=400)
        timings = {}
        queued = monotonic()
        if tts_timing:
            timings["resolver_server_input_ms"] = round((queued - entered) * 1000)
        config, finished = await run_in_threadpool(lookup, descriptor, queued, timings, compact, voice)
        if tts_timing:
            timings["resolver_server_return_ms"] = round((monotonic() - finished) * 1000)
        if config is None:
            return Response(status_code=409)
        result = {"descriptor": descriptor, "config": config}
        if tts_timing:
            result["timings"] = timings
        encoding = monotonic()
        response = JSONResponse(result, headers={"Cache-Control": "no-store"})
        if tts_timing:
            encoded = monotonic()
            # The JSON was encoded exactly once. Measure its construction and
            # complete route handler locally; avoid recoding credentials/body.
            response.headers["X-OD-Resolver-Encode-Ms"] = str(round((encoded - encoding) * 1000))
            response.headers["X-OD-Resolver-Handler-Ms"] = str(round((encoded - entered) * 1000))
        return response

    return api
