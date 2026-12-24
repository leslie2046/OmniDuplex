"""Scoped, bounded, physical-host resource sampling via authenticated Node Agents."""
import asyncio
from datetime import datetime, timedelta, timezone
import logging
import json
import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, model_validator, BaseModel
from sqlalchemy import delete, func, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from .gpu_history import digest, monitor_ref, minute, RETENTION_DAYS, MAX_AGE
from .inference_runtime import StrictModel
from .models import HostResourceSample, HostMonitorBinding, User

log = logging.getLogger(__name__)


class HostSample(StrictModel):
    version: int = Field(ge=1,le=1)
    host_ref: str = Field(pattern=r"^[0-9a-f]{64}$")
    sampled_at: datetime
    cpu_percent: float | None = Field(ge=0,le=100)
    cpu_threads: int | None = Field(ge=1,le=100000)
    cpu_cores: int | None = Field(ge=1,le=100000)
    memory_total_bytes: int | None = Field(ge=1,le=2**53-1)
    memory_used_bytes: int | None = Field(ge=0,le=2**53-1)
    storage_total_bytes: int | None = Field(ge=1,le=2**53-1)
    storage_used_bytes: int | None = Field(ge=0,le=2**53-1)

    @model_validator(mode="after")
    def coherent(self):
        if self.sampled_at.utcoffset() is None:
            raise ValueError("Missing timestamp timezone")
        if self.cpu_cores is not None and (self.cpu_threads is None or self.cpu_cores>self.cpu_threads):
            raise ValueError("Invalid core count")
        for total,used in ((self.memory_total_bytes,self.memory_used_bytes),(self.storage_total_bytes,self.storage_used_bytes)):
            if (total is None)!=(used is None) or total is not None and used>total:
                raise ValueError("Inconsistent usage")
        return self


class HostBinding(BaseModel):
    monitor_id: str
    host_ref: str | None
    observed_at: datetime | None
    current: bool


class HostHistory(BaseModel):
    bindings: list[HostBinding]
    latest: HostSample | None
    start: datetime
    end: datetime
    step_minutes: int
    points: list[HostSample]


async def probe_host(monitor,client):
    try:
        endpoint=monitor.endpoint.removesuffix("/snapshot")+"/host-resources"
        async with asyncio.timeout(3), client.stream("GET", endpoint, headers={
            "Authorization":"Bearer "+monitor.token.get_secret_value(),"Accept-Encoding":"identity"}) as response:
            if response.status_code!=200 or response.headers.get("Content-Encoding","identity").lower()!="identity":
                return None
            data=bytearray()
            async for chunk in response.aiter_bytes():
                if len(data)+len(chunk)>8192:return None
                data.extend(chunk)
            sample=HostSample.model_validate_json(data)
            return sample if -10<=(datetime.now(timezone.utc)-sample.sampled_at).total_seconds()<=MAX_AGE else None
    except (ValueError,httpx.HTTPError,TimeoutError):
        return None


def persist(engine,cfg,results):
    issuer=digest(cfg.oidc_issuer)
    with Session(engine) as db,db.begin():
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(704332111)")):return
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        now=db.scalar(select(func.clock_timestamp()))
        for name,ref,sample in results:
            monitor=cfg.inference_monitors.get(name)
            if monitor is None or monitor_ref(name,monitor)!=ref or sample is None:
                continue
            if not -10<=(now-sample.sampled_at).total_seconds()<=MAX_AGE:continue
            host=digest(issuer+":"+sample.host_ref)
            binding=insert(HostMonitorBinding).values(issuer_ref=issuer,monitor_ref=ref,host_ref=host,observed_at=now)
            db.execute(binding.on_conflict_do_update(index_elements=["issuer_ref","monitor_ref"],
                set_={"host_ref":host,"observed_at":now}))
            bucket=minute(sample.sampled_at)
            if bucket>minute(now):continue
            payload=sample.model_copy(update={"host_ref":host}).model_dump(mode="json")
            row=HostResourceSample
            stmt=insert(row).values(issuer_ref=issuer,host_ref=host,bucket=bucket,sampled_at=sample.sampled_at,metrics=payload)
            db.execute(stmt.on_conflict_do_update(index_elements=["issuer_ref","host_ref","bucket"],
                set_={"sampled_at":stmt.excluded.sampled_at,"metrics":stmt.excluded.metrics},where=row.sampled_at<stmt.excluded.sampled_at))
        row=HostResourceSample
        old=select(row.issuer_ref,row.host_ref,row.bucket).where(row.issuer_ref==issuer,
            row.bucket<minute(now)-timedelta(days=RETENTION_DAYS)).order_by(row.bucket).limit(1000)
        db.execute(delete(row).where(tuple_(row.issuer_ref,row.host_ref,row.bucket).in_(old)))
        bind=HostMonitorBinding
        db.execute(delete(bind).where(bind.issuer_ref==issuer,bind.observed_at<now-timedelta(days=RETENTION_DAYS)))


