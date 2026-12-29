"""Console control plane. Never send a restart twice or expose Agent credentials."""
import asyncio
import json
import secrets
from datetime import datetime, timezone, timedelta
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .gpu_history import digest
from .inference_runtime import API_WORKER_FIELDS, probe, known_service, service_replicas
from .models import Audit, StageOperation, User
from .probe_guard import probe_running
from .rolling_guard import active_job, require_no_rolling
from .gateway_routing import healthy_peer
from .service_maintenance import (paused, lease_count, unresolved_operations, maintenance_ready,
                                  maintenance_started, operation_target_ref, target_matches)

ROOT="/api/admin/inference/stage-operations"
Stage = Literal["asr","judge","llm","talker","code2wav","asr-api","llm-api","tts-api"]
OperationStage = Literal["asr","judge","llm","talker","code2wav","asr-api","llm-api","tts-api","release"]
State = Literal["submitting","running","rejected","unknown","restart_returned","service_routable","manually_resolved"]
TERMINAL={"rejected","restart_returned","service_routable","manually_resolved"}
UNRESOLVED=("submitting","running","unknown","restart_returned")
PAGE_SIZE=10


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


class OperationPage(BaseModel):
    items: list[OperationView]
    total: int
    page: int
    page_size: Literal[10] = PAGE_SIZE


class ActiveOperations(BaseModel):
    items: list[OperationView]
    # A different target can proceed only when this shared exclusion is clear.
    blocked: bool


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
    agent_updated_at=None
    if state=="service_routable":
        # A trusted terminal observation is bounded by the Agent host's clock,
        # also used by Docker StartedAt. Preserve that time in the existing
        # audit record without changing the operation's Console time semantics.
        if (result.updated_at.utcoffset() is None or result.created_at.utcoffset() is None
                or result.updated_at<result.created_at or result.updated_at<=row.started_at):
            state,code="unknown","agent_result_unavailable"
        else:
            agent_updated_at=result.updated_at.astimezone(timezone.utc).isoformat()
    if row.state=="running" and state=="unknown" and result is None:
        # A failed read is not evidence that a previously running task stopped.
        db.commit()
        return view(row)
    if (row.state,row.code)!=(state,code):
        row.state,row.code,row.updated_at=state,code,now()
        detail={"id":row.id,"monitor_id":row.monitor_id,"state":state,"code":code}
        if agent_updated_at is not None:
            detail["agent_updated_at"]=agent_updated_at
        db.add(Audit(actor_id=row.actor_id,user_id=row.actor_id,
            action="inference.stage_restart.observe",after=json.dumps(detail),
            request_id=secrets.token_hex(16)))
    db.commit()
    return view(row)


def restart_supported(monitor, service):
    # Only this restart API gains the new workers; the read-only Stage log
    # allowlist remains independent. API workers are distinct containers,
    # never model forwarding stages inside a Native Head.
    if monitor.profile == "e2e":
        return False  # Whole-model native deployment, not a separately restartable Stage.
    if service in API_WORKER_FIELDS:
        return monitor.profile == "cascade_judge_9b" and monitor.service == "cascade"
    return service != "head" and known_service(monitor.profile, service)


def pending_operations(db, cfg):
    return list(db.scalars(select(StageOperation).where(
        StageOperation.issuer_ref==digest(cfg.oidc_issuer),
        StageOperation.state.in_(UNRESOLVED))))


def control_origin(connection):
    endpoint=urlsplit(connection.endpoint)
    return (endpoint.scheme.lower(),endpoint.hostname,endpoint.port or (443 if endpoint.scheme=="https" else 80))


async def control_capabilities(connection, profile):
    """Read only advertised operations on the matching authenticated Agent."""
    try:
        async with asyncio.timeout(4):
            async with httpx.AsyncClient(timeout=3,follow_redirects=False,trust_env=False) as client:
                async with client.stream("GET",connection.endpoint+"/health",
                    headers={"Authorization":"Bearer "+connection.token.get_secret_value(),
                             "Accept-Encoding":"identity","Accept":"application/json"}) as response:
                    if (response.status_code!=200
                            or response.headers.get("Content-Encoding","identity").lower()!="identity"):
                        return None
                    raw=bytearray()
                    async for chunk in response.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw)>2048:
                            return None
                    data=json.loads(raw)
                    if (not isinstance(data,dict) or type(data.get("version")) is not int
                            or data["version"]!=1 or data.get("profile")!=profile):
                        return None
                    return data
    except (httpx.HTTPError,TimeoutError,ValueError,RecursionError):
        return None


