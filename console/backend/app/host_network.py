"""Optional authenticated host-network snapshots and independent minute peaks."""
import asyncio
from datetime import datetime, timedelta, timezone
from typing import Annotated
import logging

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import delete, func, select, text, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .gpu_history import digest, monitor_ref, minute, RETENTION_DAYS, MAX_AGE
from .inference_runtime import StrictModel
from .models import HostNetworkLatest, HostNetworkSample, HostMonitorBinding, User

log = logging.getLogger(__name__)
REF = r"^[0-9a-f]{64}$"
MAX_INTERFACES = 16
MAX_DISCOVERED = 128
MAX_MINUTES = 4
MAX_BYTES = 65536
Rate = Annotated[float, Field(ge=0, le=1.5e15, allow_inf_nan=False)]


class Interface(StrictModel):
    interface_ref: str = Field(pattern=REF)
    name: str = Field(pattern=r"^[A-Za-z0-9_.-]{1,15}$")


class Instant(Interface):
    rx_mbps: Rate | None
    tx_mbps: Rate | None

    @model_validator(mode="after")
    def paired(self):
        if (self.rx_mbps is None)!=(self.tx_mbps is None):
            raise ValueError("Unpaired network sample")
        return self


class Peak(Interface):
    rx_peak_mbps: Rate
    tx_peak_mbps: Rate


class MinutePeak(StrictModel):
    bucket: datetime
    sampled_at: datetime
    interfaces: list[Peak] = Field(max_length=MAX_INTERFACES)

    @model_validator(mode="after")
    def coherent(self):
        if (self.bucket.utcoffset() is None or self.sampled_at.utcoffset() is None
                or minute(self.sampled_at)!=self.bucket
                or len({x.interface_ref for x in self.interfaces})!=len(self.interfaces)):
            raise ValueError("Invalid minute peak")
        return self


class NetworkSnapshot(StrictModel):
    version: int = Field(ge=1,le=1)
    host_ref: str = Field(pattern=REF)
    sampled_at: datetime
    truncated: bool
    current: list[Instant] = Field(max_length=MAX_INTERFACES)
    minutes: list[MinutePeak] = Field(max_length=MAX_MINUTES)

    @model_validator(mode="after")
    def coherent(self):
        if self.sampled_at.utcoffset() is None:
            raise ValueError("Missing sample timezone")
        if len({x.interface_ref for x in self.current})!=len(self.current):
            raise ValueError("Duplicate interface")
        if len({m.bucket for m in self.minutes})!=len(self.minutes):
            raise ValueError("Duplicate minute")
        names = {}
        for m in self.minutes:
            if (m.sampled_at>self.sampled_at or m.bucket<minute(self.sampled_at)-timedelta(minutes=MAX_MINUTES-1)):
                raise ValueError("Invalid peak window")
        for x in [*self.current,*(x for m in self.minutes for x in m.interfaces)]:
            if names.setdefault(x.interface_ref,x.name)!=x.name or x.name=="lo":
                raise ValueError("Inconsistent interface")
        return self


class CurrentNetwork(Instant):
    sampled_at: datetime


class NetworkPoint(Peak):
    bucket: datetime
    sampled_at: datetime


class NetworkHistory(BaseModel):
    interfaces: list[Interface]
    selected_interface_ref: str | None
    latest: CurrentNetwork | None
    truncated: bool
    start: datetime
    end: datetime
    step_minutes: int
    points: list[NetworkPoint]


async def probe_network(monitor,client):
    try:
        endpoint=monitor.endpoint.removesuffix("/snapshot")+"/host-network"
        async with asyncio.timeout(3), client.stream("GET",endpoint,headers={
                "Authorization":"Bearer "+monitor.token.get_secret_value(),"Accept-Encoding":"identity"}) as response:
            if response.status_code!=200 or response.headers.get("Content-Encoding","identity").lower()!="identity":
                return None
            data=bytearray()
            async for chunk in response.aiter_bytes():
                if len(data)+len(chunk)>MAX_BYTES:return None
                data.extend(chunk)
            result=NetworkSnapshot.model_validate_json(data)
            return result if -10<=(datetime.now(timezone.utc)-result.sampled_at).total_seconds()<=MAX_AGE else None
    except (ValueError,httpx.HTTPError,TimeoutError):
        return None


