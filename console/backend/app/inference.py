"""Read-only inference inventory. Never accept a network target from a client."""

from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select, literal_column
from sqlalchemy.orm import Session

from .access import now
from .config import Settings
from .models import Application, RealtimeSession, RealtimeResponse, User
from .protocol import NATIVE_MODELS

ServiceId = Literal["cascade-local", "cascade-api", "minicpm-o", "aura"]
Health = Literal["healthy", "unreachable", "unknown", "unconfigured", "unsupported"]
SERVICES: tuple[ServiceId, ...] = ("cascade-local", "cascade-api", "minicpm-o", "aura")


class InferenceService(BaseModel):
    id: ServiceId
    configured: bool
    gateway_supported: bool
    native_model: str | None
    health: Health
    bound_apps: int
    enabled_apps: int
    active_sessions: int = 0
    avg_ttfa_ms: int | None = None
    p95_ttfa_ms: int | None = None
    ttfa_samples: int = 0
    failed_responses: int = 0
    measured_responses: int = 0


class InferenceInventory(BaseModel):
    sampled_at: datetime
    services: list[InferenceService]


class PerformanceBucket(BaseModel):
    start: datetime
    ttft_avg_ms: int | None
    ttft_p95_ms: int | None
    ttft_samples: int
    ttfa_avg_ms: int | None
    ttfa_p95_ms: int | None
    ttfa_samples: int
    failed: int
    measured: int


class PerformanceHistory(BaseModel):
    start: datetime
    end: datetime
    step_minutes: int
    buckets: list[PerformanceBucket]


