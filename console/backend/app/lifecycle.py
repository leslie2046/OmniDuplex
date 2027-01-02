"""Shared PostgreSQL leases and bounded issuer-scoped retention.

Admission and renewal serialize on the existing access transaction lock.
A lease counts one Gateway connection. Native clusters also persist its
physical assignment while API workers meter individual in-flight requests.
"""
import asyncio
import logging
from datetime import timedelta

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session

from .access import lock_access
from .models import PlatformSettings, RealtimeSession, User

LEASE_SECONDS = 30
RENEW_SECONDS = 5
MAINTENANCE_SECONDS = 60
BATCH = 200
log = logging.getLogger(__name__)


def limits(db, cfg):
    row = db.get(PlatformSettings, cfg.oidc_issuer)
    return (row.max_sessions, row.retention_days) if row else (0, 0)


def scope(cfg):
    return RealtimeSession.user_id.in_(select(User.id).where(User.issuer == cfg.oidc_issuer))


def active_count(db, cfg, stamp=None):
    if stamp is None:
        stamp = db.scalar(select(func.clock_timestamp()))
    return db.scalar(select(func.count(RealtimeSession.id)).where(
        scope(cfg), RealtimeSession.ended_at.is_(None), RealtimeSession.lease_until > stamp))


def reserve(db, cfg):
    """Caller holds lock_access; return a lease deadline or None at capacity."""
    stamp = db.scalar(select(func.clock_timestamp()))
    maximum, _ = limits(db, cfg)
    if maximum and active_count(db, cfg, stamp) >= maximum:
        return None
    return stamp + timedelta(seconds=LEASE_SECONDS)


def renew(engine, grant):
    values = {}
    channel = getattr(grant, "cluster_channel", None)
    if channel and channel.receipt:
        # Record the last confirmed output evidence on the next renewal,
        # even when a later transport failure prevents clean shutdown.
        from .cluster_gateway import audit
        values["native_allocation"] = audit(grant)
    with Session(engine) as db, db.begin():
        lock_access(db)
        stamp = db.scalar(select(func.clock_timestamp()))
        changed = db.execute(update(RealtimeSession).where(
            RealtimeSession.id == grant.id, RealtimeSession.ended_at.is_(None),
            RealtimeSession.lease_until > stamp).values(lease_until=stamp + timedelta(seconds=LEASE_SECONDS), **values))
        return changed.rowcount == 1


def maintenance(engine, cfg):
    """One bounded batch per tick, never delete active or unknown legacy sessions."""
    with Session(engine) as db, db.begin():
        # Do not queue behind another worker or administrative transaction.
        if not db.scalar(text("SELECT pg_try_advisory_xact_lock(704332109)")):
            return 0, 0
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        stamp = db.scalar(select(func.clock_timestamp()))
        expired = select(RealtimeSession.id).where(
            scope(cfg), RealtimeSession.ended_at.is_(None),
            RealtimeSession.lease_until <= stamp).order_by(RealtimeSession.lease_until).limit(BATCH)
        reaped = db.execute(update(RealtimeSession).where(RealtimeSession.id.in_(expired),
            RealtimeSession.ended_at.is_(None), RealtimeSession.lease_until <= stamp)
            .values(ended_at=RealtimeSession.lease_until, end_reason="lease_expired", lease_until=None)).rowcount
        _, days = limits(db, cfg)
        removed = 0
        if days:
            cutoff = stamp - timedelta(days=days)
            old = select(RealtimeSession.id).where(scope(cfg),
                RealtimeSession.ended_at < cutoff, RealtimeSession.lease_until.is_(None)
            ).order_by(RealtimeSession.ended_at, RealtimeSession.id).limit(BATCH)
            # Response rows are removed by the existing ON DELETE CASCADE.
            removed = db.execute(delete(RealtimeSession).where(RealtimeSession.id.in_(old))).rowcount
        return reaped, removed


async def maintain(engine, cfg):
    while True:
        try:
            reaped, removed = await asyncio.to_thread(maintenance, engine, cfg)
            if reaped or removed:
                log.info("Console maintenance: expired leases=%d, deleted sessions=%d", reaped, removed)
        except Exception:
            log.warning("Console session maintenance failed")
        await asyncio.sleep(MAINTENANCE_SECONDS)
