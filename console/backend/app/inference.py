"""Read-only inference inventory. Never accept a network target from a client."""

from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .access import now
from .config import Settings
from .models import Application, User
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
        result = []
        for model in SERVICES:
            supported = model in NATIVE_MODELS
            upstream = cfg.upstream_for(model) if supported else None
            if model == 'cascade-api':
                targets = sorted({route.upstream for route in cfg.cascade_api_routes.values()})
                # More than one deployment: do not imply health of all from a single probe.
                health = probe_health(targets[0]) if len(targets) == 1 else ('unknown' if targets else 'unconfigured')
                result.append(InferenceService(id=model, configured=bool(targets), gateway_supported=True,
                    native_model=NATIVE_MODELS[model], health=health,
                    bound_apps=bindings.get(model, (0, 0))[0], enabled_apps=bindings.get(model, (0, 0))[1]))
                continue
            health = probe_health(upstream) if upstream else (
                "unconfigured" if supported else "unsupported")
            total, enabled = bindings.get(model, (0, 0))
            result.append(InferenceService(
                id=model, configured=bool(upstream), gateway_supported=supported,
                native_model=NATIVE_MODELS.get(model), health=health,
                bound_apps=total, enabled_apps=enabled))
        return InferenceInventory(sampled_at=now(), services=result)

    return api
