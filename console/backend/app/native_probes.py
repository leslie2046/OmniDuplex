"""Administrator-triggered bounded synthetic generation on a drained endpoint.

No client-supplied prompt, URL, model, tool or credential is forwarded. The
target stays paused throughout the test, and the result is not a route health
sample or automatic permission to reopen admission.
"""
import asyncio
import base64
import binascii
import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime,timedelta
from typing import Literal
from urllib.parse import urlencode

from fastapi import APIRouter,Depends,HTTPException
from pydantic import BaseModel,ConfigDict,Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from .access import digest
from .gateway_routing import database_now
from .models import Audit,NativeProbe,User
from .probe_guard import probe_running,probe_identity
from .rolling_guard import require_no_rolling
from .protocol import NATIVE_MODELS
from .service_maintenance import maintenance_ready,unresolved_operations

ROOT="/api/admin/inference/native-probes"
TIMEOUT=30
# Leave time for socket close and native idle cleanup if the API worker dies.
GUARD_SECONDS=180
COOLDOWN_SECONDS=30
Mode=Literal["text","text_audio"]


class ProbeRequest(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    id:str=Field(pattern=r"^[0-9a-f]{32}$")
    mode:Mode
    confirm:Literal[True]


class ProbeView(BaseModel):
    monitor_id:str
    id:str
    mode:Mode
    state:Literal["running","passed","failed","unknown"]
    code:str|None
    started_at:datetime
    finished_at:datetime|None
    ttft_ms:int|None
    ttfa_ms:int|None
    total_ms:int|None


class ProbeSocket(connect):
    def process_redirect(self,exc):
        return exc


@dataclass(frozen=True)
class Result:
    code:str
    ttft_ms:int|None=None
    ttfa_ms:int|None=None
    total_ms:int|None=None


def identity(name,monitor):
    return probe_identity(name,monitor)


def supported(cfg, monitor):
    # Hosted-only Heads still require the existing signed provider probe.
    return monitor.gateway_upstream is not None and monitor.gateway_upstream in cfg.upstreams_for(monitor.service)


def view(row,stamp):
    expired=row.state=="running" and row.deadline<=stamp
    return ProbeView(monitor_id=row.monitor_id,id=row.id,mode=row.mode,
        state="unknown" if expired else row.state,code="worker_interrupted" if expired else row.code,
        started_at=row.started_at,finished_at=row.finished_at,
        ttft_ms=row.ttft_ms,ttfa_ms=row.ttfa_ms,total_ms=row.total_ms)


async def generate(endpoint,model,mode):
    marker="OD"+secrets.token_hex(3).upper()
    start=None
    first_text=first_audio=None
    output=""
    audio_bytes=0
    def elapsed():
        return round((time.monotonic()-start)*1000) if start is not None else None
    def result(code):
        return Result(code,first_text,first_audio,elapsed())
    async def send(ws,kind,**fields):
        await ws.send(json.dumps(dict(type=kind,event_id=secrets.token_hex(16),**fields)))
    async def receive(ws):
        msg=json.loads(await ws.recv())
        if not isinstance(msg,dict) or not isinstance(msg.get("type"),str):
            raise ValueError("Invalid event")
        return msg
    try:
        async with asyncio.timeout(TIMEOUT):
            query=urlencode(dict(model=model,duplex=1,autostart=0))
            async with ProbeSocket(endpoint+"?"+query,proxy=None,open_timeout=5,close_timeout=1,
                                   max_size=262144,max_queue=8) as ws:
                await send(ws,"session.update",session={
                    "model":model,"modalities":["text","audio"] if mode=="text_audio" else ["text"],
                    "instructions":"Return only the exact identifier the user requests. No tools.",
                    "tools":[],"input_audio_format":"pcm16","output_audio_format":"pcm16",
                    "sample_rate_hz":16000,"turn_detection":None,"extra_body":{"auto_response":False}})
                for _ in range(64):
                    msg=await receive(ws)
                    if msg["type"]=="error":
                        return result("native_error")
                    if msg["type"]=="session.created":
                        break
                else:
                    return result("handshake_missing")
                start=time.monotonic()
                await send(ws,"conversation.item.create",item={
                    "id":"item_"+secrets.token_hex(16),"type":"message","role":"user",
                    "content":[{"type":"input_text","text":"Return this identifier exactly: "+marker}]})
                await send(ws,"response.create")
                for _ in range(512):
                    msg=await receive(ws)
                    kind=msg["type"]
                    if kind=="error":
                        return result("native_error")
                    if kind=="response.listen":
                        return result("no_response")
                    if kind in ("response.output_text.delta","response.text.delta",
                                "response.output_audio_transcript.delta","response.audio_transcript.delta"):
                        delta=msg.get("delta")
                        if isinstance(delta,str) and delta:
                            if first_text is None and delta.strip():
                                first_text=elapsed()
                            output+=delta
                            if len(output)>4096:
                                return result("output_limit")
                    elif kind in ("response.output_audio.delta","response.audio.delta"):
                        delta=msg.get("delta") or msg.get("audio")
                        if isinstance(delta,str) and delta:
                            pcm=base64.b64decode(delta,validate=True)
                            if len(pcm)%2:
                                return result("invalid_audio")
                            if pcm and first_audio is None:
                                first_audio=elapsed()
                            audio_bytes+=len(pcm)
                            if audio_bytes>2097152:
                                return result("output_limit")
                    elif kind=="response.done":
                        response=msg.get("response")
                        if not isinstance(response,dict) or response.get("status")!="completed":
                            return result("incomplete")
                        if marker not in output or first_text is None:
                            return result("unexpected_text")
                        if mode=="text_audio" and not audio_bytes:
                            return result("missing_audio")
                        return result("ok")
                return result("event_limit")
    except TimeoutError:
        return result("timeout")
    except (OSError,WebSocketException):
        return result("connection_failed")
    except (ValueError,TypeError,RecursionError,binascii.Error):
        return result("invalid_event")


async def run_probe(cfg,db,actor,monitor_id,value,*,rolling=False):
    monitor=cfg.inference_monitors.get(monitor_id)
    if not monitor or not supported(cfg, monitor):
        raise HTTPException(404,"probe_unconfigured")
    key=(digest(cfg.oidc_issuer),monitor_id)
    target=identity(monitor_id,monitor)
    stamp=database_now(db)
    row=db.get(NativeProbe,key)
    if row and row.id==value.id:
        if (row.actor_id,row.target_ref,row.mode)!=(actor.id,target,value.mode):
            raise HTTPException(409,"idempotency_conflict")
        return view(row,stamp)
    if not rolling:
        require_no_rolling(db,cfg)
    if not maintenance_ready(db,cfg,monitor):
        raise HTTPException(409,"maintenance_draining")
    if unresolved_operations(db,cfg,monitor.service):
        raise HTTPException(409,"maintenance_operation_unresolved")
    if probe_running(db,cfg):
        raise HTTPException(409,"probe_in_progress")
    if row and stamp<row.started_at+timedelta(seconds=COOLDOWN_SECONDS):
        raise HTTPException(409,"probe_cooldown")
    if row is None:
        row=NativeProbe(issuer_ref=key[0],monitor_id=monitor_id)
        db.add(row)
    row.id=value.id
    row.target_ref=target
    row.actor_id=actor.id
    row.mode=value.mode
    row.state="running"
    row.code=None
    row.started_at=stamp
    row.deadline=stamp+timedelta(seconds=GUARD_SECONDS)
    row.finished_at=row.ttft_ms=row.ttfa_ms=row.total_ms=None
    db.add(Audit(actor_id=actor.id,user_id=actor.id,action="inference.probe.request",
        after=json.dumps(dict(id=value.id,monitor_id=monitor_id,mode=value.mode)),request_id=secrets.token_hex(16)))
    # Commit the guard before contacting Native, release the global access lock.
    db.commit()
    outcome=await generate(monitor.gateway_upstream,NATIVE_MODELS[monitor.service],value.mode)
    row=db.scalar(select(NativeProbe).where(NativeProbe.issuer_ref==key[0],
        NativeProbe.monitor_id==monitor_id).with_for_update().execution_options(populate_existing=True))
    stamp=database_now(db)
    if row.id==value.id and row.state=="running" and stamp<row.deadline:
        row.state="passed" if outcome.code=="ok" else "failed"
        row.code=outcome.code
        row.finished_at=stamp
        row.ttft_ms=outcome.ttft_ms
        row.ttfa_ms=outcome.ttfa_ms
        row.total_ms=outcome.total_ms
        db.add(Audit(actor_id=actor.id,user_id=actor.id,action="inference.probe.observe",
            after=json.dumps(dict(id=value.id,monitor_id=monitor_id,state=row.state,code=row.code)),
            request_id=secrets.token_hex(16)))
        db.commit()
    return view(row,stamp)



def native_probe_router(cfg,database,admin):
    api=APIRouter()

    @api.get(ROOT)
    def inventory(actor:User=Depends(admin),db:Session=Depends(database))->list[ProbeView]:
        stamp=database_now(db)
        rows=db.scalars(select(NativeProbe).where(NativeProbe.issuer_ref==digest(cfg.oidc_issuer)))
        return [view(row,stamp) for row in rows
            if (monitor:=cfg.inference_monitors.get(row.monitor_id)) and supported(cfg, monitor)
            and row.target_ref==identity(row.monitor_id,monitor)]

    @api.post(ROOT+"/{monitor_id}")
    async def run(monitor_id:str,value:ProbeRequest,actor:User=Depends(admin),
                  db:Session=Depends(database))->ProbeView:
        return await run_probe(cfg,db,actor,monitor_id,value)

    return api