async def require_control_upgrade(cfg, monitor_id, service, pending):
    monitor=cfg.inference_monitors[monitor_id]
    target=cfg.stage_controls[monitor_id]
    peer_ids=set()
    for row in pending:
        if row.state not in ("submitting","running") or not target_matches(cfg,row):
            continue
        peer=cfg.inference_monitors[row.monitor_id]
        peer_control=cfg.stage_controls[row.monitor_id]
        if (peer.service==monitor.service or control_origin(peer_control)==control_origin(target)):
            peer_ids.add(row.monitor_id)
    needs_worker=service in ("llm-api","tts-api")
    if not peer_ids and not needs_worker:
        # Legacy first Native/ASR operation is still supported.
        return
    requests={monitor_id,*peer_ids}
    names=sorted(requests)
    observed=await asyncio.gather(*(control_capabilities(cfg.stage_controls[name],
                         cfg.inference_monitors[name].profile) for name in names))
    for name,features in zip(names,observed):
        if (features is None or (peer_ids and features.get("parallel_restart") is not True)
                or (name==monitor_id and needs_worker and features.get("api_worker_restart") is not True)):
            # No intent/POST is sent to an Agent whose current capability is
            # unknown or from the older global exclusive-lock rollout.
            raise HTTPException(409,"control_upgrade_required")


