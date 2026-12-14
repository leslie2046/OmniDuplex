"""Minute GPU snapshots from the private monitor, independent of page views/OTEL."""
import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import delete, func, select, text, tuple_, true
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from .inference_runtime import GPU, MAX_AGE, probe
from .models import GpuHistorySample, User

RETENTION_DAYS = 7
INTERVAL_SECONDS = 60
DELETE_BATCH = 1000
log = logging.getLogger(__name__)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def monitor_ref(name, cfg):
    # A renamed/repointed slot cannot silently reuse another host's history.
    # Credentials are deliberately excluded, so rotation preserves history.
    return digest(json.dumps([name, cfg.service, cfg.profile, cfg.endpoint], separators=(",", ":")))


def minute(stamp):
    return stamp.astimezone(timezone.utc).replace(second=0, microsecond=0)


def persist(engine, cfg, results):
    """One bounded, deduplicated write/cleanup transaction; no network in DB lock."""
    row = GpuHistorySample
    issuer = digest(cfg.oidc_issuer)
    with Session(engine) as db, db.begin():
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(704332110)")):
            return 0, 0
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        stamp = db.scalar(select(func.clock_timestamp()))
        latest = minute(stamp)
        rows = []
        if cfg.gpu_history_enabled:
            for name, expected_ref, view in results:
                monitor = cfg.inference_monitors.get(name)
                snap = view.snapshot
                if (not monitor or monitor_ref(name, monitor) != expected_ref or
                        view.status != "ok" or snap is None or snap.gpu_status != "ok"
                        or snap.profile != monitor.profile or view.service != monitor.service):
                    continue
                age = (stamp - snap.sampled_at).total_seconds()
                bucket = minute(snap.sampled_at)
                if not -10 <= age <= MAX_AGE or bucket > latest:
                    continue
                devices = {g.device_ref: g.model_dump(mode="json") for g in snap.gpus if g.device_ref}
                if not devices:
                    continue
                rows.append(dict(issuer_ref=issuer, monitor_ref=expected_ref, bucket=bucket,
                                 sampled_at=snap.sampled_at, gpus=devices))
        saved = 0
        if rows:
            stmt = insert(row).values(rows)
            saved = len(db.execute(stmt.on_conflict_do_update(
                index_elements=[row.issuer_ref,row.monitor_ref,row.bucket],
                set_={"sampled_at":stmt.excluded.sampled_at, "gpus":stmt.excluded.gpus},
                where=row.sampled_at < stmt.excluded.sampled_at).returning(row.bucket)).all())
        old = select(row.issuer_ref,row.monitor_ref,row.bucket).where(
            row.issuer_ref == issuer, row.bucket < latest - timedelta(days=RETENTION_DAYS)
        ).order_by(row.bucket,row.monitor_ref).limit(DELETE_BATCH)
        removed = len(db.execute(delete(row).where(
            tuple_(row.issuer_ref,row.monitor_ref,row.bucket).in_(old)).returning(row.bucket)).all())
        return saved, removed


async def collect_once(engine, cfg):
    results = []
    if cfg.gpu_history_enabled and cfg.inference_monitors:
        targets = list(sorted(cfg.inference_monitors.items()))
        async with httpx.AsyncClient(timeout=2,follow_redirects=False,trust_env=False) as client:
            views = await asyncio.gather(*(probe(name, entry, client) for name,entry in targets))
        results = [(name,monitor_ref(name,entry),view) for (name,entry),view in zip(targets,views)]
    return await asyncio.to_thread(persist,engine,cfg,results)


async def maintain_gpu_history(engine, cfg):
    while True:
        try:
            await collect_once(engine,cfg)
        except Exception:
            log.warning("Console GPU history collection failed")
        await asyncio.sleep(INTERVAL_SECONDS)


class HistoryDevice(BaseModel):
    device_ref: str
    index: int
    name: str


class GpuPoint(BaseModel):
    bucket: datetime
    sampled_at: datetime
    index: int
    memory_total_mib: int | None
    memory_used_mib: int | None
    utilization_percent: int | None
    temperature_c: int | None
    power_w: float | None


