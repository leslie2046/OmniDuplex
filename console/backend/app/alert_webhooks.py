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
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, ValidationError
from sqlalchemy import delete, func, or_, select, and_, text
from sqlalchemy.orm import Session

from .gpu_history import digest
from .models import InferenceAlertDelivery as Delivery, InferenceWebhookPreference, Audit, User, ManagedAlertWebhook, AlertWebhookBinding
from .config import AlertWebhook
from .access import lock_access
from .provider_credentials import CredentialError, decrypt, encrypt, existing_credentials
from .webhook_network import validate_url, pinned_url, UnsafeWebhookTarget, WebhookResolutionError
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
    source: Literal["deployment","console"] = "deployment"
    managed_id: str | None = None
    host: str | None = None
    signed: bool | None = None


def channel_view(db,issuer,name,channel):
    row=db.get(InferenceWebhookPreference,(issuer,name,target_ref(channel)))
    if row:
        return ChannelView(name=name,format=channel.format,version=row.version,
            enabled=row.enabled,services=row.services,critical_only=row.critical_only)
    return ChannelView(name=name,format=channel.format,version=0,enabled=True,
        services=sorted(set(channel.services)),critical_only=channel.critical_only)


def lock_channels(db):
    db.execute(text("SELECT pg_advisory_xact_lock(704332111)"))


def generation():
    return secrets.token_hex(32)


def managed_view(row):
    return ChannelView(name=row.name,format=row.format,version=row.version,enabled=row.enabled,
        services=row.services,critical_only=row.critical_only,source="console",managed_id=row.id,
        host=row.host,signed=row.signed)


def managed_rows(db,issuer):
    return list(db.scalars(select(ManagedAlertWebhook).where(
        ManagedAlertWebhook.issuer_ref==issuer).order_by(ManagedAlertWebhook.name)))


def managed_value(cfg,row):
    raw=decrypt(cfg.provider_key_dir,cfg.oidc_issuer,"alert-webhook:"+row.id,row.credential_ciphertext)
    try:
        return AlertWebhook.model_validate_json(raw)
    except ValidationError:
        raise CredentialError("Webhook credential unavailable") from None


def sync_bindings(db,cfg,issuer):
    """Observe deployment config and preference revisions under one DB lock.
    Retain tombstones so any observed removal/re-addition rotates generation.
    """
    lock_channels(db)
    rows={row.channel:row for row in db.scalars(select(AlertWebhookBinding).where(
        AlertWebhookBinding.issuer_ref==issuer))}
    result={}
    for name,channel in sorted(cfg.alert_webhooks.items()):
        view=channel_view(db,issuer,name,channel)
        fp=digest(json.dumps([channel.format,channel.endpoint.get_secret_value(),
            channel.signing_secret.get_secret_value(),channel.services,channel.critical_only,
            view.version,view.enabled,view.services,view.critical_only],sort_keys=True))
        row=rows.pop(name,None)
        if row is None:
            row=AlertWebhookBinding(issuer_ref=issuer,channel=name,fingerprint=fp,generation=generation())
            db.add(row)
        elif row.fingerprint!=fp:
            row.fingerprint=fp
            row.generation=generation()
        result[name]=(view,row.generation,channel,None)
    for row in rows.values():
        if row.fingerprint!="removed":
            row.fingerprint="removed"
            row.generation=generation()
    for row in managed_rows(db,issuer):
        # Deployment owns its names. A conflicting new deployment must never
        # direct a managed task to its own destination or vice versa.
        collision=row.name in result
        if row.shadowed!=collision:
            row.shadowed=collision
            row.enabled=False
            row.version+=1
            row.generation=generation()
        if not collision:
            result[row.name]=(managed_view(row),row.generation,None,row)
    return result


def enqueue(db, cfg, issuer, events, stamp):
    """Enqueue new transitions in the same transaction, never backfill."""
    if not events:
        return
    db.flush()
    channels=sync_bindings(db,cfg,issuer)
    for event in events:
        for name,(prefs,ref,_,_) in channels.items():
            if not prefs.enabled or (prefs.services and event.service not in prefs.services):
                continue
            if prefs.critical_only and event.severity != "critical":
                continue
            payload = {"version":1,"event_id":str(event.id),"service":event.service,
                "subject":event.subject,"rule":event.rule,"severity":event.severity,
                "transition":event.transition,"created_at":event.created_at.isoformat()}
            db.add(Delivery(issuer_ref=issuer,event_id=event.id,channel=name,target_ref=ref,
                payload=payload,status="pending",attempts=0,created_at=stamp,next_attempt=stamp))