def restart_block_reason(db, cfg, monitor_id, *, service=None, replica=None, rows=None):
    """Allow only known, drained, distinct targets; unresolved ambiguity wins.

    Called under current()'s access lock before committing a new intent.
    Existing service/instance resume, release and probe guards still use
    unresolved_operations unchanged. No new commands while any affected
    remote outcome is uncertain or a deployment identity changed.
    """
    monitor=cfg.inference_monitors.get(monitor_id)
    if monitor is None or monitor_id not in cfg.stage_controls:
        return "control_not_configured"
    pending=pending_operations(db,cfg) if rows is None else rows
    for row in pending:
        # Deleted/repointed control identities cannot be assigned safely.
        if not target_matches(cfg,row) or row.service=="release":
            return "maintenance_operation_unresolved"
        peer=cfg.inference_monitors[row.monitor_id]
        if peer.service!=monitor.service:
            # Distinct services are isolated unless the observed container
            # or endpoint itself indicates an unsafe alias.
            if ((peer.gateway_upstream is not None and peer.gateway_upstream==monitor.gateway_upstream)
                    or peer.endpoint==monitor.endpoint
                    or cfg.stage_controls[row.monitor_id].endpoint==cfg.stage_controls[monitor_id].endpoint
                    or (control_origin(cfg.stage_controls[row.monitor_id])==control_origin(cfg.stage_controls[monitor_id])
                        and (row.state not in ("submitting","running") or not restart_supported(peer,row.service)))
                    or (replica is not None and row.replica==replica)):
                return "maintenance_operation_unresolved"
            continue
        if row.state not in ("submitting","running") or not restart_supported(peer,row.service):
            return "maintenance_operation_unresolved"
        if row.monitor_id==monitor_id:
            if service is not None and row.service==service:
                return "operation_in_progress"
        elif (peer.gateway_upstream is None or monitor.gateway_upstream is None
                or peer.gateway_upstream==monitor.gateway_upstream
                or peer.endpoint==monitor.endpoint
                or cfg.stage_controls[row.monitor_id].endpoint==cfg.stage_controls[monitor_id].endpoint):
            # Unmapped/aliased instances are not proof of distinct hosts.
            return "maintenance_operation_unresolved"
        if replica is not None and row.replica==replica:
            return "operation_in_progress"
        if not maintenance_ready(db,cfg,peer):
            return "maintenance_operation_unresolved"
    return None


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
    if not connection or not monitor or not restart_supported(monitor, value.service):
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
    # Rolling releases remain exclusive. Standalone operator restarts can
    # be concurrent, but only on distinct targets in a proved drained scope.
    if rolling and unresolved_operations(db,cfg,monitor.service):
        raise HTTPException(409,"maintenance_operation_unresolved")
    pending=pending_operations(db,cfg)
    reason=restart_block_reason(db,cfg,value.monitor_id,service=value.service,replica=value.replica,rows=pending)
    if reason:
        raise HTTPException(409,reason)
    # Fresh inventory, never trust the browser's claimed container generation.
    if observed is None:
        async with httpx.AsyncClient(timeout=2,follow_redirects=False,trust_env=False) as client:
            observed=await probe(value.monitor_id,monitor,client)
    snap=observed.snapshot
    replicas = service_replicas(snap, value.service)
    if (observed.status!="ok" or len(replicas)!=1
            or replicas[0].id!=value.replica or replicas[0].started_at!=started
            or replicas[0].state!="running"
            or (value.service in API_WORKER_FIELDS and replicas[0].health != "healthy")):
        raise HTTPException(409,"stale_target")
    await require_control_upgrade(cfg,value.monitor_id,value.service,pending)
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

    @api.get(ROOT+"/page")
    def history_page(monitor_id: str=Query(pattern=r"^[A-Za-z0-9_-]{1,64}$"),
                     page: int=Query(default=1,ge=1,le=2147483647),
                     actor: User=Depends(admin), db: Session=Depends(database)) -> OperationPage:
        # Count and page on the server, within the actor's identity domain
        # and selected instance. Equal timestamps sort by unique operation ID.
        scope=(StageOperation.issuer_ref==digest(actor.issuer),StageOperation.monitor_id==monitor_id)
        total=db.scalar(select(func.count()).select_from(StageOperation).where(*scope)) or 0
        page=min(page,max(1,(total+PAGE_SIZE-1)//PAGE_SIZE))
        rows=db.scalars(select(StageOperation).where(*scope)
            .order_by(StageOperation.created_at.desc(),StageOperation.id.desc())
            .offset((page-1)*PAGE_SIZE).limit(PAGE_SIZE))
        return OperationPage(items=[view(row) for row in rows],total=total,page=page)

    @api.get(ROOT+"/active")
    def active(monitor_id: str=Query(pattern=r"^[A-Za-z0-9_-]{1,64}$"),
               actor: User=Depends(admin),db: Session=Depends(database)) -> ActiveOperations:
        # Never infer a lock or a restart state from the current history page.
        rows=pending_operations(db,cfg)
        scoped=[row for row in rows if row.monitor_id==monitor_id]
        scoped.sort(key=lambda row:(row.created_at,row.id),reverse=True)
        blocked=bool(restart_block_reason(db,cfg,monitor_id,rows=rows)
                     or active_job(db,cfg) is not None or probe_running(db,cfg))
        return ActiveOperations(items=[view(row) for row in scoped],blocked=blocked)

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
        # One Agent process can control several project paths (or be reachable
        # through multiple configured origins). For a manual stop-the-Agent
        # recovery we cannot prove physical ownership by endpoint URL, so
        # conservatively wait for *all* issuer peer commands to finish. A
        # finished-command verification need only exclude same-instance or
        # ambiguous peer identities.
        if any(peer.id!=row.id and peer.state in ("running","submitting")
                and (value.reason=="agent_stopped_and_host_verified"
                     or peer.monitor_id==row.monitor_id
                     or not target_matches(cfg,row) or not target_matches(cfg,peer))
                for peer in pending_operations(db,cfg)):
            raise HTTPException(409,"operation_in_progress")
        if monitor is None or not target_matches(cfg,row):
            # Removed/repointed targets may affect any service.
            from .protocol import NATIVE_MODELS
            ready=all(paused(db,cfg,s) and lease_count(db,cfg,s)==0 for s in NATIVE_MODELS
                      if s != "minicpm-o" or cfg.upstreams_for(s))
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
