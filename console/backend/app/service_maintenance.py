"""Persistent service-wide gateway admission control.

The access transaction lock serializes admission and maintenance changes.
Existing leases continue renewing; no forced disconnection.
"""
import asyncio
import json
import secrets
from datetime import datetime, timezone
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .access import digest
from .models import Audit, RealtimeSession, ServiceMaintenance, StageOperation, User
from .gpu_history import monitor_ref
from .protocol import NATIVE_MODELS
from .route_identity import route_ref, monitor_leases, unknown_leases, route_paused, monitor_drained
from .gateway_routing import health_status,healthy_after
from .probe_guard import probe_running,generation_passed_after
from .rolling_guard import require_no_rolling
from .inference_runtime import API_WORKER_FIELDS, PROFILES, probe, service_replicas

ROOT = "/api/admin/inference/maintenance"
Service = Literal["cascade","aura","minicpm-o"]


def paused(db, cfg, service):
    row = db.get(ServiceMaintenance,(digest(cfg.oidc_issuer),service))
    return bool(row and row.paused)


def lease_count(db,cfg,service):
    return db.scalar(select(func.count(RealtimeSession.id)).join(User,User.id==RealtimeSession.user_id)
        .where(User.issuer==cfg.oidc_issuer,RealtimeSession.model==service,
               RealtimeSession.ended_at.is_(None),
               RealtimeSession.lease_until>func.clock_timestamp()))


def operation_target_ref(cfg,name):
    # Preserve the previous identity for unmapped monitors. Include a mapped
    # endpoint so moving a control slot cannot silently reopen the old route.
    monitor=cfg.inference_monitors[name]
    parts=[monitor_ref(name,monitor),cfg.stage_controls[name].endpoint]
    if monitor.gateway_upstream is not None:
        parts.append(route_ref(monitor.gateway_upstream))
    return digest(json.dumps(parts,separators=(",",":")))


def target_matches(cfg,row):
    return (row.monitor_id in cfg.inference_monitors and row.monitor_id in cfg.stage_controls
            and row.target_ref==operation_target_ref(cfg,row.monitor_id))


def affected_services(cfg, service):
    return (service,)


def maintenance_ready(db,cfg,monitor):
    return ((all(paused(db,cfg,s) and lease_count(db,cfg,s)==0
                for s in affected_services(cfg,monitor.service)))
            or monitor_drained(db,cfg,monitor))


def maintenance_started(db,cfg,monitor):
    return (all(paused(db,cfg,s) for s in affected_services(cfg,monitor.service))
            or route_paused(db,cfg,monitor.gateway_upstream))


def unresolved_operations(db,cfg,service):
    # Include deleted/reconfigured monitor IDs conservatively: an old unknown
    # operation must not be silently ignored just because config changed.
    monitors=cfg.inference_monitors
    rows=db.scalars(select(StageOperation).where(
        StageOperation.issuer_ref==digest(cfg.oidc_issuer),
        StageOperation.state.in_(("submitting","running","unknown","restart_returned"))))
    return any(not target_matches(cfg,row) or monitors[row.monitor_id].service in affected_services(cfg,service) for row in rows)


def require_pool_recovery(db,cfg,name,monitor,paused_at):
    # Restrict this automatic requirement to explicitly enabled route pools.
    # A normal pause/resume without a restart does not require generation.
    if (monitor.service not in cfg.gateway_route_pools
            or monitor.gateway_upstream not in cfg.upstreams_for(monitor.service)
            or name not in cfg.stage_controls):
        return
    changed=db.scalar(select(func.max(StageOperation.updated_at)).where(
        StageOperation.issuer_ref==digest(cfg.oidc_issuer),StageOperation.monitor_id==name,
        StageOperation.target_ref==operation_target_ref(cfg,name),
        StageOperation.state.in_(("service_routable","manually_resolved")),
        StageOperation.updated_at>=paused_at))
    if changed is None:
        return
    if not healthy_after(db,cfg,monitor.gateway_upstream,changed):
        raise HTTPException(409,"rolling_health_required")
    if not generation_passed_after(db,cfg,name,monitor,changed):
        raise HTTPException(409,"rolling_probe_required")


