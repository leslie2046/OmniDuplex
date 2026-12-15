"""Console control plane. Never send a restart twice or expose Agent credentials."""
import asyncio
import json
import secrets
from datetime import datetime, timezone, timedelta
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from .gpu_history import digest
from .inference_runtime import probe, known_service, service_replicas
from .models import Audit, StageOperation, User
from .probe_guard import probe_running
from .rolling_guard import require_no_rolling
from .gateway_routing import healthy_peer
from .service_maintenance import (paused, lease_count, unresolved_operations, maintenance_ready,
                                  maintenance_started, operation_target_ref, target_matches)

ROOT="/api/admin/inference/stage-operations"
Stage = Literal["asr","judge","llm","talker","code2wav","asr-api"]
OperationStage = Literal["asr","judge","llm","talker","code2wav","asr-api","release"]
State = Literal["submitting","running","rejected","unknown","restart_returned","service_routable","manually_resolved"]
TERMINAL={"rejected","restart_returned","service_routable","manually_resolved"}


class RestartRequest(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    id: str=Field(pattern=r"^[0-9a-f]{32}$")
    monitor_id: str=Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    service: Stage
    replica: str=Field(pattern=r"^[0-9a-f]{12}$")
    started_at: str=Field(min_length=1,max_length=64)
    confirm: Literal[True]


class RecoveryRequest(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    confirm: Literal[True]
    expected_updated_at: datetime
    reason: Literal["agent_stopped_and_host_verified","operation_finished_and_host_verified"]

    @field_validator("expected_updated_at",mode="before")
    @classmethod
    def parse_timestamp(cls,value):
        if not isinstance(value,str) or not 1<=len(value)<=64:
            raise ValueError("Expected ISO datetime string")
        stamp=datetime.fromisoformat(value.replace("Z","+00:00"))
        if stamp.utcoffset() is None:
            raise ValueError("Expected timezone-aware datetime")
        return stamp


class OperationView(BaseModel):
    id: str
    monitor_id: str
    actor_id: int
    service: OperationStage
    replica: str
    started_at: datetime
    state: State
    code: str | None
    created_at: datetime
    updated_at: datetime
    readiness_verified: bool


class AgentResult(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    id: str
    service: OperationStage
    replica: str
    state: Literal["running","rejected","unknown","restart_returned","service_routable"]
    code: str | None=Field(max_length=64,pattern=r"^[a-z0-9_]+$")
    created_at: datetime
    updated_at: datetime
    readiness_verified: bool


def now():
    return datetime.now(timezone.utc)


def target_ref(cfg,name):
    return operation_target_ref(cfg,name)


def view(row):
    return OperationView(id=row.id,monitor_id=row.monitor_id,actor_id=row.actor_id,
        service=row.service,replica=row.replica,started_at=row.started_at,state=row.state,
        code=row.code,created_at=row.created_at,updated_at=row.updated_at,
        readiness_verified=row.state=="service_routable")


async def remote(connection,method,path,body=None):
    try:
        async with asyncio.timeout(5):
            async with httpx.AsyncClient(timeout=4,follow_redirects=False,trust_env=False) as client:
                async with client.stream(method,connection.endpoint+path,json=body,
                    headers={"Authorization":"Bearer "+connection.token.get_secret_value(),
                             "Accept-Encoding":"identity","Accept":"application/json"}) as response:
                    if response.status_code not in (200,202):
                        # Even a gateway error cannot establish nonexecution.
                        return None
                    if response.headers.get("Content-Encoding","identity").lower()!="identity":
                        return None
                    raw=bytearray()
                    async for chunk in response.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw)>8192:
                            return None
                    return AgentResult.model_validate_json(raw)
    except (httpx.HTTPError,TimeoutError,ValidationError,ValueError,RecursionError):
        return None


def apply(db,row,result):
    # Reload under lock: concurrent polling cannot overwrite a terminal state.
    row=db.scalar(select(StageOperation).where(StageOperation.issuer_ref==row.issuer_ref,
        StageOperation.id==row.id).with_for_update().execution_options(populate_existing=True))
    if row.state in TERMINAL:
        db.commit()
        return view(row)
    if (result is None or result.id!=row.id or result.service!=row.service
            or result.replica!=row.replica
            or result.readiness_verified!=(result.state=="service_routable")):
        state,code="unknown","agent_result_unavailable"
    else:
        state,code=result.state,result.code
    if row.state=="running" and state=="unknown" and result is None:
        # A failed read is not evidence that a previously running task stopped.
        db.commit()
        return view(row)
    if (row.state,row.code)!=(state,code):
        row.state,row.code,row.updated_at=state,code,now()
        db.add(Audit(actor_id=row.actor_id,user_id=row.actor_id,
            action="inference.stage_restart.observe",after=json.dumps({"id":row.id,"state":state,"code":code}),
            request_id=secrets.token_hex(16)))
    db.commit()
    return view(row)


async def submit_stage(cfg,db,actor,value,*,rolling=False,observed=None):
    issuer=digest(actor.issuer)
    try:
        started=datetime.fromisoformat(value.started_at.replace("Z","+00:00"))
        if started.utcoffset() is None:
            raise ValueError()
    except ValueError:
        raise HTTPException(422,"invalid_generation") from None
    old=db.get(StageOperation,(issuer,value.id))
    if old:
        if (old.actor_id,old.monitor_id,old.service,old.replica,old.started_at)!=(actor.id,value.monitor_id,value.service,value.replica,started):
            raise HTTPException(409,"idempotency_conflict")
        return view(old)
    if not rolling:
        require_no_rolling(db,cfg)
    connection=cfg.stage_controls.get(value.monitor_id)
    monitor=cfg.inference_monitors.get(value.monitor_id)
    if not connection or not monitor or not known_service(monitor.profile, value.service):
        raise HTTPException(409,"control_not_configured")
    # Same transaction lock as admission and maintenance changes. Check
    # before sending any command; the paused gate remains closed while
    # a durable operation is unresolved.
    if not maintenance_started(db,cfg,monitor):
        raise HTTPException(409,"maintenance_required")
    if not maintenance_ready(db,cfg,monitor):
        raise HTTPException(409,"maintenance_draining")
    if probe_running(db,cfg):
        raise HTTPException(409,"probe_in_progress")
    if (monitor.service in cfg.gateway_route_pools and not paused(db,cfg,monitor.service)
            and not healthy_peer(db,cfg,monitor.service,monitor.gateway_upstream)):
        raise HTTPException(409,"rolling_peer_required")
    if unresolved_operations(db,cfg,monitor.service):
        raise HTTPException(409,"maintenance_operation_unresolved")
    # Admin mutations are serialized by current() until the intent commits.
    # Unknown outcomes are deliberately not replayed; the Agent also
    # serializes execution and checks the target generation.
    pending=db.scalar(select(StageOperation.id).where(StageOperation.issuer_ref==issuer,
        StageOperation.monitor_id==value.monitor_id,
        StageOperation.state.in_(("submitting","running"))).limit(1))
    if pending:
        raise HTTPException(409,"operation_in_progress")
    # Fresh inventory, never trust the browser's claimed container generation.
    if observed is None:
        async with httpx.AsyncClient(timeout=2,follow_redirects=False,trust_env=False) as client:
            observed=await probe(value.monitor_id,monitor,client)
    snap=observed.snapshot
    replicas = service_replicas(snap, value.service)
    if (observed.status!="ok" or len(replicas)!=1
            or replicas[0].id!=value.replica or replicas[0].started_at!=started
            or replicas[0].state!="running"
            or (value.service == "asr-api" and replicas[0].health != "healthy")):
        raise HTTPException(409,"stale_target")
    # current() holds the access advisory lock until this commit.
    row=StageOperation(issuer_ref=issuer,id=value.id,actor_id=actor.id,monitor_id=value.monitor_id,
        target_ref=target_ref(cfg,value.monitor_id),service=value.service,replica=value.replica,
        started_at=started,state="submitting",code=None,created_at=now(),updated_at=now())
    db.add(row)
    db.add(Audit(actor_id=actor.id,user_id=actor.id,action="inference.stage_restart.request",
        after=json.dumps({"id":value.id,"monitor_id":value.monitor_id,"service":value.service,"replica":value.replica}),
        request_id=secrets.token_hex(16)))
    db.commit()
    result=await remote(connection,"POST","/restart",value.model_dump(exclude={"monitor_id"}))
    return apply(db,row,result)



def stage_router(cfg,database,admin):
    api=APIRouter()

    @api.get(ROOT+"/targets")
    def targets(actor: User=Depends(admin)) -> list[str]:
        return sorted(cfg.stage_controls)

    @api.get(ROOT)
    def history(actor: User=Depends(admin),db: Session=Depends(database)) -> list[OperationView]:
        rows=db.scalars(select(StageOperation).where(StageOperation.issuer_ref==digest(actor.issuer))
            .order_by(StageOperation.created_at.desc()).limit(100))
        return [view(row) for row in rows]

    @api.post(ROOT,status_code=202)
    async def submit(value: RestartRequest,actor: User=Depends(admin),db: Session=Depends(database)) -> OperationView:
        return await submit_stage(cfg,db,actor,value)

    @api.post(ROOT+"/{operation_id}/resolve")
    def resolve_operation(operation_id: str,value: RecoveryRequest,actor: User=Depends(admin),
                          db: Session=Depends(database)) -> OperationView:
        require_no_rolling(db,cfg)
        # Emergency manual recovery is explicitly not proof of model readiness.
        # Require the operator to establish that the Agent cannot still execute
        # the command, and to inspect the host outside this API.
        row=db.scalar(select(StageOperation).where(StageOperation.issuer_ref==digest(actor.issuer),
            StageOperation.id==operation_id).with_for_update().execution_options(populate_existing=True))
        if not row:
            raise HTTPException(404,"operation_not_found")
        if row.state=="manually_resolved":
            return view(row)
        if row.updated_at!=value.expected_updated_at:
            raise HTTPException(409,"operation_stale")
        if row.state not in ("unknown","restart_returned","running","submitting"):
            raise HTTPException(409,"operation_not_recoverable")
        # A live remote operation may still be running through its 20-minute
        # registration deadline. Never let a newly submitted intent be cleared.
        if row.updated_at>now()-timedelta(minutes=40 if row.service=='release' else 25):
            raise HTTPException(409,"recovery_cooldown")
        monitor=cfg.inference_monitors.get(row.monitor_id)
        if monitor is None or not target_matches(cfg,row):
            # Removed/repointed targets may affect any service.
            from .protocol import NATIVE_MODELS
            ready=all(paused(db,cfg,s) and lease_count(db,cfg,s)==0 for s in NATIVE_MODELS)
        else:
            ready=maintenance_ready(db,cfg,monitor)
        if not ready:
            raise HTTPException(409,"maintenance_required")
        previous=row.state
        row.state="manually_resolved"
        row.code=value.reason
        row.updated_at=now()
        db.add(Audit(actor_id=actor.id,user_id=actor.id,action="inference.stage_restart.resolve",
            before=previous,after=json.dumps({"id":row.id,"monitor_id":row.monitor_id,"reason":value.reason}),
            request_id=secrets.token_hex(16)))
        db.commit()
        return view(row)

    @api.get(ROOT+"/{operation_id}")
    async def status(operation_id: str,actor: User=Depends(admin),db: Session=Depends(database)) -> OperationView:
        row=db.get(StageOperation,(digest(actor.issuer),operation_id))
        if not row:
            raise HTTPException(404,"operation_not_found")
        if row.state in TERMINAL:
            return view(row)
        connection=cfg.stage_controls.get(row.monitor_id)
        if not connection or row.monitor_id not in cfg.inference_monitors or target_ref(cfg,row.monitor_id)!=row.target_ref:
            return apply(db,row,None)
        result=await remote(connection,"GET","/operations/"+row.id)
        return apply(db,row,result)

    return api
