"""Read-only inference inventory. Never accept a network target from a client."""

from datetime import datetime, timedelta
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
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