def persist_network(engine,cfg,results):
    issuer=digest(cfg.oidc_issuer)
    with Session(engine) as db,db.begin():
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(704332112)")):return
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        now=db.scalar(select(func.clock_timestamp()))
        grouped={}
        for name,ref,sample in results:
            monitor=cfg.inference_monitors.get(name)
            if monitor is None or monitor_ref(name,monitor)!=ref or sample is None:
                continue
            if not -10<=(now-sample.sampled_at).total_seconds()<=MAX_AGE:continue
            # Reuse the established, authenticated host binding. Do not infer
            # an identity or reassign a monitor using network metrics alone.
            binding=db.get(HostMonitorBinding,(issuer,ref))
            host=digest(issuer+":"+sample.host_ref)
            if binding is None or binding.host_ref!=host or not 0<=(now-binding.observed_at).total_seconds()<=MAX_AGE:
                continue
            prior=grouped.get(host)
            if prior is None or sample.sampled_at>prior.sampled_at:grouped[host]=sample
        for host,sample in grouped.items():
            current=HostNetworkLatest
            stmt=insert(current).values(issuer_ref=issuer,host_ref=host,sampled_at=sample.sampled_at,
                interfaces={"truncated":sample.truncated,"current":[p.model_dump(mode="json") for p in sample.current]})
            db.execute(stmt.on_conflict_do_update(index_elements=["issuer_ref","host_ref"],
                set_={"sampled_at":stmt.excluded.sampled_at,"interfaces":stmt.excluded.interfaces},
                where=current.sampled_at<stmt.excluded.sampled_at))
            row=HostNetworkSample
            for m in sample.minutes:
                if m.bucket>minute(now):continue
                for p in m.interfaces:
                    stmt=insert(row).values(issuer_ref=issuer,host_ref=host,bucket=m.bucket,
                        sampled_at=m.sampled_at,**p.model_dump())
                    # Alias polling and replayed minute windows are idempotent.
                    # Maxima also preserve already-observed samples after an
                    # agent restart within the same UTC minute.
                    db.execute(stmt.on_conflict_do_update(
                        index_elements=["issuer_ref","host_ref","interface_ref","bucket"],set_={
                        "sampled_at":func.greatest(row.sampled_at,stmt.excluded.sampled_at),
                        "rx_peak_mbps":func.greatest(row.rx_peak_mbps,stmt.excluded.rx_peak_mbps),
                        "tx_peak_mbps":func.greatest(row.tx_peak_mbps,stmt.excluded.tx_peak_mbps)}))
        cutoff=minute(now)-timedelta(days=RETENTION_DAYS)
        row=HostNetworkSample
        old=select(row.issuer_ref,row.host_ref,row.interface_ref,row.bucket).where(
            row.issuer_ref==issuer,row.bucket<cutoff).order_by(row.bucket).limit(1000)
        db.execute(delete(row).where(tuple_(row.issuer_ref,row.host_ref,row.interface_ref,row.bucket).in_(old)))
        db.execute(delete(HostNetworkLatest).where(HostNetworkLatest.issuer_ref==issuer,
            HostNetworkLatest.sampled_at<cutoff))


async def collect_network_once(engine,cfg):
    targets=list(cfg.inference_monitors.items())
    async with httpx.AsyncClient(timeout=3,follow_redirects=False,trust_env=False) as client:
        samples=await asyncio.gather(*(probe_network(m,client) for _,m in targets))
    await asyncio.to_thread(persist_network,engine,cfg,[(n,monitor_ref(n,m),s) for (n,m),s in zip(targets,samples)])