def claim(engine,cfg):
    issuer=digest(cfg.oidc_issuer)
    with Session(engine) as db,db.begin():
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        stamp=db.scalar(select(func.clock_timestamp()))
        channels=sync_bindings(db,cfg,issuer)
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
        current=channels.get(row.channel)
        error=None
        channel=None
        managed=None
        if current is None:
            error="channel_changed"
        else:
            prefs,ref,channel,managed=current
            if row.kind!="test" and not prefs.enabled:
                error="channel_disabled"
            elif ref!=row.target_ref:
                error="channel_changed"
        if error is None:
            if row.kind=="test" and (row.attempts or stamp-row.created_at>timedelta(minutes=5)):
                error="expired"
            elif stamp-row.created_at>timedelta(days=1):
                error="expired"
            elif row.attempts>=MAX_ATTEMPTS:
                error="attempts_exhausted"
            elif managed is not None:
                try:
                    channel=managed_value(cfg,managed)
                except CredentialError:
                    error="credential_unavailable"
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
        return row.id,row.lease_token,({**row.payload,"_managed_destination":True} if managed is not None else row.payload),channel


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
            ("OmniDuplex · 测试通知（非真实告警）" if payload.get("kind")=="test" else "OmniDuplex 告警 · "+state),
            "服务: "+payload["service"],
            "对象: "+payload["subject"],
            "规则: "+payload["rule"],
            "级别: "+payload["severity"],
            "时间: "+payload["created_at"],
            "事件: "+payload["event_id"],
        ])
        if channel.format=="feishu":
            data={"msg_type":"text","content":{"text":message}}
            if secret:
                signature=base64.b64encode(hmac.new((timestamp+"\n"+secret).encode(),b"",hashlib.sha256).digest()).decode()
                data.update({"timestamp":timestamp,"sign":signature})
        else:
            data={"msgtype":"text","text":{"content":message}}
            if channel.format=="dingtalk" and secret:
                millis=str(int(seconds*1000))
                signature=base64.b64encode(hmac.new(secret.encode(),(millis+"\n"+secret).encode(),hashlib.sha256).digest()).decode()
                url=url.copy_merge_params({"timestamp":millis,"sign":signature})
    body=json.dumps(data,ensure_ascii=False,sort_keys=True,separators=(",",":")).encode()
    if channel.format=="generic" and secret:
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


async def deliver(client,delivery_id,payload,channel,*,worker=False):
    try:
        managed=payload.get("_managed_destination",False)
        clean={k:v for k,v in payload.items() if k!="_managed_destination"}
        url,body,headers=prepare_request(delivery_id,clean,channel,time.time())
        async def result(response):
            status=response.status_code
            if 200<=status<300:
                if channel.format=="generic":
                    return None,False
                return await robot_result(response,channel.format)
            return "http_"+str(status),status in (408,425,429) or status>=500
        async with asyncio.timeout(10):
            if managed:
                pinned,host=await pinned_url(url)
                headers["Host"]=host if pinned.port in (None,443) else f"{host}:{pinned.port}"
                # Dedicated connection: no pool reuse across original TLS names.
                # Direct HTTP transport avoids the client INFO log which
                # would otherwise contain the credential-bearing request URL.
                request=httpx.Request("POST",pinned,content=body,headers=headers,
                    extensions={"sni_hostname":host,"timeout":{"connect":5,"read":5,"write":5,"pool":5}})
                async with httpx.AsyncHTTPTransport(trust_env=False,retries=0) as safe:
                    response=await safe.handle_async_request(request)
                    try:
                        return await result(response)
                    finally:
                        await response.aclose()
            if worker:
                request=httpx.Request("POST",url,content=body,headers=headers,
                    extensions={"timeout":{"connect":5,"read":5,"write":5,"pool":5}})
                async with httpx.AsyncHTTPTransport(trust_env=False,retries=0) as safe:
                    response=await safe.handle_async_request(request)
                    try:
                        return await result(response)
                    finally:
                        await response.aclose()
            async with client.stream("POST",url,content=body,headers=headers) as response:
                return await result(response)
    except UnsafeWebhookTarget:
        return "unsafe_webhook_target",False
    except (httpx.HTTPError,httpx.InvalidURL,WebhookResolutionError,TimeoutError,ValueError):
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
        elif retryable and row.kind!="test" and row.attempts<MAX_ATTEMPTS:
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
    error,retryable=await deliver(client,delivery_id,payload,channel,worker=True)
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
    event_id: int | None
    kind: Literal["alert","test"] = "alert"
    transition: Literal["firing","resolved","test"] | None = None
    rule: str | None = None
    severity: str | None = None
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


