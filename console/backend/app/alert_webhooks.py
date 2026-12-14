"""Deployment-owned HTTPS webhook outbox. No network inside DB transactions."""
import asyncio
import base64
import time
from datetime import datetime, timedelta
import hashlib
import hmac
import json
import logging
import secrets
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, func, or_, select, and_, text
from sqlalchemy.orm import Session

from .gpu_history import digest
from .models import InferenceAlertDelivery as Delivery, InferenceWebhookPreference, Audit, User
from .inference import ServiceId

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 5
RETRY = (30, 120, 600, 1800)
LEASE_SECONDS = 60


def target_ref(channel):
    endpoint=channel.endpoint.get_secret_value()
    return digest(endpoint if channel.format=='generic' else channel.format+'\n'+endpoint)


class ChannelEdit(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    version: int = Field(ge=0,le=2147483646)
    enabled: bool
    services: list[ServiceId] = Field(max_length=4)
    critical_only: bool

    @field_validator("services")
    @classmethod
    def unique_services(cls,value):
        if len(set(value))!=len(value):
            raise ValueError("Duplicate services")
        return sorted(value)


class ChannelView(ChannelEdit):
    name: str
    format: Literal["generic","wecom","dingtalk","feishu"]


def channel_view(db,issuer,name,channel):
    row=db.get(InferenceWebhookPreference,(issuer,name,target_ref(channel)))
    if row:
        return ChannelView(name=name,format=channel.format,version=row.version,
            enabled=row.enabled,services=row.services,critical_only=row.critical_only)
    return ChannelView(name=name,format=channel.format,version=0,enabled=True,
        services=sorted(set(channel.services)),critical_only=channel.critical_only)


def enqueue(db, cfg, issuer, events, stamp):
    """Enqueue new transitions in the same transaction, never backfill."""
    if not cfg.alert_webhooks or not events:
        return
    db.flush()
    channels=[(name,channel,channel_view(db,issuer,name,channel)) for name,channel in sorted(cfg.alert_webhooks.items())]
    for event in events:
        for name, channel, prefs in channels:
            if not prefs.enabled or (prefs.services and event.service not in prefs.services):
                continue
            if prefs.critical_only and event.severity != "critical":
                continue
            payload = {"version":1,"event_id":str(event.id),"service":event.service,
                "subject":event.subject,"rule":event.rule,"severity":event.severity,
                "transition":event.transition,"created_at":event.created_at.isoformat()}
            db.add(Delivery(issuer_ref=issuer,event_id=event.id,channel=name,target_ref=target_ref(channel),
                payload=payload,status="pending",attempts=0,created_at=stamp,next_attempt=stamp))


def claim(engine,cfg):
    issuer=digest(cfg.oidc_issuer)
    with Session(engine) as db,db.begin():
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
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
        elif not channel_view(db,issuer,row.channel,channel).enabled:
            error="channel_disabled"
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


def prepare_request(delivery_id,payload,channel,seconds):
    url=httpx.URL(channel.endpoint.get_secret_value())
    secret=channel.signing_secret.get_secret_value()
    timestamp=str(int(seconds))
    headers={"Content-Type":"application/json","Idempotency-Key":"omniduplex-alert-"+str(delivery_id)}
    if channel.format=="generic":
        data=payload
    else:
        state={"firing":"触发","resolved":"恢复"}.get(payload["transition"],"状态变更")
        message="\n".join([
            "OmniDuplex 告警 · "+state,
            "服务: "+payload["service"],
            "对象: "+payload["subject"],
            "规则: "+payload["rule"],
            "级别: "+payload["severity"],
            "时间: "+payload["created_at"],
            "事件: "+payload["event_id"],
        ])
        if channel.format=="feishu":
            signature=base64.b64encode(hmac.new((timestamp+"\n"+secret).encode(),b"",hashlib.sha256).digest()).decode()
            data={"msg_type":"text","content":{"text":message},"timestamp":timestamp,"sign":signature}
        else:
            data={"msgtype":"text","text":{"content":message}}
            if channel.format=="dingtalk":
                millis=str(int(seconds*1000))
                signature=base64.b64encode(hmac.new(secret.encode(),(millis+"\n"+secret).encode(),hashlib.sha256).digest()).decode()
                url=url.copy_merge_params({"timestamp":millis,"sign":signature})
    body=json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
    if channel.format=="generic":
        signature=hmac.new(secret.encode(),timestamp.encode()+b"."+body,hashlib.sha256).hexdigest()
        headers.update({"X-OmniDuplex-Timestamp":timestamp,"X-OmniDuplex-Signature":"sha256="+signature})
    return url,body,headers


async def robot_result(response,format):
    # Never log, persist or return response text or credentials. Bound decoded body.
    raw=bytearray()
    async for chunk in response.aiter_bytes(chunk_size=4096):
        raw.extend(chunk)
        if len(raw)>16384:
            return "robot_response_invalid",True
    try:
        data=json.loads(raw)
        if not isinstance(data,dict):
            raise ValueError("Unexpected robot response")
        code=data.get("code",data.get("StatusCode")) if format=="feishu" else data.get("errcode")
        if type(code) is not int:
            raise ValueError("Missing robot result")
    except (ValueError,UnicodeError):
        return "robot_response_invalid",True
    if code==0:
        return None,False
    retryable=code in ({"wecom":{-1,45009},"dingtalk":{130101,130102,130103},"feishu":{11232}}[format])
    return "robot_rate_or_busy" if retryable else "robot_rejected",retryable


async def deliver(client,delivery_id,payload,channel):
    try:
        url,body,headers=prepare_request(delivery_id,payload,channel,time.time())
        async with asyncio.timeout(10):
            async with client.stream("POST",url,content=body,headers=headers) as response:
                status=response.status_code
                if 200<=status<300:
                    if channel.format=="generic":
                        return None,False
                    return await robot_result(response,channel.format)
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


class DeliveryView(BaseModel):
    model_config=ConfigDict(from_attributes=True)
    id: int
    event_id: int
    channel: str
    status: Literal["pending","sending","sent","failed"]
    attempts: int
    created_at: datetime
    next_attempt: datetime
    finished_at: datetime | None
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
        return WebhookHistory(channels=[channel_view(db,digest(actor.issuer),name,channel) for name,channel in sorted(cfg.alert_webhooks.items())],
            deliveries=[DeliveryView.model_validate(row) for row in rows])
    @api.patch("/api/admin/inference/webhook-channels/{name}")
    def edit(name: str,value: ChannelEdit,actor: User=Depends(admin),
             db: Session=Depends(database)) -> ChannelView:
        channel=cfg.alert_webhooks.get(name)
        if channel is None:
            raise HTTPException(404,"unknown_channel")
        issuer=digest(actor.issuer)
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        db.execute(text("SELECT pg_advisory_xact_lock(704332111)"))
        old=channel_view(db,issuer,name,channel)
        if old.version!=value.version:
            raise HTTPException(409,"settings_stale")
        fields=value.model_dump(exclude={"version"})
        if fields==old.model_dump(exclude={"version","name","format"}):
            return old
        key=(issuer,name,target_ref(channel))
        row=db.get(InferenceWebhookPreference,key)
        if row is None:
            row=InferenceWebhookPreference(issuer_ref=issuer,channel=name,target_ref=key[2])
            db.add(row)
        row.version=old.version+1
        for field,val in fields.items():
            setattr(row,field,val)
        new=ChannelView(name=name,format=channel.format,version=row.version,**fields)
        db.add(Audit(actor_id=actor.id,user_id=actor.id,action="inference.webhook_channel.update",
            before=old.model_dump_json(),after=new.model_dump_json(),request_id=secrets.token_hex(16)))
        db.commit()
        return new
    return api
