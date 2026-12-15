"""Persistent rolling Stage restarts over an explicitly configured route pool.

A single bounded tick holds a PostgreSQL session advisory lock. Each command
intent and its job transition commit together before remote I/O. On interruption
the next worker observes the durable operation; it never replays a restart or
generation command. Failed/stopped jobs leave any owned maintenance gate closed.
"""
import asyncio
import json
import logging
import secrets
from datetime import datetime,timedelta
from typing import Literal

import httpx
from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import select,text
from sqlalchemy.orm import Session

from .access import digest,lock_access
from .gateway_routing import database_now,health_status,healthy_after,healthy_peer
from .inference_runtime import PROFILES,probe
from .models import Audit,NativeProbe,RollingJob,ServiceMaintenance,StageOperation,User
from .native_probes import ProbeRequest,run_probe,COOLDOWN_SECONDS
from .probe_guard import probe_running,generation_passed_after
from .rolling_guard import TERMINAL,active_job
from .route_identity import route_ref,route_paused,monitor_drained
from .service_maintenance import paused,operation_target_ref,unresolved_operations,require_pool_recovery
from .stage_operations import RestartRequest,submit_stage,remote,apply
from .release_control import release_ref,release_status,matches,submit_release

ROOT="/api/admin/inference/rolling-jobs"
INTERVAL=5
DRAIN_SECONDS=600
RESTART_SECONDS=1500
RELEASE_SECONDS=2400
HEALTH_SECONDS=120
PROBE_SECONDS=210
WORKER_LOCK=704332115
log=logging.getLogger(__name__)
Service=Literal["cascade-local","aura"]
RollingStage=Literal["asr","judge","llm","talker","code2wav","release"]
State=Literal["queued","draining","restarting","checking","probing","restoring","completed","failed","stopped"]


