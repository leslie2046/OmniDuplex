"""Persistent service-wide gateway admission control.

The access transaction lock serializes admission and maintenance changes.
Existing leases continue renewing; no forced disconnection.
"""
import secrets
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .access import digest
from .models import Audit, RealtimeSession, ServiceMaintenance, StageOperation, User
from .protocol import NATIVE_MODELS
from .route_identity import route_ref, monitor_leases, unknown_leases

ROOT = "/api/admin/inference/maintenance"
Service = Literal["cascade-local","cascade-api","aura"]


def paused(db, cfg, service):
    row = db.get(ServiceMaintenance,(digest(cfg.oidc_issuer),service))
    return bool(row and row.paused)


def lease_count(db,cfg,service):
    return db.scalar(select(func.count(RealtimeSession.id)).join(User,User.id==RealtimeSession.user_id)
        .where(User.issuer==cfg.oidc_issuer,RealtimeSession.model==service,
               RealtimeSession.ended_at.is_(None),
               RealtimeSession.lease_until>func.clock_timestamp()))


def unresolved_operations(db,cfg,service):
    # Include deleted/reconfigured monitor IDs conservatively: an old unknown
    # operation must not be silently ignored just because config changed.
    monitors=cfg.inference_monitors
    ids=db.scalars(select(StageOperation.monitor_id).where(
        StageOperation.issuer_ref==digest(cfg.oidc_issuer),
        StageOperation.state.in_(("submitting","running","unknown","restart_returned"))))
    return any(name not in monitors or monitors[name].service==service for name in ids)


class MaintenanceEdit(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    paused: bool
    version: int=Field(ge=0,le=2147483646)
    confirm: Literal[True]


class MaintenanceView(BaseModel):
    service: Service
    paused: bool
    version: int
    active_sessions: int
    updated_at: datetime | None
    state: Literal["accepting","draining","gateway_drained"]


def view(db,cfg,service):
    row=db.get(ServiceMaintenance,(digest(cfg.oidc_issuer),service))
    count=lease_count(db,cfg,service)
    is_paused=bool(row and row.paused)
    return MaintenanceView(service=service,paused=is_paused,version=row.version if row else 0,
        active_sessions=count,updated_at=row.updated_at if row else None,
        state=("draining" if count else "gateway_drained") if is_paused else "accepting")


def maintenance_router(cfg,database,admin):
    api=APIRouter()

    @api.get(ROOT)
    def inventory(actor: User=Depends(admin),db: Session=Depends(database)) -> list[MaintenanceView]:
        return [view(db,cfg,service) for service in NATIVE_MODELS]

    @api.patch(ROOT+"/{service}")
    def change(service: Service,value: MaintenanceEdit,actor: User=Depends(admin),
               db: Session=Depends(database)) -> MaintenanceView:
        # current() holds lock_access for authenticated mutations.
        key=(digest(cfg.oidc_issuer),service)
        row=db.get(ServiceMaintenance,key)
        version=row.version if row else 0
        if version!=value.version:
            raise HTTPException(409,"maintenance_stale")
        if not value.paused and unresolved_operations(db,cfg,service):
            raise HTTPException(409,"maintenance_operation_unresolved")
        if bool(row and row.paused)!=value.paused:
            if row is None:
                row=ServiceMaintenance(issuer_ref=key[0],service=service,version=0)
                db.add(row)
            row.paused=value.paused
            row.version=version+1
            row.updated_at=datetime.now(timezone.utc)
            db.add(Audit(actor_id=actor.id,user_id=actor.id,
                action="inference.maintenance.pause" if value.paused else "inference.maintenance.resume",
                after="service="+service,request_id=secrets.token_hex(16)))
            db.commit()
        return view(db,cfg,service)

    @api.get(ROOT+"/instances/list")
    def instances(actor: User=Depends(admin),db: Session=Depends(database)) -> list[dict]:
        return [instance_view(db,cfg,name,monitor) for name,monitor in sorted(cfg.inference_monitors.items())
                if monitor.gateway_upstream is not None]

    @api.patch(ROOT+"/instances/{monitor_id}")
    def change_instance(monitor_id: str,value: MaintenanceEdit,actor: User=Depends(admin),
                        db: Session=Depends(database)) -> dict:
        monitor=cfg.inference_monitors.get(monitor_id)
        if not monitor or monitor.gateway_upstream is None:
            raise HTTPException(404,"instance_route_unconfigured")
        key=(digest(cfg.oidc_issuer),"r:"+route_ref(monitor.gateway_upstream))
        row=db.get(ServiceMaintenance,key)
        version=row.version if row else 0
        if version!=value.version:
            raise HTTPException(409,"maintenance_stale")
        if not value.paused and unresolved_operations(db,cfg,monitor.service):
            raise HTTPException(409,"maintenance_operation_unresolved")
        if bool(row and row.paused)!=value.paused:
            if row is None:
                row=ServiceMaintenance(issuer_ref=key[0],service=key[1],version=0)
                db.add(row)
            row.paused=value.paused
            row.version=version+1
            row.updated_at=datetime.now(timezone.utc)
            db.add(Audit(actor_id=actor.id,user_id=actor.id,
                action="inference.instance.pause" if value.paused else "inference.instance.resume",
                after="monitor="+monitor_id,request_id=secrets.token_hex(16)))
            db.commit()
        return instance_view(db,cfg,monitor_id,monitor)

    return api


def instance_view(db,cfg,name,monitor):
    row=db.get(ServiceMaintenance,(digest(cfg.oidc_issuer),"r:"+route_ref(monitor.gateway_upstream)))
    count=monitor_leases(db,cfg,monitor)
    unknown=unknown_leases(db,cfg,monitor.service)
    is_paused=bool(row and row.paused)
    return dict(monitor_id=name,service=monitor.service,paused=is_paused,version=row.version if row else 0,
                active_sessions=count,unknown_sessions=unknown,service_paused=paused(db,cfg,monitor.service),
                state=("draining" if count or unknown else "gateway_drained") if is_paused else "accepting")

