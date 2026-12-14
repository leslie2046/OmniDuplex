"""Optional least-leased route pools, backed by shared short-lived health samples.

Only deployment-owned, explicitly mapped endpoints are candidates. Health probes
are not actual model inference, and selection never migrates an existing socket.
"""
import asyncio
import logging
from datetime import timedelta
from urllib.parse import urlsplit,urlunsplit

import httpx
from sqlalchemy import func,select,delete
from sqlalchemy.orm import Session

from .access import digest,lock_access
from .models import GatewayRouteHealth
from .route_identity import route_ref,route_paused,route_leases

INTERVAL=5
FRESH=20
RECOVERY=5
log=logging.getLogger(__name__)


def database_now(db):
    return db.scalar(select(func.clock_timestamp()))


def health_status(db,cfg,upstream,stamp=None):
    if stamp is None:
        stamp=database_now(db)
    row=db.get(GatewayRouteHealth,(digest(cfg.oidc_issuer),route_ref(upstream)))
    if not row or not 0<=(stamp-row.sampled_at).total_seconds()<=FRESH:
        return "unknown"
    if not row.healthy or row.healthy_since is None:
        return "unavailable"
    return "healthy" if (row.sampled_at-row.healthy_since).total_seconds()>=RECOVERY else "warming"


def pool_members(cfg):
    return {endpoint for service in cfg.gateway_route_pools for endpoint in cfg.upstreams_for(service)}


def choose(db,cfg,model,binding=None):
    # Caller holds lock_access. Ticket issuance checks candidates without
    # reserving; WebSocket admission repeats selection and commits its lease.
    endpoints=(binding.upstream,) if binding else cfg.upstreams_for(model)
    if not endpoints:
        return None,"unconfigured"
    eligible=[endpoint for endpoint in endpoints if not route_paused(db,cfg,endpoint)]
    if not eligible:
        return None,"service_maintenance"
    if model not in cfg.gateway_route_pools:
        return eligible[0],None
    stamp=database_now(db)
    eligible=[endpoint for endpoint in eligible if health_status(db,cfg,endpoint,stamp)=="healthy"]
    if not eligible:
        return None,"no_healthy_instance"
    return min(eligible,key=lambda endpoint:(route_leases(db,cfg,endpoint),route_ref(endpoint))),None


async def probe_endpoint(client,endpoint):
    target=urlsplit(endpoint)
    url=urlunsplit(("https" if target.scheme=="wss" else "http",target.netloc,"/health","",""))
    try:
        async with asyncio.timeout(3):
            async with client.stream("GET",url) as response:
                return response.status_code==200
    except (httpx.HTTPError,TimeoutError,ValueError):
        return False


def sample_time(engine):
    with Session(engine) as db:
        return database_now(db)


def persist_samples(engine,cfg,stamp,observations):
    issuer=digest(cfg.oidc_issuer)
    with Session(engine) as db,db.begin():
        lock_access(db)
        for endpoint,healthy in sorted(observations.items()):
            key=(issuer,route_ref(endpoint))
            row=db.get(GatewayRouteHealth,key)
            if row and row.sampled_at>=stamp:
                continue
            since=(row.healthy_since if row and row.healthy and
                0<(stamp-row.sampled_at).total_seconds()<=FRESH and row.healthy_since else stamp)
            if row is None:
                row=GatewayRouteHealth(issuer_ref=key[0],route_ref=key[1])
                db.add(row)
            row.healthy=healthy
            row.sampled_at=stamp
            row.healthy_since=since if healthy else None
        db.execute(delete(GatewayRouteHealth).where(GatewayRouteHealth.issuer_ref==issuer,
            GatewayRouteHealth.sampled_at<stamp-timedelta(days=1)))


async def maintain_route_health(engine,cfg):
    while True:
        try:
            endpoints=sorted(pool_members(cfg))
            if endpoints:
                stamp=await asyncio.to_thread(sample_time,engine)
                async with httpx.AsyncClient(timeout=2,trust_env=False,follow_redirects=False) as client:
                    results=await asyncio.gather(*(probe_endpoint(client,e) for e in endpoints))
                await asyncio.to_thread(persist_samples,engine,cfg,stamp,dict(zip(endpoints,results)))
        except Exception:
            # Old observations expire automatically. Never make a route eligible
            # on failed persistence, and do not log private endpoint addresses.
            log.warning("Gateway route health sampling failed")
        await asyncio.sleep(INTERVAL)