class GpuHistory(BaseModel):
    enabled: bool
    retention_days: int
    start: datetime
    end: datetime
    step_minutes: int
    devices: list[HistoryDevice]
    selected_device_ref: str | None
    points: list[GpuPoint]


def history(db, cfg, issuer, name, hours, device_ref=None):
    monitor = cfg.inference_monitors.get(name)
    if monitor is None:
        raise HTTPException(404, "monitor_missing")
    row = GpuHistorySample
    end = minute(db.scalar(select(func.clock_timestamp()))) + timedelta(minutes=1)
    start = end - timedelta(hours=hours)
    step = 5 if hours == 168 else 1
    scope = (row.issuer_ref == digest(issuer), row.monitor_ref == monitor_ref(name,monitor),
             row.bucket >= start, row.bucket < end)
    latest = db.scalar(select(row.gpus).where(*scope).order_by(row.bucket.desc()).limit(1))
    # Keep latest inventory first, then expose recently seen historical devices.
    # Expand JSONB on the database side rather than transferring all snapshots.
    devices = [HistoryDevice(device_ref=ref,index=g["index"],name=g["name"])
               for ref,g in sorted((latest or {}).items(),key=lambda item:(item[1]["index"],item[0]))]
    chosen = device_ref or (devices[0].device_ref if devices else None)
    entries = func.jsonb_each(row.gpus).table_valued("key", "value").lateral()
    seen = select(entries.c.key, entries.c.value, row.bucket).select_from(row).join(
        entries, true()).where(*scope).distinct(entries.c.key).order_by(
        entries.c.key, row.bucket.desc()).subquery()
    known = {d.device_ref for d in devices}
    # Bound the response even if hardware is repeatedly replaced.
    recent = db.execute(select(seen.c.key, seen.c.value).order_by(
        seen.c.bucket.desc(), seen.c.key).limit(128)).all()
    devices.extend(HistoryDevice(device_ref=ref,index=g["index"],name=g["name"])
                   for ref,g in recent if ref not in known)
    points = []
    if chosen:
        value = row.gpus[chosen]
        samples = db.execute(select(row.bucket,row.sampled_at,value).where(
            *scope,row.gpus.has_key(chosen)).order_by(row.bucket)).all()
        slots = {}
        for bucket, sampled_at, raw in samples:
            g = GPU.model_validate(raw)
            slot = int(bucket.timestamp()) // (step * 60)
            slots[slot] = GpuPoint(bucket=bucket,sampled_at=sampled_at,index=g.index,
                memory_total_mib=g.memory_total_mib,memory_used_mib=g.memory_used_mib,
                utilization_percent=g.utilization_percent,temperature_c=g.temperature_c,power_w=g.power_w)
        points = list(slots.values())
        if device_ref and not points and device_ref not in {d.device_ref for d in devices}:
            raise HTTPException(404,"gpu_missing")
        if points and chosen not in {d.device_ref for d in devices}:
            # Device disappeared from the latest host inventory; preserve its
            # real historical identity rather than relabeling by current index.
            last = samples[-1][2]
            devices.append(HistoryDevice(device_ref=chosen,index=last["index"],name=last["name"]))
    return GpuHistory(enabled=cfg.gpu_history_enabled,retention_days=RETENTION_DAYS,
        start=start,end=end,step_minutes=step,devices=devices,selected_device_ref=chosen,points=points)


def gpu_history_router(cfg, database, admin):
    api=APIRouter()

    @api.get("/api/admin/inference/gpu-history")
    def gpu_history(monitor_id: str = Query(pattern=r"^[A-Za-z0-9_-]{1,64}$"),
                    hours: int = Query(6,ge=1,le=168),
                    device_ref: str | None = Query(None,pattern=r"^[0-9a-f]{64}$"),
                    actor: User = Depends(admin),db: Session = Depends(database)) -> GpuHistory:
        if hours not in (1,6,24,168):
            raise HTTPException(422, 'invalid_history_range')
        return history(db,cfg,actor.issuer,monitor_id,hours,device_ref)

    return api