async def collect_host_once(engine,cfg):
    targets=list(cfg.inference_monitors.items())
    async with httpx.AsyncClient(timeout=3,follow_redirects=False,trust_env=False) as client:
        samples=await asyncio.gather(*(probe_host(m,client) for _,m in targets))
    await asyncio.to_thread(persist,engine,cfg,[(n,monitor_ref(n,m),s) for (n,m),s in zip(targets,samples)])


async def maintain_host_resources(engine,cfg):
    while True:
        try:await collect_host_once(engine,cfg)
        except Exception:log.warning("Host resource sampling failed")
        await asyncio.sleep(60)


def history(db,cfg,issuer,name,hours):
    if name not in cfg.inference_monitors:raise HTTPException(404,"monitor_missing")
    scope=digest(issuer)
    now=db.scalar(select(func.clock_timestamp()))
    end=minute(now)+timedelta(minutes=1)
    start=end-timedelta(hours=hours)
    step=5 if hours==168 else 1
    bindings=[]
    for monitor_id,monitor in cfg.inference_monitors.items():
        binding=db.get(HostMonitorBinding,(scope,monitor_ref(monitor_id,monitor)))
        bindings.append(HostBinding(monitor_id=monitor_id,host_ref=binding.host_ref if binding else None,
            observed_at=binding.observed_at if binding else None,
            current=bool(binding and 0<=(now-binding.observed_at).total_seconds()<=MAX_AGE)))
    selected=next(b for b in bindings if b.monitor_id==name)
    latest=None
    slots={}
    if selected.host_ref:
        row=HostResourceSample
        conditions=(row.issuer_ref==scope,row.host_ref==selected.host_ref)
        raw=db.scalar(select(row.metrics).where(*conditions).order_by(row.bucket.desc()).limit(1))
        if raw and any(b.current and b.host_ref==selected.host_ref for b in bindings):
            sample=HostSample.model_validate_json(json.dumps(raw))
            if -10<=(now-sample.sampled_at).total_seconds()<=MAX_AGE:
                if any(v is not None for v in (sample.cpu_percent,sample.cpu_threads,sample.memory_total_bytes,sample.storage_total_bytes)):
                    latest=sample
        for bucket,raw in db.execute(select(row.bucket,row.metrics).where(*conditions,row.bucket>=start,row.bucket<end).order_by(row.bucket)):
            slots[int(bucket.timestamp())//(step*60)]=HostSample.model_validate_json(json.dumps(raw))
    return HostHistory(bindings=bindings,latest=latest,start=start,end=end,step_minutes=step,points=list(slots.values()))


def host_resources_router(cfg,database,admin):
    api=APIRouter()
    @api.get("/api/admin/inference/host-resources")
    def view(monitor_id:str=Query(pattern=r"^[A-Za-z0-9_-]{1,64}$"),hours:int=Query(6,ge=1,le=168),
             actor:User=Depends(admin),db:Session=Depends(database))->HostHistory:
        if hours not in (1,6,24,168):raise HTTPException(422,"invalid_history_range")
        return history(db,cfg,actor.issuer,monitor_id,hours)
    return api
