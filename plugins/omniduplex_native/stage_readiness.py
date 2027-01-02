"""Read-only, bounded membership snapshot for the split Native Head.

Never dispatch a request, mutate affinity, expose addresses, or infer model
readiness from container logs. A routing snapshot is not an inference probe.
"""
import math
import time

MAX_AGE_SECONDS = 35
MAX_REPLICAS = 64


def snapshot(engine, *, now=None):
    now = time.time() if now is None else now
    pools = list(engine.stage_pools)
    if not 1 <= len(pools) <= 7:
        raise ValueError("unsupported stage inventory")
    stages = []
    for pool in pools:
        live = set(pool.live_replica_ids())
        if len(live) > MAX_REPLICAS:
            raise ValueError("oversized replica inventory")
        available = {rid for rid in live if pool.is_replica_available(rid)}
        if pool.is_distributed:
            # The exact upstream routing candidate set requires both UP and
            # attached. Also reject stale cached heartbeats if the hub stalls.
            candidates = pool._collect_serviceable_replicas()
            routable = {rid for rep, rid in candidates
                        if rid in available and math.isfinite(rep.last_heartbeat)
                        and -5 <= now - rep.last_heartbeat <= MAX_AGE_SECONDS}
            mode = "coordinator"
        else:
            routable = available
            mode = "local"
        stages.append({"stage_id": pool.stage_id, "mode": mode,
                       "attached": len(live), "routable": len(routable)})
    if [s["stage_id"] for s in stages] != list(range(len(stages))):
        raise ValueError("unexpected stage IDs")
    return {"version": 1, "sampled_at": now, "stages": stages}


def install(app):
    from fastapi import Request
    from fastapi.responses import JSONResponse
    from omniduplex_native.stage_otel import report_routable
    from omniduplex_native.local_models import public_models

    from omniduplex_native.cluster_config import enabled as clustered
    if clustered():
        from omniduplex_native.cluster_http import install as install_cluster
        install_cluster(app)

    observed_routable = set()

    @app.get("/internal/omniduplex/stage-readiness", include_in_schema=False)
    async def stage_readiness(request: Request, local_models: bool = False):
        # The staged Head listens on loopback; do not expose this path via
        # the public reverse proxy. Ignore forwarded client headers.
        if request.client is None or request.client.host not in ("127.0.0.1", "::1"):
            return JSONResponse({"detail": "not_found"}, status_code=404)
        try:
            client = request.app.state.engine_client
            result = snapshot(client.engine)
            warmup = getattr(request.app.state, "duplex_warmup_done", None)
            result["warmup_pending"] = warmup is not None and not warmup.is_set()
        except Exception:
            return JSONResponse({"detail": "unavailable"}, status_code=503)
        try:
            report_routable(result, observed_routable)
        except Exception:
            # Diagnostics never change the private readiness endpoint.
            pass
        if local_models:
            result["local_models"] = public_models()
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
