"""Deployment-owned HTTPS webhook outbox. No network inside DB transactions."""
import asyncio
from datetime import timedelta
import hashlib
import hmac
import json
import logging
import secrets
from typing import Literal

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, func, or_, select, and_
from sqlalchemy.orm import Session

from .gpu_history import digest
from .models import InferenceAlertDelivery as Delivery, InferenceAlertEvent, User

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
RETRY = (30, 120, 600, 1800)
LEASE_SECONDS = 60


def target_ref(channel):
    return digest(channel.endpoint.get_secret_value())


def enqueue(db, cfg, issuer, events, stamp):
    """Enqueue new transitions in the same transaction, never backfill."""
    if not cfg.alert_webhooks or not events:
        return
    db.flush()
    for event in events:
        for name, channel in sorted(cfg.alert_webhooks.items()):
            if channel.services and event.service not in channel.services:
                continue
            if channel.critical_only and event.severity != "critical":
                continue
            payload = {"version":1,"event_id":str(event.id),"service":event.service,
                "subject":event.subject,"rule":event.rule,"severity":event.severity,
                "transition":event.transition,"created_at":event.created_at.isoformat()}
            db.add(Delivery(issuer_ref=issuer,event_id=event.id,channel=name,target_ref=target_ref(channel),
                payload=payload,status="pending",attempts=0,created_at=stamp,next_attempt=stamp))


def claim(engine,cfg):
    issuer=digest(cfg.oidc_issuer)
    with Session(engine) as db,db.begin():
        stamp=db.scalar(select(func.clock_timestamp()))
        # Expire completed history in bounded batches. Expired pending messages
        # are terminal rather than sending stale alerts weeks later.
        old=select(Delivery.id).where(Delivery.issuer_ref==issuer,
            Delivery.created_at<stamp-timedelta(days=30)).limit(1000)
        db.execute(delete(Delivery).where(Delivery.id.in_(old)))
        row=db.scalar(select(Delivery).where(Delivery.issuer_ref==issuer,
            or_(and_(Delivery.status=="pending",Delivery.next_attempt<=stamp),
                and_(Delivery.status=="sending",Delivery.lease_until<=stamp)))
            .order_by(Delivery.next_attempt,Delivery.id).limit(1).with_for_update(skip_locked=True))
        if not row:
            return None
        channel=cfg.alert_webhooks.get(row.channel)
        error=None
        if not channel or target_ref(channel)!=row.target_ref:
            error="channel_changed"
        elif stamp-row.created_at>timedelta(days=1):
            error="expired"
        elif row.attempts>=MAX_ATTEMPTS:
            error="attempts_exhausted"
        if error:
            row.status="failed"
            row.finished_at=stamp
            row.error_code=error
            row.lease_until=row.lease_token=None
            return None
        row.status="sending"
        row.attempts+=1
        row.lease_token=secrets.token_hex(16)
        row.lease_until=stamp+timedelta(seconds=LEASE_SECONDS)
        return row.id,row.lease_token,row.payload,channel


async def deliver(client,delivery_id,payload,channel):
    body=json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
    import time
    timestamp=str(int(time.time()))
    key=channel.signing_secret.get_secret_value().encode()
    signature=hmac.new(key,timestamp.encode()+b"."+body,hashlib.sha256).hexdigest()
    try:
        async with asyncio.timeout(10):
            async with client.stream("POST",channel.endpoint.get_secret_value(),content=body,headers={
                "Content-Type":"application/json","X-OmniDuplex-Timestamp":timestamp,
                "X-OmniDuplex-Signature":"sha256="+signature,
                "Idempotency-Key":"omniduplex-alert-"+str(delivery_id)}) as response:
                status=response.status_code
                if 200<=status<300:
                    return None,False
                return "http_"+str(status),status in (408,425,429) or status>=500
    except (httpx.HTTPError,TimeoutError,ValueError):
        return "transport_error",True


def finish(engine,cfg,delivery_id,token,error,retryable):
    with Session(engine) as db,db.begin():
        row=db.scalar(select(Delivery).where(Delivery.id==delivery_id,
            Delivery.issuer_ref==digest(cfg.oidc_issuer),Delivery.status=="sending",
            Delivery.lease_token==token).with_for_update())
        if not row:
            return
        stamp=db.scalar(select(func.clock_timestamp()))
        row.lease_until=row.lease_token=None
        row.error_code=error
        if error is None:
            row.status="sent"
            row.finished_at=stamp
        elif retryable and row.attempts<MAX_ATTEMPTS:
            row.status="pending"
            row.next_attempt=stamp+timedelta(seconds=RETRY[row.attempts-1])
        else:
            row.status="failed"
            row.finished_at=stamp


async def work_once(engine,cfg,client):
    job=await asyncio.to_thread(claim,engine,cfg)
    if not job:
        return False
    delivery_id,token,payload,channel=job
    error,retryable=await deliver(client,delivery_id,payload,channel)
    await asyncio.to_thread(finish,engine,cfg,delivery_id,token,error,retryable)
    return True


async def maintain_webhooks(engine,cfg):
    async with httpx.AsyncClient(timeout=5,follow_redirects=False,trust_env=False) as client:
        while True:
            try:
                await work_once(engine,cfg,client)
            except Exception:
                log.warning("Console alert webhook delivery failed")
            # At most one delivery per worker per five seconds.
            await asyncio.sleep(5)


class ChannelView(BaseModel):
    name: str
    services: list[str]
    critical_only: bool


class DeliveryView(BaseModel):
    model_config=ConfigDict(from_attributes=True)
    id: int
    event_id: int
    channel: str
    status: Literal["pending","sending","sent","failed"]
    attempts: int
    created_at: __import__("datetime").datetime
    next_attempt: __import__("datetime").datetime
    finished_at: __import__("datetime").datetime | None
    error_code: str | None


class WebhookHistory(BaseModel):
    channels: list[ChannelView]
    deliveries: list[DeliveryView]


def webhook_router(cfg,database,admin):
    api=APIRouter()

    @api.get("/api/admin/inference/webhook-deliveries")
    def history(actor: User=Depends(admin),db: Session=Depends(database)) -> WebhookHistory:
        rows=db.scalars(select(Delivery).where(Delivery.issuer_ref==digest(actor.issuer))
            .order_by(Delivery.id.desc()).limit(100)).all()
        return WebhookHistory(channels=[ChannelView(name=name,services=channel.services,
            critical_only=channel.critical_only) for name,channel in sorted(cfg.alert_webhooks.items())],
            deliveries=[DeliveryView.model_validate(row) for row in rows])
    return api