class RollingRequest(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    id:str=Field(pattern=r"^[0-9a-f]{32}$")
    service:Service
    stage:RollingStage
    confirm:Literal[True]
    expected_release_ref:str|None=Field(default=None,pattern=r"^[a-f0-9]{64}$")


class StopRequest(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    confirm:Literal[True]


class RollingView(BaseModel):
    id:str
    service:Service
    stage:RollingStage
    monitors:list[str]
    release_ref:str|None=None
    cursor:int
    state:State
    code:str|None
    stop_requested:bool
    actor_id:int
    operation_id:str|None
    probe_id:str|None
    created_at:datetime
    updated_at:datetime
    deadline:datetime


class RollingTarget(BaseModel):
    service:Service
    monitors:list[str]
    stages:list[RollingStage]
    release_image:str|None=None
    release_ref:str|None=None


def targets(cfg):
    result=[]
    for service,names in sorted(cfg.gateway_route_pools.items()):
        if len(names)<2 or any(name not in cfg.stage_controls for name in names):
            continue
        stages=[stage for stage in PROFILES[cfg.inference_monitors[names[0]].profile]
                if stage in ("asr","judge","llm","talker","code2wav")]
        image=cfg.rolling_releases.get(service)
        if image and all(cfg.stage_controls[name].allow_release for name in names):
            stages.append("release")
        else:
            image=None
        result.append(RollingTarget(service=service,monitors=names,stages=stages,
            release_image=image,release_ref=release_ref(image) if image else None))
    return result


def plan_for(cfg,service,stage=None):
    plan=[{"monitor_id":name,"target_ref":operation_target_ref(cfg,name)}
          for name in cfg.gateway_route_pools[service]]
    if stage=="release":
        ref=release_ref(cfg.rolling_releases[service])
        for entry in plan:
            entry["release_ref"]=ref
    return plan


def view(job):
    return RollingView(id=job.id,service=job.service,stage=job.stage,
        monitors=[entry["monitor_id"] for entry in job.plan],cursor=job.cursor,
        release_ref=job.plan[0].get("release_ref"),
        state=job.state,code=job.code,stop_requested=job.stop_requested,
        actor_id=job.actor_id,operation_id=job.operation_id,probe_id=job.probe_id,
        created_at=job.created_at,updated_at=job.updated_at,deadline=job.deadline)


def audit(db,job,action,*,actor_id=None,**fields):
    db.add(Audit(actor_id=actor_id if actor_id is not None else job.actor_id,user_id=job.actor_id,action="inference.rolling."+action,
        after=json.dumps(dict(id=job.id,service=job.service,stage=job.stage,cursor=job.cursor,
            operation_id=job.operation_id,probe_id=job.probe_id,**fields)),
        request_id=secrets.token_hex(16)))


def transition(db,job,state,stamp,seconds=0,code=None):
    job.state=state
    job.code=code
    job.updated_at=stamp
    job.deadline=stamp+timedelta(seconds=seconds)
    audit(db,job,"transition",state=state,code=code)


def gate(db,cfg,monitor):
    return db.get(ServiceMaintenance,(digest(cfg.oidc_issuer),"r:"+route_ref(monitor.gateway_upstream)))


def check_plan(cfg,job):
    supported=next((target for target in targets(cfg) if target.service==job.service),None)
    return bool(supported and job.stage in supported.stages and plan_for(cfg,job.service,job.stage)==job.plan)


def initial_ready(db,cfg,target):
    if paused(db,cfg,target.service) or unresolved_operations(db,cfg,target.service) or probe_running(db,cfg):
        raise HTTPException(409,"rolling_maintenance_conflict")
    for name in target.monitors:
        endpoint=cfg.inference_monitors[name].gateway_upstream
        if route_paused(db,cfg,endpoint) or health_status(db,cfg,endpoint)!="healthy":
            raise HTTPException(409,"rolling_all_healthy_required")


def rolling_router(cfg,database,admin):
    api=APIRouter()

    @api.get(ROOT+"/targets")
    def inventory(actor:User=Depends(admin))->list[RollingTarget]:
        return targets(cfg)

    @api.get(ROOT)
    def history(actor:User=Depends(admin),db:Session=Depends(database))->list[RollingView]:
        rows=db.scalars(select(RollingJob).where(RollingJob.issuer_ref==digest(actor.issuer))
            .order_by(RollingJob.created_at.desc()).limit(100))
        return [view(job) for job in rows]

    @api.post(ROOT,status_code=202)
    def submit(value:RollingRequest,actor:User=Depends(admin),db:Session=Depends(database))->RollingView:
        key=(digest(actor.issuer),value.id)
        job=db.get(RollingJob,key)
        if job:
            if (job.actor_id,job.service,job.stage,job.plan[0].get("release_ref"))!=(actor.id,value.service,value.stage,value.expected_release_ref):
                raise HTTPException(409,"idempotency_conflict")
            return view(job)
        if active_job(db,cfg):
            raise HTTPException(409,"rolling_in_progress")
        target=next((target for target in targets(cfg) if target.service==value.service),None)
        if not target or value.stage not in target.stages:
            raise HTTPException(409,"rolling_not_configured")
        initial_ready(db,cfg,target)
        if value.stage=="release":
            if value.expected_release_ref!=target.release_ref:
                raise HTTPException(409,"release_identity_changed")
            # Remote preflight belongs to the worker; never hold the gateway
            # access lock across network calls in the submission transaction.
        elif value.expected_release_ref is not None:
            raise HTTPException(422,"invalid_release")
        stamp=database_now(db)
        job=RollingJob(issuer_ref=key[0],id=key[1],actor_id=actor.id,service=value.service,
            stage=value.stage,plan=plan_for(cfg,value.service,value.stage),cursor=0,state="queued",
            stop_requested=False,created_at=stamp,updated_at=stamp,deadline=stamp+timedelta(seconds=HEALTH_SECONDS))
        db.add(job)
        audit(db,job,"request",monitors=target.monitors,release_ref=value.expected_release_ref)
        db.commit()
        return view(job)

    @api.post(ROOT+"/{job_id}/stop")
    def stop(job_id:str,value:StopRequest,actor:User=Depends(admin),db:Session=Depends(database))->RollingView:
        job=db.get(RollingJob,(digest(actor.issuer),job_id))
        if not job:
            raise HTTPException(404,"rolling_not_found")
        if job.state not in TERMINAL and not job.stop_requested:
            job.stop_requested=True
            audit(db,job,"stop_requested",actor_id=actor.id)
            db.commit()
        return view(job)

    return api


def job_key(job):
    return (job.id,job.state,job.cursor,job.updated_at)


async def collect_inputs(engine,cfg):
    """Collect bounded remote observations without holding the access lock.

    The per-worker advisory lock serializes ticks. All gate, identity, actor,
    stop and lease checks are repeated after acquiring the transaction lock.
    """
    names=[]
    target=None
    with Session(engine) as db:
        job=active_job(db,cfg)
        if not job:
            return None,{}
        key=job_key(job)
        if job.stop_requested or not check_plan(cfg,job) or database_now(db)>=job.deadline:
            return key,{}
        name=job.plan[job.cursor]["monitor_id"]
        monitor=cfg.inference_monitors[name]
        endpoint=monitor.gateway_upstream
        if job.state=="queued" and job.stage=="release":
            names=list(cfg.gateway_route_pools[job.service])
        elif job.state=="draining":
            if (monitor_drained(db,cfg,monitor) and healthy_peer(db,cfg,job.service,endpoint)
                    and health_status(db,cfg,endpoint)=="healthy"):
                target=(name,monitor,job.stage=="release")
        elif job.stage=="release" and job.state in ("checking","restoring"):
            operation=db.get(StageOperation,(job.issuer_ref,job.operation_id))
            if operation and operation.state=="service_routable" and healthy_after(db,cfg,endpoint,operation.updated_at):
                target=(name,monitor,True)
    if names:
        statuses=await asyncio.gather(*(release_status(cfg.stage_controls[n]) for n in names))
        return key,{"preflight":list(zip(names,statuses))}
    if target:
        name,monitor,is_release=target
        async with httpx.AsyncClient(timeout=2,follow_redirects=False,trust_env=False) as client:
            if is_release:
                observed,status=await asyncio.gather(probe(name,monitor,client),release_status(cfg.stage_controls[name]))
                return key,{"observed":observed,"status":status}
            return key,{"observed":await probe(name,monitor,client)}
    return key,{}


def release_verified(cfg,job,name,operation,observations):
    status=observations.get("status")
    observed=observations.get("observed")
    if not matches(cfg,name,status,job.plan[job.cursor]["release_ref"]) or not status.installed:
        return False
    snap=observed.snapshot if observed and observed.status=="ok" else None
    head=next((stage for stage in snap.stages if stage.service=="head"),None) if snap else None
    return bool(head and len(head.replicas)==1 and head.replicas[0].state=="running"
        and head.replicas[0].id==status.replica and head.replicas[0].started_at==status.started_at
        and status.replica!=operation.replica and status.started_at>operation.started_at)


async def step(engine,cfg):
    # All writes to gates/intent are serialized with normal gateway admission.
    # The worker lock also excludes other job ticks while network I/O is pending.
    key,observations=await collect_inputs(engine,cfg)
    if key is None:
        return
    with Session(engine,expire_on_commit=False) as db:
        lock_access(db)
        job=active_job(db,cfg)
        if not job or job_key(job)!=key:
            return
        stamp=database_now(db)
        def finish(state,code=None):
            transition(db,job,state,database_now(db),code=code)
            db.commit()
        if job.stop_requested:
            finish("stopped","operator_stopped")
            return
        actor=db.get(User,job.actor_id)
        if actor is None or actor.issuer!=cfg.oidc_issuer or actor.role!="admin" or actor.status!="active":
            finish("failed","actor_inactive")
            return
        if not check_plan(cfg,job):
            finish("failed","configuration_changed")
            return
        if stamp>=job.deadline:
            finish("failed",job.state+"_timeout")
            return
        name=job.plan[job.cursor]["monitor_id"]
        monitor=cfg.inference_monitors[name]
        endpoint=monitor.gateway_upstream
        row=gate(db,cfg,monitor)
        if paused(db,cfg,job.service):
            finish("failed","service_paused")
            return
        if job.state=="queued":
            # Never adopt a manually paused gate or start with unhealthy peers.
            if unresolved_operations(db,cfg,job.service) or probe_running(db,cfg):
                finish("failed","rolling_maintenance_conflict")
                return
            if row and row.paused:
                finish("failed","gate_already_paused")
                return
            if any(route_paused(db,cfg,cfg.inference_monitors[n].gateway_upstream)
                   or health_status(db,cfg,cfg.inference_monitors[n].gateway_upstream)!="healthy"
                   for n in cfg.gateway_route_pools[job.service]):
                return
            if job.stage=="release":
                preflight=observations.get("preflight")
                if preflight is None:
                    return
                expected=job.plan[job.cursor]["release_ref"]
                if not all(matches(cfg,n,status,expected) for n,status in preflight):
                    finish("failed","release_not_prepared")
                    return
            if row is None:
                row=ServiceMaintenance(issuer_ref=job.issuer_ref,service="r:"+route_ref(endpoint),version=0)
                db.add(row)
            row.paused=True
            row.version+=1
            row.updated_at=stamp
            job.gate_version=row.version
            transition(db,job,"draining",stamp,DRAIN_SECONDS)
            db.commit()
            return
        if not row or not row.paused or row.version!=job.gate_version:
            finish("failed","gate_changed")
            return
        if job.state=="draining":
            if not healthy_peer(db,cfg,job.service,endpoint):
                finish("failed","rolling_peer_required")
                return
            if not monitor_drained(db,cfg,monitor):
                return
            if health_status(db,cfg,endpoint)!="healthy":
                return
            # Fresh target generation collected before taking the access lock.
            if "observed" not in observations:
                return
            observed=observations["observed"]
            snap=observed.snapshot
            target_stage="head" if job.stage=="release" else job.stage
            stage=next((s for s in snap.stages if s.service==target_stage),None) if snap else None
            if (observed.status!="ok" or not stage or len(stage.replicas)!=1
                    or stage.replicas[0].state!="running" or stage.replicas[0].started_at is None):
                finish("failed","stale_target")
                return
            replica=stage.replicas[0]
            job.operation_id=secrets.token_hex(16)
            transition(db,job,"restarting",database_now(db),RELEASE_SECONDS if job.stage=="release" else RESTART_SECONDS)
            # The child helper commits both intents in the same transaction.
            try:
                if job.stage=="release":
                    await submit_release(cfg,db,actor,job,name,replica,observations.get("status"),remote)
                else:
                    value=RestartRequest(id=job.operation_id,monitor_id=name,service=job.stage,
                        replica=replica.id,started_at=replica.started_at.isoformat(),confirm=True)
                    await submit_stage(cfg,db,actor,value,rolling=True,observed=observed)
            except HTTPException as exc:
                db.rollback()
                lock_access(db)
                finish("failed",str(exc.detail) if isinstance(exc.detail,str) else "restart_rejected")
            return
        if job.state=="restarting":
            operation=db.get(StageOperation,(job.issuer_ref,job.operation_id))
            if not operation:
                finish("failed","restart_intent_missing")
                return
            if operation.state=="service_routable":
                transition(db,job,"checking",stamp,HEALTH_SECONDS)
                db.commit()
            elif operation.state in ("rejected","restart_returned","manually_resolved"):
                finish("failed","restart_"+operation.state)
            elif operation.state in ("running","submitting","unknown"):
                # Poll existing ID; never issue POST again. Do not hold the
                # access lock over this read-only Agent request.
                db.commit()
                result=await remote(cfg.stage_controls[name],"GET","/operations/"+operation.id)
                apply(db,operation,result)
            else:
                finish("failed","restart_unknown")
            return
        operation=db.get(StageOperation,(job.issuer_ref,job.operation_id))
        if not operation or operation.state!="service_routable":
            finish("failed","restart_not_verified")
            return
        if not monitor_drained(db,cfg,monitor):
            finish("failed","drain_lost")
            return
        if job.state=="checking":
            if not healthy_after(db,cfg,endpoint,operation.updated_at):
                return
            if job.stage=="release":
                if "observed" not in observations:
                    return
                if not release_verified(cfg,job,name,operation,observations):
                    finish("failed","release_verification_failed")
                    return
            previous=db.get(NativeProbe,(job.issuer_ref,name))
            if previous and stamp<previous.started_at+timedelta(seconds=COOLDOWN_SECONDS):
                return
            job.probe_id=secrets.token_hex(16)
            transition(db,job,"probing",stamp,PROBE_SECONDS)
            try:
                await run_probe(cfg,db,actor,name,ProbeRequest(id=job.probe_id,mode="text_audio",confirm=True),rolling=True)
            except HTTPException as exc:
                db.rollback()
                lock_access(db)
                finish("failed",str(exc.detail) if isinstance(exc.detail,str) else "probe_rejected")
            return
        if job.state=="probing":
            sample=db.get(NativeProbe,(job.issuer_ref,name))
            if not sample or sample.id!=job.probe_id:
                finish("failed","probe_intent_missing")
                return
            if sample.state=="running":
                if stamp>=sample.deadline:
                    finish("failed","probe_interrupted")
                return
            if sample.state!="passed" or not generation_passed_after(db,cfg,name,monitor,operation.updated_at):
                finish("failed","generation_probe_failed")
                return
            transition(db,job,"restoring",stamp,HEALTH_SECONDS)
            db.commit()
            return
        if job.state=="restoring":
            if probe_running(db,cfg) or unresolved_operations(db,cfg,job.service):
                finish("failed","rolling_maintenance_conflict")
                return
            if not healthy_after(db,cfg,endpoint,operation.updated_at):
                return
            try:
                require_pool_recovery(db,cfg,name,monitor,row.updated_at)
            except HTTPException:
                finish("failed","rolling_recovery_required")
                return
            if not generation_passed_after(db,cfg,name,monitor,operation.updated_at):
                finish("failed","rolling_probe_required")
                return
            if job.stage=="release":
                if "observed" not in observations:
                    return
                sample=db.get(NativeProbe,(job.issuer_ref,name))
                if (not release_verified(cfg,job,name,operation,observations)
                        or observations["status"].started_at>sample.started_at
                        or not healthy_after(db,cfg,endpoint,operation.updated_at)):
                    finish("failed","release_verification_failed")
                    return
            row.paused=False
            row.version+=1
            row.updated_at=stamp
            audit(db,job,"instance_restored",monitor_id=name)
            job.cursor+=1
            job.gate_version=None
            if job.cursor<len(job.plan):
                job.operation_id=job.probe_id=None
            transition(db,job,"completed" if job.cursor==len(job.plan) else "queued",stamp,HEALTH_SECONDS)
            db.commit()
            return
        finish("failed","invalid_state")


def tick(engine,cfg):
    # Session lock spans a bounded tick, not a whole multi-minute rollout.
    # It is explicitly released even on cancellation/error.
    with engine.connect() as conn:
        acquired=False
        try:
            acquired=bool(conn.scalar(text("SELECT pg_try_advisory_lock(:key)"),{"key":WORKER_LOCK}))
            conn.commit()
            if acquired:
                asyncio.run(step(engine,cfg))
        finally:
            if acquired:
                try:
                    conn.rollback()
                    conn.execute(text("SELECT pg_advisory_unlock(:key)"),{"key":WORKER_LOCK})
                    conn.commit()
                except Exception:
                    conn.invalidate()


async def maintain_rolling(engine,cfg):
    while True:
        try:
            await asyncio.to_thread(tick,engine,cfg)
        except Exception:
            # A committed command intent is never replayed on another tick.
            log.warning("Console rolling job tick failed")
        await asyncio.sleep(INTERVAL)