def terminal_time(db,row):
    """Read the exact correlated successful Agent's UTC terminal audit time.

    This is an upper bound on the verified restart generation, not an
    archived exact new StartedAt. Older operation audits lack this field;
    the conservative legacy bound is Console's observed terminal timestamp.
    """
    records=db.scalars(select(Audit.after).where(
        Audit.actor_id==row.actor_id,Audit.user_id==row.actor_id,
        Audit.action=="inference.stage_restart.observe",
        Audit.after.contains('"id": "'+row.id+'"'))
        .order_by(Audit.id.desc()))
    for record in records:
        try:
            detail=json.loads(record)
            if (detail.get("id")!=row.id or detail.get("monitor_id")!=row.monitor_id
                    or detail.get("state")!="service_routable"):
                continue
            value=datetime.fromisoformat(detail["agent_updated_at"])
            if value.utcoffset() is not None and value>row.started_at:
                return value
        except (AttributeError,KeyError,TypeError,ValueError):
            continue
    return row.updated_at


async def require_non_pool_recovery(db,cfg,service,paused_at,monitor_id=None):
    """Recheck observed readiness after successful operations in this pause.

    The Agent's correlated terminal result already proves applied capacity
    and target registration at completion. Do not call a supplier or require
    pending future desired settings to be applied. A start later than the
    Agent's recorded terminal time (or conservative legacy Console bound) or
    changed mapping cannot inherit that evidence. This is a fresh observed
    generation window, not an exact persisted post-restart timestamp. Preserve
    the existing
    explicit audited manual recovery path and the stronger route-pool gate.
    """
    rows=db.scalars(select(StageOperation).where(
        StageOperation.issuer_ref==digest(cfg.oidc_issuer),
        StageOperation.state.in_(("service_routable","manually_resolved")),
        StageOperation.updated_at>=paused_at)
        .order_by(StageOperation.updated_at.desc(),StageOperation.id.desc()))
    latest={}
    for row in rows:
        latest.setdefault((row.monitor_id,row.target_ref,row.service),row)
    targets={}
    for row in latest.values():
        # The administrator's recorded manual verification is intentionally
        # the recovery authority for the exact uncertain operation.
        if row.state=="manually_resolved":
            continue
        if not target_matches(cfg,row):
            # An old terminal identity cannot certify a replacement instance.
            raise HTTPException(409,"maintenance_operation_target_changed")
        monitor=cfg.inference_monitors[row.monitor_id]
        if monitor.service!=service or (monitor_id is not None and row.monitor_id!=monitor_id):
            continue
        if monitor_id is None and route_paused(db,cfg,monitor.gateway_upstream):
            # This route remains paused by its independent maintenance gate.
            # Its own subsequent resume will check the operation history.
            continue
        if (monitor.service in cfg.gateway_route_pools
                and monitor.gateway_upstream in cfg.upstreams_for(service)):
            continue
        targets.setdefault(row.monitor_id,[]).append(row)
    if not targets:
        return
    # Configured private Monitor endpoints only; probe already bounds transport,
    # validates identities and age, and rejects unvalidated/stale samples.
    async with httpx.AsyncClient(timeout=2,follow_redirects=False,trust_env=False) as client:
        observed=await asyncio.gather(*(probe(name,cfg.inference_monitors[name],client)
                                       for name in targets))
    for name, observation in zip(targets,observed):
        snapshot=observation.snapshot
        if (observation.id!=name or observation.status!="ok" or snapshot is None
                or snapshot.profile!=cfg.inference_monitors[name].profile
                or snapshot.docker_status!="ok"):
            raise HTTPException(409,"maintenance_readiness_unverified")
        heads=service_replicas(snapshot,"head")
        if len(heads)!=1 or heads[0].state!="running" or heads[0].health in ("unhealthy","starting"):
            raise HTTPException(409,"maintenance_readiness_unverified")
        for row in targets[name]:
            verified_by=terminal_time(db,row)
            replicas=service_replicas(snapshot,row.service)
            if (snapshot.sampled_at<verified_by or len(replicas)!=1
                    or replicas[0].id!=row.replica or replicas[0].state!="running"
                    or replicas[0].started_at is None
                    or not row.started_at<replicas[0].started_at<=verified_by):
                raise HTTPException(409,"maintenance_readiness_unverified")
            if row.service in API_WORKER_FIELDS:
                # Worker Docker probes invoke its actual private protocol
                # check. A merely running Head is not sufficient: either its
                # actual Docker health check or fresh no-warmup Native
                # readiness must also be present.
                native=snapshot.native_readiness
                head_ready=(heads[0].health=="healthy"
                    or (native is not None and not native.warmup_pending
                        and native.sampled_at>=verified_by.timestamp()
                        and all(stage.routable==stage.attached==1 for stage in native.stages)))
                if replicas[0].health!="healthy" or not head_ready:
                    raise HTTPException(409,"maintenance_readiness_unverified")
            else:
                native=snapshot.native_readiness
                stages=PROFILES[snapshot.profile][1:]
                if row.service not in stages or native is None or native.warmup_pending:
                    raise HTTPException(409,"maintenance_readiness_unverified")
                stage=next((item for item in native.stages
                            if item.stage_id==stages.index(row.service)),None)
                if (native.sampled_at<verified_by.timestamp() or stage is None
                        or stage.mode!="coordinator" or stage.attached!=1 or stage.routable!=1):
                    raise HTTPException(409,"maintenance_readiness_unverified")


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