async def maintain_host_network(engine,cfg):
    while True:
        try:await collect_network_once(engine,cfg)
        except Exception:log.warning("Host network sampling failed")
        await asyncio.sleep(60)


def network_history(db,cfg,issuer,name,hours,interface_ref=None):
    if name not in cfg.inference_monitors:raise HTTPException(404,"monitor_missing")
    scope=digest(issuer)
    now=db.scalar(select(func.clock_timestamp()))
    end=minute(now)+timedelta(minutes=1)
    start=end-timedelta(hours=hours)
    step=5 if hours==168 else 1
    selected=db.get(HostMonitorBinding,(scope,monitor_ref(name,cfg.inference_monitors[name])))
    options={}
    latest=None
    truncated=False
    slots={}
    if selected:
        host=selected.host_ref
        row=HostNetworkSample
        conditions=(row.issuer_ref==scope,row.host_ref==host)
        raw=db.get(HostNetworkLatest,(scope,host))
        instant={}
        if raw:
            truncated=bool(raw.interfaces.get("truncated"))
            instant={p.interface_ref:p for p in map(Instant.model_validate,raw.interfaces["current"])}
            options.update({k:Interface(interface_ref=k,name=x.name) for k,x in instant.items()})
        # Recent history device list is bounded; older explicit selections
        # are still honored when their scoped samples exist.
        for ref,iface in db.execute(select(row.interface_ref,row.name).where(*conditions,
                row.bucket>=start,row.bucket<end).distinct().order_by(row.interface_ref,row.name).limit(MAX_DISCOVERED)):
            options.setdefault(ref,Interface(interface_ref=ref,name=iface))
        if interface_ref not in options and interface_ref:
            iface=db.scalar(select(row.name).where(*conditions,row.interface_ref==interface_ref,
                row.bucket>=start,row.bucket<end).limit(1))
            if iface is not None:options[interface_ref]=Interface(interface_ref=interface_ref,name=iface)
        chosen=interface_ref if interface_ref in options else next(iter(options),None)
        if chosen:
            # Same host with another still-authorized alias remains visible;
            # never present old instantaneous data as current.
            bound=any(b and b.host_ref==host and 0<=(now-b.observed_at).total_seconds()<=MAX_AGE
                for b in (db.get(HostMonitorBinding,(scope,monitor_ref(n,m))) for n,m in cfg.inference_monitors.items()))
            if raw and bound and -10<=(now-raw.sampled_at).total_seconds()<=MAX_AGE and chosen in instant:
                latest=CurrentNetwork(**instant[chosen].model_dump(),sampled_at=raw.sampled_at)
            for p in db.scalars(select(row).where(*conditions,row.interface_ref==chosen,
                    row.bucket>=start,row.bucket<end).order_by(row.bucket)):
                slots[int(p.bucket.timestamp())//(step*60)]=NetworkPoint(interface_ref=p.interface_ref,name=p.name,
                    bucket=p.bucket,sampled_at=p.sampled_at,rx_peak_mbps=p.rx_peak_mbps,tx_peak_mbps=p.tx_peak_mbps)
    else:chosen=None
    return NetworkHistory(interfaces=list(options.values()),selected_interface_ref=chosen,latest=latest,
        truncated=truncated,start=start,end=end,step_minutes=step,points=list(slots.values()))


def host_network_router(cfg,database,admin):
    api=APIRouter()
    @api.get("/api/admin/inference/host-network")
    def view(monitor_id:str=Query(pattern=r"^[A-Za-z0-9_-]{1,64}$"),hours:int=Query(6,ge=1,le=168),
             interface_ref:str|None=Query(None,pattern=REF),actor:User=Depends(admin),
             db:Session=Depends(database))->NetworkHistory:
        if hours not in (1,6,24,168):raise HTTPException(422,"invalid_history_range")
        return network_history(db,cfg,actor.issuer,monitor_id,hours,interface_ref)
    return api
