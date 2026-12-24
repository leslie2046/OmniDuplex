"""Server-side alert evaluator; unknown is not recovery."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from typing import Literal

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from .gpu_history import digest, monitor_ref
from .inference import probe_health
from .turn_latency import completed_turn_latency
from .alert_policies import default_policy, load_policies
from .alert_webhooks import enqueue
from .inference_runtime import probe
from .models import InferenceAlertState, InferenceAlertEvent, InferenceAlertHeartbeat, RealtimeSession, RealtimeResponse, User

log = logging.getLogger(__name__)
INTERVAL = 60
RETENTION = 30


@dataclass(frozen=True)
class Observation:
    key: str
    service: str
    subject: str
    rule: str
    severity: str
    bad: bool | None
    stamp: datetime


def observe(scope, service, subject, rule, severity, bad, stamp):
    return Observation(digest(service + ":" + scope + ":" + rule + ":" + (subject if rule != "gpu_memory_high" else "gpu")), service, subject, rule, severity, bad, stamp)


def monitor_observations(name, scope, view, stamp, policy=None):
    service = view.service
    policy = policy or default_policy(service)
    def item(subject, rule, severity, bad, at=stamp):
        return observe(scope, service, subject, rule, severity, bad, at)
    snap = view.snapshot
    valid = view.status == "ok" and snap is not None and -10 <= (stamp-snap.sampled_at).total_seconds() <= 120
    yield item(name, "monitor_unavailable", "warning", not valid)
    if not valid:
        return
    yield item(name, "docker_unavailable", "warning", snap.docker_status != "ok", snap.sampled_at)
    if snap.docker_status == "ok":
        for s in snap.stages:
            subject = name + ":" + s.service
            yield item(subject, "container_abnormal", "warning",
                not s.replicas or any(r.state in ("exited", "dead") or r.health == "unhealthy" for r in s.replicas), snap.sampled_at)
    native = snap.native_readiness
    if native and not native.warmup_pending and -5 <= stamp.timestamp()-native.sampled_at <= 45:
        at = datetime.fromtimestamp(native.sampled_at, timezone.utc)
        for s in native.stages:
            yield item(name + ":" + snap.stages[s.stage_id+1].service, "no_routable_replica", "critical", s.routable == 0, at)
    if snap.gpu_status == "ok":
        for g in snap.gpus:
            if g.device_ref and g.memory_total_mib and g.memory_used_mib is not None:
                # Hardware identity is part of the key; index changes do not
                # transfer state to a different device.
                yield observe(scope + ":" + g.device_ref, service, name + ":GPU " + str(g.index),
                    "gpu_memory_high", "warning", g.memory_used_mib*100 >= g.memory_total_mib*policy.gpu_percent, snap.sampled_at)


def performance_observations(db, issuer, stamp, policies=None):
    r, s = RealtimeResponse, RealtimeSession
    scope = select(s.id).join(User, User.id == s.user_id).where(User.issuer == issuer,
        s.model.in_(("cascade","aura","minicpm-o"))).subquery()
    turn = completed_turn_latency(scope)
    latencies = {model:(p95,n) for model,p95,n in db.execute(select(s.model,
        func.percentile_cont(.95).within_group(turn.c.ttfa_ms), func.count(turn.c.ttfa_ms))
        .join(turn, turn.c.session_id == s.id)
        .where(turn.c.ended_at>=stamp-timedelta(hours=24),turn.c.ended_at<stamp)
        .group_by(s.model))}
    responses = {model:(failed,total) for model,failed,total in db.execute(select(s.model,
        func.count(r.id).filter(r.status=="failed"), func.count(r.id))
        .join(s,s.id==r.session_id).join(User,User.id==s.user_id)
        .where(User.issuer==issuer,r.ended_at>=stamp-timedelta(hours=24),r.ended_at<stamp,
               r.status.in_(("completed","failed")),s.model.in_(("cascade","aura","minicpm-o")))
        .group_by(s.model))}
    for service in sorted(latencies.keys() | responses.keys()):
        p95,n = latencies.get(service,(None,0))
        failed,total = responses.get(service,(0,0))
        policy = (policies or {}).get(service) or default_policy(service)
        yield observe(service,service,service,"ttfa_high","warning",p95>=policy.ttfa_ms if n>=policy.min_samples and p95 is not None else None,stamp)
        yield observe(service,service,service,"failure_rate_high","warning",failed*100>=total*policy.failure_percent if total>=policy.min_samples else None,stamp)


def apply(db, issuer, observations, stamp, policies=None):
    """Distinct consecutive observations, serialized by caller."""
    states = {s.alert_key:s for s in db.scalars(select(InferenceAlertState).where(InferenceAlertState.issuer_ref==issuer))}
    seen = set()
    events = []
    for o in observations:
        seen.add(o.key)
        row = states.get(o.key)
        if o.bad is None:
            if row:
                row.streak=0
            continue
        if row is None:
            if not o.bad:
                continue
            row=InferenceAlertState(issuer_ref=issuer,alert_key=o.key,service=o.service,subject=o.subject,
                rule=o.rule,severity=o.severity,active=False,streak=0,
                last_observation=o.stamp-timedelta(seconds=1),last_evaluation=stamp)
            db.add(row)
            states[o.key]=row
        if o.stamp<=row.last_observation or (stamp-row.last_evaluation<timedelta(seconds=45) and row.streak!=0):
            continue
        if stamp-row.last_evaluation>timedelta(seconds=180):
            row.streak=0
        row.last_observation=o.stamp
        row.last_evaluation=stamp
        row.subject=o.subject
        if o.bad==row.active:
            row.streak=0
            continue
        row.streak+=1
        policy = (policies or {}).get(o.service) or default_policy(o.service)
        if row.streak>=policy.consecutive:
            row.active=o.bad
            row.streak=0
            event=InferenceAlertEvent(issuer_ref=issuer,alert_key=o.key,service=o.service,subject=o.subject,
                rule=o.rule,severity=o.severity,transition="firing" if o.bad else "resolved",created_at=stamp)
            db.add(event)
            events.append(event)
    for key,row in states.items():
        if key not in seen:
            row.streak=0
        # Unknown or removed observations never emit a false recovery.
        if row.last_evaluation<stamp-timedelta(days=RETENTION):
            db.delete(row)
    return events


def persist(engine,cfg,targets,stamp,health=()):
    issuer=digest(cfg.oidc_issuer)
    with Session(engine) as db,db.begin():
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(704332111)")):
            return
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        heartbeat=db.get(InferenceAlertHeartbeat,issuer)
        if heartbeat and stamp<=heartbeat.last_success:
            return
        policies=load_policies(db,issuer)
        observations=list(health)
        for name,scope,view in targets:
            config=cfg.inference_monitors.get(name)
            if config and monitor_ref(name,config)==scope:
                observations.extend(monitor_observations(name,scope,view,stamp,policies[view.service]))
        observations.extend(performance_observations(db,cfg.oidc_issuer,stamp,policies))
        events=apply(db,issuer,observations,stamp,policies)
        enqueue(db,cfg,issuer,events,stamp)
        old=select(InferenceAlertEvent.id).where(InferenceAlertEvent.issuer_ref==issuer,
            InferenceAlertEvent.created_at<stamp-timedelta(days=RETENTION)).limit(1000)
        db.execute(delete(InferenceAlertEvent).where(InferenceAlertEvent.id.in_(old)))
        # Commit alongside the events; failed or skipped evaluations never renew the heartbeat.
        if heartbeat is None:
            heartbeat=InferenceAlertHeartbeat(issuer_ref=issuer)
            db.add(heartbeat)
        heartbeat.last_success=stamp
        heartbeat.observations=len(observations)


async def collect_alerts(engine,cfg):
    targets=list(sorted(cfg.inference_monitors.items()))
    async with httpx.AsyncClient(timeout=2,follow_redirects=False,trust_env=False) as client:
        views=await asyncio.gather(*(probe(name,entry,client) for name,entry in targets))
    upstreams=[]
    for service in ("cascade","aura"):
        service_targets=cfg.upstreams_for(service)
        if len(service_targets)==1:
            upstreams.append((service,service_targets[0]))
    api_targets=cfg.api_upstreams()
    if len(api_targets)==1 and ("cascade", api_targets[0]) not in upstreams:
        upstreams.append(("cascade",api_targets[0]))
    statuses=await asyncio.gather(*(asyncio.to_thread(probe_health,target) for _,target in upstreams))
    stamp=datetime.now(timezone.utc)
    health=[observe(digest(target),service,service,"upstream_unreachable","critical",
        True if status=="unreachable" else False if status=="healthy" else None,stamp)
        for (service,target),status in zip(upstreams,statuses)]
    await asyncio.to_thread(persist,engine,cfg,
        [(name,monitor_ref(name,entry),view) for (name,entry),view in zip(targets,views)],stamp,health)


async def maintain_alerts(engine,cfg):
    while True:
        try:
            await collect_alerts(engine,cfg)
        except Exception:
            log.warning("Console inference alert evaluation failed")
        await asyncio.sleep(INTERVAL)


class AlertStateView(BaseModel):
    model_config=ConfigDict(from_attributes=True)
    alert_key: str
    service: str
    subject: str
    rule: str
    severity: str
    last_evaluation: datetime


class AlertEventView(BaseModel):
    model_config=ConfigDict(from_attributes=True)
    id: int
    alert_key: str
    service: str
    subject: str
    rule: str
    severity: str
    transition: Literal["firing","resolved"]
    created_at: datetime


class AlertEngineHealth(BaseModel):
    status: Literal["running", "stale", "unknown"]
    last_success: datetime | None
    observations: int | None
    checked_at: datetime
    stale_after_seconds: int


def engine_health(db,issuer):
    stamp=db.scalar(select(func.clock_timestamp()))
    row=db.get(InferenceAlertHeartbeat,issuer)
    age=(stamp-row.last_success).total_seconds() if row else None
    status="unknown" if age is None or age < -10 else "stale" if age > 180 else "running"
    return AlertEngineHealth(status=status,last_success=row.last_success if row else None,
        observations=row.observations if row else None,checked_at=stamp,stale_after_seconds=180)


class AlertHistory(BaseModel):
    engine: AlertEngineHealth
    active: list[AlertStateView]
    events: list[AlertEventView]


def alerts_router(cfg,database,admin):
    api=APIRouter()

    @api.get("/api/admin/inference/alerts")
    def alerts(actor: User=Depends(admin),db: Session=Depends(database)) -> AlertHistory:
        issuer=digest(actor.issuer)
        states=db.scalars(select(InferenceAlertState).where(InferenceAlertState.issuer_ref==issuer,
            InferenceAlertState.active.is_(True)).order_by(InferenceAlertState.last_evaluation.desc()).limit(500)).all()
        events=db.scalars(select(InferenceAlertEvent).where(InferenceAlertEvent.issuer_ref==issuer)
            .order_by(InferenceAlertEvent.id.desc()).limit(100)).all()
        return AlertHistory(engine=engine_health(db,issuer),
            active=[AlertStateView.model_validate(s) for s in states],
            events=[AlertEventView.model_validate(e) for e in events])
    return api

