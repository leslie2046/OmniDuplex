"""Private ASR-only configuration lookup. No public or browser credentials."""
import json
import secrets

from fastapi import APIRouter, Request
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, Response

from .asr_binding import managed_asr_config

PATH = "/internal/omniduplex/api-asr/resolve"


def asr_resolver_router(cfg, engine):
    api = APIRouter(include_in_schema=False)

    def lookup(descriptor):
        with Session(engine) as db:
            return managed_asr_config(db, cfg, descriptor)

    @api.post(PATH, include_in_schema=False)
    async def resolve_route(request: Request):
        if not cfg.api_asr_enabled:
            return Response(status_code=404)
        expected = cfg.api_asr_resolve_token.get_secret_value()
        supplied = request.headers.getlist("authorization")
        if (not expected or "origin" in request.headers or len(supplied) != 1
                or not secrets.compare_digest(supplied[0].encode(), ("Bearer " + expected).encode())):
            return Response(status_code=401)
        try:
            if request.url.query:
                raise ValueError
            raw = bytearray()
            async for chunk in request.stream():
                if len(raw) + len(chunk) > 4096:
                    return Response(status_code=413)
                raw.extend(chunk)
            descriptor = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return Response(status_code=400)
        config = await run_in_threadpool(lookup, descriptor)
        if config is None:
            return Response(status_code=409)
        return JSONResponse({"descriptor": descriptor, "config": config},
                            headers={"Cache-Control": "no-store"})

    return api
