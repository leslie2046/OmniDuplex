"""Private, bounded communication between an authenticated Gateway and one Native Head."""
import asyncio
import hmac
import json
import os

from . import cluster_config as cfg
from .cluster_registry import registry
from .cluster_routes import Rejected

ENDPOINT = "/internal/omniduplex/cluster"
GATEWAY = {"offer", "prepare", "renew", "cancel"}
ADMIN = {"status", "drain", "resume", "seal", "probe"}


async def api_status():
    """Socket-local counters only. Never probe a paid upstream or block on the Agent."""
    import httpx
    from .api_worker import SOCKET_PATH as llm
    from .api_asr_worker import SOCKET_PATH as asr
    from .api_tts_profile import SOCKET_PATH as tts

    async def status(name, path):
        try:
            async with httpx.AsyncClient(transport=httpx.AsyncHTTPTransport(uds=path),
                                         trust_env=False, timeout=0.5) as client:
                response = await client.get("http://worker/status")
                response.raise_for_status()
                values = response.json()
                active, limit = values["active"], values["limit"]
                cfg.require(cfg.positive(limit, 128) and type(active) is int and 0 <= active <= limit,
                            "Invalid API status")
                return name, {"ready": True, "active": active, "limit": limit}
        except (httpx.HTTPError, ValueError, OSError, KeyError, TypeError):
            return name, {"ready": False}
    return dict(await asyncio.gather(status("asr", asr), status("llm", llm), status("tts", tts)))


class ClusterEndpoints:
    """A cluster Head only serves admitted duplex sessions and private operations.

    vLLM also registers ordinary chat/completions routes. They have no duplex
    grant and would otherwise execute outside the capacity ledger.
    """
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        from starlette.datastructures import QueryParams
        from starlette.responses import Response
        path = scope.get("path", "")
        if scope["type"] == "websocket":
            query = QueryParams(scope["query_string"])
            if path != "/v1/realtime" or query.getlist("duplex") != ["1"]:
                await send({"type": "websocket.close", "code": 1008})
                return
        elif scope["type"] == "http" and not (path.startswith(ENDPOINT + "/")
                or path in ("/health", "/metrics", "/internal/omniduplex/stage-readiness")):
            return await Response(status_code=404)(scope, receive, send)
        await self.app(scope, receive, send)


def install(app):
    from fastapi import Request
    from fastapi.responses import JSONResponse
    from .local_models import public_models

    app.add_middleware(ClusterEndpoints)
    admin_key = os.environ.get("OMNI_CLUSTER_ADMIN_KEY")
    admission_key = os.environ.get("OMNI_CLUSTER_KEY")

    @app.post(ENDPOINT + "/{op}", include_in_schema=False)
    async def command(request: Request, op: str):
        headers = {"Cache-Control": "no-store"}
        key = admin_key if op in ADMIN else admission_key
        auth = request.headers.get("authorization", "")
        if (op not in GATEWAY | ADMIN or not key or not auth.isascii() or not hmac.compare_digest(auth, "Bearer " + key)
                or op in ADMIN and (not request.client or request.client.host not in ("127.0.0.1", "::1"))):
            return JSONResponse({"error": "not_found"}, status_code=404, headers=headers)
        try:
            raw = bytearray()
            async for part in request.stream():
                raw.extend(part)
                cfg.require(len(raw) <= 16384, "Request too large")
            body = json.loads(raw, object_pairs_hook=cfg.unique)
            m = registry()
            cfg.require(isinstance(body, dict) and body["pipeline"] == m.mode, "Wrong pipeline")
            if op in ("prepare", "renew", "cancel"):
                cfg.require(isinstance(body["token"], str) and len(body["token"]) == 64, "Invalid admission")
            manager = m.admissions
            api = await api_status() if m.spec["api"] and op not in ("renew", "cancel") else {}
            if op == "offer":
                result = manager.offer(api, body.get("probe"))
                result["models"] = public_models()
            elif op == "prepare":
                manager.prepare(body["ref"], body["allocation"], api, body.get("probe"),
                                token=body["token"], sampled=body["sampled"])
                result = {"prepared": True}
            elif op == "renew":
                manager.renew(body["token"])
                result = {"renewed": True, "receipt": manager.receipt(body["token"])}
            elif op == "cancel":
                result = {"released": manager.cancel(body["token"]), "receipt": manager.receipt(body["token"])}
            elif op == "status":
                result = manager.status(api)
                result["models"] = public_models()
            else:
                result = manager.control(op, body["slot"], api)
            return JSONResponse(result, headers=headers)
        except Rejected as exc:
            return JSONResponse({"error": exc.code}, status_code=409, headers=headers)
        except (ValueError, KeyError, OSError, TypeError, RecursionError, RuntimeError, AttributeError, IndexError):
            return JSONResponse({"error": "unavailable"}, status_code=503, headers=headers)