def performance_history(db, issuer, model, hours):
    # Fixed UTC buckets, final bucket may be partial; never invent latency.
    step = {1: 5, 6: 15, 24: 60, 168: 360}[hours]
    end = now()
    seconds = step * 60
    start = datetime.fromtimestamp(int(end.timestamp()) // seconds * seconds,
                                   timezone.utc) - timedelta(hours=hours) + timedelta(minutes=step)
    trace, log = RealtimeResponse, RealtimeSession
    interval = literal_column(f"INTERVAL '{step} minutes'")
    bucket = func.date_bin(interval, trace.ended_at,
                           literal_column("TIMESTAMPTZ '1970-01-01 00:00:00+00'"))
    metrics = []
    for field in (trace.ttft_ms, trace.ttfa_ms):
        valid = (trace.status == "completed") & field.is_not(None)
        metrics.extend((func.avg(field).filter(valid),
                        func.percentile_cont(0.95).within_group(field).filter(valid),
                        func.count(trace.id).filter(valid)))
    rows = db.execute(select(bucket, *metrics,
                func.count(trace.id).filter(trace.status == "failed"),
                func.count(trace.id))
        .join(log, log.id == trace.session_id).join(User, User.id == log.user_id)
        .where(User.issuer == issuer, log.model == model,
               trace.ended_at >= start, trace.ended_at < end,
               trace.status.in_(("completed", "failed")))
        .group_by(bucket).order_by(bucket)).all()
    values = {row[0]: row[1:] for row in rows}
    result = []
    for i in range(hours * 60 // step):
        stamp = start + timedelta(minutes=step * i)
        ft, fp, fn, fa, ap, an, failed, measured = values.get(stamp, (None,None,0,None,None,0,0,0))
        result.append(PerformanceBucket(start=stamp,
            ttft_avg_ms=round(ft) if ft is not None else None,
            ttft_p95_ms=round(fp) if fp is not None else None, ttft_samples=fn,
            ttfa_avg_ms=round(fa) if fa is not None else None,
            ttfa_p95_ms=round(ap) if ap is not None else None, ttfa_samples=an,
            failed=failed, measured=measured))
    return PerformanceHistory(start=start,end=end,step_minutes=step,buckets=result)


def probe_health(upstream: str) -> Health:
    # The host is exclusively from validated deployment settings.
    # Never follow redirects, use proxy settings, send credentials or read a body.
    target = urlsplit(upstream)
    url = urlunsplit(("https" if target.scheme == "wss" else "http",
                      target.netloc, "/health", "", ""))
    try:
        with httpx.Client(timeout=2.0, follow_redirects=False, trust_env=False) as client:
            with client.stream("GET", url) as response:
                return "healthy" if response.status_code == 200 else "unknown"
    except (httpx.RequestError, ValueError):
        return "unreachable"


def inference_router(cfg: Settings, database, admin):
    api = APIRouter()

    @api.get("/api/admin/inference/performance-history")
    def history(service: ServiceId, hours: int = Query(24, ge=1, le=168),
                actor: User = Depends(admin), db: Session = Depends(database)) -> PerformanceHistory:
        if hours not in (1, 6, 24, 168):
            raise HTTPException(422, "invalid_history_range")
        return performance_history(db, actor.issuer, service, hours)

    @api.get("/api/admin/inference/services")
    def services(actor: User = Depends(admin), db: Session = Depends(database)) -> InferenceInventory:
        rows = db.execute(select(Application.model, func.count(Application.id),
                                 func.count(Application.id).filter(Application.enabled))
                          .join(User, User.id == Application.owner_id)
                          .where(User.issuer == actor.issuer)
                          .group_by(Application.model))
        bindings = {model: (total, enabled) for model, total, enabled in rows}
        # Shared gateway lease counts are not upstream/GPU execution counts.
        log, trace = RealtimeSession, RealtimeResponse
        active = dict(db.execute(select(log.model, func.count(log.id))
            .join(User, User.id == log.user_id)
            .where(User.issuer == actor.issuer, log.ended_at.is_(None),
                   log.lease_until > func.clock_timestamp()).group_by(log.model)).all())
        valid_ttfa = (trace.status == "completed") & trace.ttfa_ms.is_not(None)
        metrics = {}
        for model, average, p95, count, failures, measured in db.execute(select(
                log.model, func.avg(trace.ttfa_ms).filter(valid_ttfa),
                func.percentile_cont(0.95).within_group(trace.ttfa_ms).filter(valid_ttfa),
                func.count(trace.id).filter(valid_ttfa),
                func.count(trace.id).filter(trace.status == "failed"),
                func.count(trace.id).filter(trace.status.in_(("completed", "failed"))))
            .join(log, log.id == trace.session_id).join(User, User.id == log.user_id)
            .where(User.issuer == actor.issuer, trace.ended_at >= now() - timedelta(hours=24))
            .group_by(log.model)):
            metrics[model] = dict(avg_ttfa_ms=round(average) if average is not None else None,
                p95_ttfa_ms=round(p95) if p95 is not None else None, ttfa_samples=count,
                failed_responses=failures, measured_responses=measured)

        result = []
        for model in SERVICES:
            observed = dict(active_sessions=active.get(model, 0), **metrics.get(model, {}))
            supported = model in NATIVE_MODELS
            upstream = cfg.upstream_for(model) if supported else None
            if model == 'cascade-api':
                targets = sorted({route.upstream for route in cfg.cascade_api_routes.values()})
                # More than one deployment: do not imply health of all from a single probe.
                health = probe_health(targets[0]) if len(targets) == 1 else ('unknown' if targets else 'unconfigured')
                result.append(InferenceService(id=model, configured=bool(targets), gateway_supported=True,
                    native_model=NATIVE_MODELS[model], health=health,
                    bound_apps=bindings.get(model, (0, 0))[0], enabled_apps=bindings.get(model, (0, 0))[1], **observed))
                continue
            health = probe_health(upstream) if upstream else (
                "unconfigured" if supported else "unsupported")
            total, enabled = bindings.get(model, (0, 0))
            result.append(InferenceService(
                id=model, configured=bool(upstream), gateway_supported=supported,
                native_model=NATIVE_MODELS.get(model), health=health,
                bound_apps=total, enabled_apps=enabled, **observed))
        return InferenceInventory(sampled_at=now(), services=result)

    return api