class InstanceMaintenanceView(BaseModel):
    monitor_id: str
    service: Service
    paused: bool
    version: int
    active_sessions: int
    unknown_sessions: int
    service_paused: bool
    route_health: Literal['not_pooled','unknown','unavailable','warming','healthy']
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
        return [view(db,cfg,service) for service in NATIVE_MODELS
                if service != "minicpm-o" or cfg.upstreams_for(service)]

    @api.patch(ROOT+"/{service}")
    async def change(service: Service,value: MaintenanceEdit,actor: User=Depends(admin),
               db: Session=Depends(database)) -> MaintenanceView:
        require_no_rolling(db,cfg)
        # current() holds lock_access for authenticated mutations.
        key=(digest(cfg.oidc_issuer),service)
        row=db.get(ServiceMaintenance,key)
        version=row.version if row else 0
        if version!=value.version:
            raise HTTPException(409,"maintenance_stale")
        if not value.paused and probe_running(db,cfg):
            raise HTTPException(409,"probe_in_progress")
        if not value.paused and unresolved_operations(db,cfg,service):
            raise HTTPException(409,"maintenance_operation_unresolved")
        if row and row.paused and not value.paused:
            for name,monitor in cfg.inference_monitors.items():
                if monitor.service==service and monitor.gateway_upstream and not route_paused(db,cfg,monitor.gateway_upstream):
                    require_pool_recovery(db,cfg,name,monitor,row.updated_at)
            await require_non_pool_recovery(db,cfg,service,row.updated_at)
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
    def instances(actor: User=Depends(admin),db: Session=Depends(database)) -> list[InstanceMaintenanceView]:
        return [instance_view(db,cfg,name,monitor) for name,monitor in sorted(cfg.inference_monitors.items())
                if monitor.gateway_upstream is not None]

    @api.patch(ROOT+"/instances/{monitor_id}")
    async def change_instance(monitor_id: str,value: MaintenanceEdit,actor: User=Depends(admin),
                        db: Session=Depends(database)) -> InstanceMaintenanceView:
        require_no_rolling(db,cfg)
        monitor=cfg.inference_monitors.get(monitor_id)
        if not monitor or monitor.gateway_upstream is None:
            raise HTTPException(404,"instance_route_unconfigured")
        key=(digest(cfg.oidc_issuer),"r:"+route_ref(monitor.gateway_upstream))
        row=db.get(ServiceMaintenance,key)
        version=row.version if row else 0
        if version!=value.version:
            raise HTTPException(409,"maintenance_stale")
        if not value.paused and probe_running(db,cfg):
            raise HTTPException(409,"probe_in_progress")
        if not value.paused and unresolved_operations(db,cfg,monitor.service):
            raise HTTPException(409,"maintenance_operation_unresolved")
        if row and row.paused and not value.paused:
            # The global gate may remain closed; in that case the global
            # resume also checks the restart history within its own window.
            require_pool_recovery(db,cfg,monitor_id,monitor,row.updated_at)
            await require_non_pool_recovery(db,cfg,monitor.service,row.updated_at,monitor_id)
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
    return InstanceMaintenanceView(monitor_id=name,service=monitor.service,paused=is_paused,version=row.version if row else 0,
                active_sessions=count,unknown_sessions=unknown,service_paused=paused(db,cfg,monitor.service),
                route_health=health_status(db,cfg,monitor.gateway_upstream),
                state=("draining" if count or unknown else "gateway_drained") if is_paused else "accepting")

