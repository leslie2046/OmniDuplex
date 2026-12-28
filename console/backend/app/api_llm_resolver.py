"""Private worker configuration lookup; excluded from public Admin/Gateway schema."""
import json
import secrets
from time import monotonic

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response
from sqlalchemy.orm import Session

from .api_binding import managed_route_config
from . import resolver_validation as validation
from .gateway_hotpath import active_sampler, record_resolver
from omniduplex_native.tts_route_parameters import TTS_COMPACT_HEADER, compact_voice_selection
from omniduplex_native.api_resolver_cache_policy import cache_ttl_from_env, TTL_HEADER

PATH = "/internal/omniduplex/api-llm/resolve"
MAX_BODY = 4096


def resolver_router(cfg, engine, *, path=PATH, lookup_config=managed_route_config, token=None, tts_timing=False, kind="llm"):
    api = APIRouter(include_in_schema=False)
    ttl = cache_ttl_from_env()  # fail startup for invalid deployment configuration
    if tts_timing:
        kind = "tts"

    def lookup(descriptor, queued, timings, compact, voice, cache, proof):
        started = monotonic()
        timings["resolver_queue_ms"] = round((started - queued) * 1000)
        issued = None
        with Session(engine) as db:
            status = "refresh" if proof is None else validation.validate(db, cfg, kind, descriptor, compact, voice, proof, ttl=ttl)
            if status in ("hit", "denied"):
                result = None
            else:
                observations = []
                options = {}
                if cache and ttl:
                    options["observe_validation"] = lambda binding, evidence: observations.append((binding, evidence))
                if tts_timing:
                    options["timings"] = timings
                    if compact:
                        options.update(compact=True, requested_voice=voice)
                result = lookup_config(db, cfg, descriptor, **options)
                if result is not None and observations:
                    issued = validation.issue(cfg, kind, descriptor, compact, voice, *observations[0], ttl=ttl)
        finished = monotonic()
        timings["resolver_lookup_ms"] = round((finished - started) * 1000)
        return result, finished, status, issued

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
            cache_headers = request.headers.getlist(validation.CACHE_HEADER)
            proof_headers = request.headers.getlist(validation.PROOF_HEADER)
            if cache_headers not in ([], ["1"]) or len(proof_headers) > 1 or (proof_headers and not cache_headers):
                raise ValueError
            cache = bool(cache_headers) and (kind != "tts" or compact)
            if proof_headers and not cache:
                raise ValueError
            proof = proof_headers[0] if proof_headers else None
        except (ValueError, TypeError, RecursionError):
            return Response(status_code=400)
        sampler = active_sampler() if tts_timing else None
        timings = {}
        queued = monotonic()
        timings["resolver_server_input_ms"] = round((queued - entered) * 1000)
        config, finished, status, issued = await run_in_threadpool(
            lookup, descriptor, queued, timings, compact, voice, cache, proof)
        timings["resolver_server_return_ms"] = round((monotonic() - finished) * 1000)
        # Supply only bounded durations on 204: no config or proof in body.
        phase_headers = {
            "X-OD-Resolver-Queue-Ms": str(timings["resolver_queue_ms"]),
            "X-OD-Resolver-Lookup-Ms": str(timings["resolver_lookup_ms"]),
            "X-OD-Resolver-Input-Ms": str(timings["resolver_server_input_ms"]),
            "X-OD-Resolver-Return-Ms": str(timings["resolver_server_return_ms"]),
        }
        if status == "hit":
            # Distinct from a full JSON success or a rejected/stale route.
            # POST uses 204 (not conditional GET's 304).
            headers = {"Cache-Control": "no-store", validation.VALIDATED_HEADER: "1"}
            headers.update(phase_headers)
            handler_ms = round((monotonic() - entered) * 1000)
            headers["X-OD-Resolver-Handler-Ms"] = str(handler_ms)
            record_resolver(sampler, timings, handler_ms)
            return Response(status_code=204, headers=headers)
        if config is None:
            return Response(status_code=409)
        result = {"descriptor": descriptor, "config": config}
        if tts_timing:
            result["timings"] = timings
        encoding = monotonic()
        headers = {"Cache-Control": "no-store", **phase_headers}
        if issued is not None:
            headers[validation.PROOF_HEADER] = issued
            headers[TTL_HEADER] = str(ttl)
        response = JSONResponse(result, headers=headers)
        encoded = monotonic()
        # The JSON was encoded exactly once. Measure its construction and
        # complete route handler locally; avoid recoding credentials/body.
        response.headers["X-OD-Resolver-Encode-Ms"] = str(round((encoded - encoding) * 1000))
        handler_ms = round((encoded - entered) * 1000)
        response.headers["X-OD-Resolver-Handler-Ms"] = str(handler_ms)
        record_resolver(sampler, timings, handler_ms)
        return response

    return api