def delivery_view(row):
    return DeliveryView.model_validate(row).model_copy(update={
        "transition":row.payload.get("transition"),"rule":row.payload.get("rule"),
        "severity":row.payload.get("severity")})


class ManagedChannelEdit(ChannelEdit):
    name: str=Field(min_length=1,max_length=64)
    format: Literal["generic","wecom","dingtalk","feishu"]
    endpoint: SecretStr | None = None
    signing_secret: SecretStr | None = None

    @field_validator("name")
    @classmethod
    def valid_name(cls,value):
        if value!=value.strip() or any(ord(c)<32 or ord(c)==127 or c in "/?#\\:" for c in value):
            raise ValueError("Invalid channel name")
        return value


class ChannelAction(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    version:int=Field(ge=0,le=2147483646)


class ChannelTest(ChannelAction):
    managed_id:str | None=Field(default=None,max_length=32)


def webhook_router(cfg,database,admin):
    api=APIRouter()

    @api.get("/api/admin/inference/webhook-deliveries")
    def history(actor: User=Depends(admin),db: Session=Depends(database)) -> WebhookHistory:
        rows=db.scalars(select(Delivery).where(Delivery.issuer_ref==digest(actor.issuer))
            .order_by(Delivery.id.desc()).limit(100)).all()
        return WebhookHistory(channels=[channel_view(db,digest(actor.issuer),name,channel) for name,channel in sorted(cfg.alert_webhooks.items())]
            +[managed_view(row) for row in managed_rows(db,digest(actor.issuer)) if row.name not in cfg.alert_webhooks],
            deliveries=[delivery_view(row) for row in rows])
    @api.patch("/api/admin/inference/webhook-channels/{name}")
    def edit(name: str,value: ChannelEdit,actor: User=Depends(admin),
             db: Session=Depends(database)) -> ChannelView:
        channel=cfg.alert_webhooks.get(name)
        if channel is None:
            raise HTTPException(404,"unknown_channel")
        issuer=digest(actor.issuer)
        db.execute(text("SET LOCAL statement_timeout = '5s'"))
        lock_channels(db)
        sync_bindings(db,cfg,issuer)
        old=channel_view(db,issuer,name,channel)
        if old.version!=value.version:
            raise HTTPException(409,"settings_stale")
        fields=value.model_dump(exclude={"version"})
        if fields==old.model_dump(include={"enabled","services","critical_only"}):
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
        db.flush()
        sync_bindings(db,cfg,issuer)
        db.commit()
        return new

    def owned(db,actor,channel_id):
        row=db.get(ManagedAlertWebhook,channel_id)
        if row is None or row.issuer_ref!=digest(actor.issuer):
            raise HTTPException(404,"unknown_channel")
        return row

    def audit(db,actor,action,before,after):
        db.add(Audit(actor_id=actor.id,user_id=actor.id,action=action,
            before=before.model_dump_json() if before else None,
            after=after.model_dump_json() if after else "{}",request_id=secrets.token_hex(16)))

    def store_channel(db,actor,value,row=None):
        lock_access(db)
        lock_channels(db)
        issuer=digest(actor.issuer)
        sync_bindings(db,cfg,issuer)
        if row is not None:
            row=db.scalar(select(ManagedAlertWebhook).where(ManagedAlertWebhook.id==row.id,
                ManagedAlertWebhook.issuer_ref==issuer).execution_options(populate_existing=True))
            if row is None:
                raise HTTPException(404,"unknown_channel")
            if row.version!=value.version:
                raise HTTPException(409,"settings_stale")
        elif value.version!=0:
            raise HTTPException(409,"settings_stale")
        if value.name in cfg.alert_webhooks or db.scalar(select(ManagedAlertWebhook.id).where(
                ManagedAlertWebhook.issuer_ref==issuer,ManagedAlertWebhook.name==value.name,
                ManagedAlertWebhook.id!=(row.id if row else ""))):
            raise HTTPException(409,"channel_name_conflict")
        if row is None and len(managed_rows(db,issuer))+len(cfg.alert_webhooks)>=8:
            raise HTTPException(409,"channel_limit")
        before=managed_view(row) if row else None
        try:
            old=managed_value(cfg,row) if row else None
            endpoint=value.endpoint.get_secret_value() if value.endpoint is not None else (
                old.endpoint.get_secret_value() if old else "")
            secret=value.signing_secret.get_secret_value() if value.signing_secret is not None else (
                old.signing_secret.get_secret_value() if old else "")
            # A new destination or protocol must never inherit the secret
            # from a previously saved endpoint without explicit replacement.
            changed=old is None or endpoint!=old.endpoint.get_secret_value() or value.format!=old.format
            # An explicitly empty SecretStr is the deliberate unsigned mode.
            # Omitted credentials retain a previously saved signature only
            # when the destination/protocol has not changed.
            if changed and old and old.signing_secret.get_secret_value() and value.format!="wecom" and value.signing_secret is None:
                raise ValueError
            if value.format=="wecom":
                secret=""
            url=validate_url(endpoint)
            cfg_value=AlertWebhook(endpoint=endpoint,format=value.format,signing_secret=secret)
        except (ValidationError,ValueError):
            raise HTTPException(422,"invalid_webhook_configuration") from None
        except CredentialError:
            raise HTTPException(503,"webhook_credential_unavailable") from None
        if row is None:
            row=ManagedAlertWebhook(id=secrets.token_hex(16),issuer_ref=issuer,name=value.name,version=0)
            db.add(row)
        try:
            # Count before auto-flushing incomplete new object.
            with db.no_autoflush:
                existing=existing_credentials(db,actor.issuer)
            row.credential_ciphertext=encrypt(cfg.provider_key_dir,actor.issuer,"alert-webhook:"+row.id,
                json.dumps({"endpoint":endpoint,"signing_secret":secret,"format":value.format}),create=not existing)
        except CredentialError:
            raise HTTPException(503,"webhook_credential_unavailable") from None
        row.name=value.name
        row.shadowed=False
        row.format=value.format
        row.host=url.host
        row.signed=bool(secret)
        row.services=value.services
        row.critical_only=value.critical_only
        row.enabled=value.enabled and not changed and (value.signing_secret is None or old is not None and secret==old.signing_secret.get_secret_value())
        row.version+=1
        row.generation=generation()
        result=managed_view(row)
        audit(db,actor,"inference.webhook_managed.update",before,result)
        db.commit()
        return result

    @api.post("/api/admin/inference/webhook-managed-channels",status_code=201)
    def create(value:ManagedChannelEdit,actor:User=Depends(admin),db:Session=Depends(database))->ChannelView:
        return store_channel(db,actor,value)

    @api.patch("/api/admin/inference/webhook-managed-channels/{channel_id}")
    def update(channel_id:str,value:ManagedChannelEdit,actor:User=Depends(admin),db:Session=Depends(database))->ChannelView:
        return store_channel(db,actor,value,owned(db,actor,channel_id))

    @api.delete("/api/admin/inference/webhook-managed-channels/{channel_id}")
    def remove(channel_id:str,value:ChannelAction,actor:User=Depends(admin),db:Session=Depends(database))->dict[str,bool]:
        lock_access(db)
        lock_channels(db)
        row=owned(db,actor,channel_id)
        if row.version!=value.version:
            raise HTTPException(409,"settings_stale")
        audit(db,actor,"inference.webhook_managed.delete",managed_view(row),None)
        db.delete(row)
        db.commit()
        return {"deleted":True}

    @api.post("/api/admin/inference/webhook-channels/{name}/test",status_code=202)
    def test_channel(name:str,value:ChannelTest,actor:User=Depends(admin),db:Session=Depends(database))->DeliveryView:
        issuer=digest(actor.issuer)
        channels=sync_bindings(db,cfg,issuer)
        current=channels.get(name)
        if current is None:
            raise HTTPException(404,"unknown_channel")
        view,ref,_,_=current
        if view.version!=value.version or view.managed_id!=value.managed_id:
            raise HTTPException(409,"settings_stale")
        stamp=db.scalar(select(func.clock_timestamp()))
        if db.scalar(select(Delivery.id).where(Delivery.issuer_ref==issuer,Delivery.kind=="test",
                Delivery.channel==name,or_(Delivery.created_at>stamp-timedelta(seconds=30),
                    Delivery.status.in_(["pending","sending"]))).limit(1)):
            raise HTTPException(429,"webhook_test_rate_limited")
        if db.scalar(select(func.count()).select_from(Delivery).where(Delivery.issuer_ref==issuer,Delivery.kind=="test",
                or_(Delivery.created_at>stamp-timedelta(seconds=30),Delivery.status.in_(["pending","sending"]))))>=8:
            raise HTTPException(429,"webhook_test_rate_limited")
        payload={"version":1,"kind":"test","event_id":"test-"+secrets.token_hex(12),
            "service":"test","subject":"test","rule":"test_notification","severity":"test",
            "transition":"test","created_at":stamp.isoformat()}
        row=Delivery(issuer_ref=issuer,event_id=None,kind="test",channel=name,target_ref=ref,
            payload=payload,status="pending",attempts=0,created_at=stamp,next_attempt=stamp)
        db.add(row)
        audit(db,actor,"inference.webhook_channel.test",None,view)
        db.flush()
        result=delivery_view(row)
        db.commit()
        return result

    return api
