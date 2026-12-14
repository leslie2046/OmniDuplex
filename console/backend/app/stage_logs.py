"""On-demand diagnostic logs. Never persist the returned contents."""
import asyncio
import json
import secrets
from datetime import datetime, timezone
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.orm import Session

from .inference_runtime import PROFILES, probe
from .models import Audit, User

ROOT = "/api/admin/inference/stage-logs"
MAX_RESPONSE_BYTES = 262144
Service = Literal["head","asr","judge","llm","llm-api","talker","code2wav"]


class LogRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    monitor_id: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    service: Service
    replica: str = Field(pattern=r"^[0-9a-f]{12}$")
    lines: Literal[50,100,200] = 100


class LogPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: Literal[1]
    service: Service
    replica: str = Field(pattern=r"^[0-9a-f]{12}$")
    lines: list[str] = Field(max_length=200)
    truncated: bool
    sampled_at: datetime

    @model_validator(mode="after")
    def bounded(self):
        if self.sampled_at.utcoffset() is None:
            raise ValueError("Invalid log timestamp")
        if any(len(line)>2048 or any(not ch.isprintable() and ch!="\t" for ch in line)
               for line in self.lines):
            raise ValueError("Invalid log line")
        if sum(len(line.encode("utf-8")) for line in self.lines)>65536:
            raise ValueError("Oversized log")
        return self


async def fetch_logs(connection,value,client):
    path=f"/logs/{value.service}/{value.replica}/{value.lines}"
    try:
        async with asyncio.timeout(16):
            async with client.stream("GET",connection.endpoint+path,
                    headers={"Authorization":"Bearer "+connection.token.get_secret_value(),
                             "Accept":"application/json","Accept-Encoding":"identity"}) as response:
                if (response.status_code!=200 or
                        response.headers.get("Content-Encoding","identity").lower()!="identity"):
                    return None
                raw=bytearray()
                async for chunk in response.aiter_bytes():
                    if len(raw)+len(chunk)>MAX_RESPONSE_BYTES:
                        return None
                    raw.extend(chunk)
                result=LogPreview.model_validate_json(raw)
                age=(datetime.now(timezone.utc)-result.sampled_at).total_seconds()
                if (result.service!=value.service or result.replica!=value.replica
                        or len(result.lines)>value.lines or not -10<=age<=60):
                    return None
                return result
    except (httpx.HTTPError,TimeoutError,ValidationError,ValueError,RecursionError):
        return None


def log_router(cfg,database,admin):
    api=APIRouter()

    @api.get(ROOT+"/targets")
    def targets(actor: User=Depends(admin)) -> list[str]:
        return sorted(name for name,control in cfg.stage_controls.items()
                      if control.allow_logs and name in cfg.inference_monitors)

    @api.post(ROOT)
    async def logs(value: LogRequest,response: Response,actor: User=Depends(admin),
                   db: Session=Depends(database)) -> LogPreview:
        connection=cfg.stage_controls.get(value.monitor_id)
        monitor=cfg.inference_monitors.get(value.monitor_id)
        if (not connection or not connection.allow_logs or not monitor
                or value.service not in PROFILES[monitor.profile]):
            raise HTTPException(409,"logs_not_configured")
        # Record the authorized access attempt before any remote call. No
        # contents, endpoints, credentials, or upstream error text in audit.
        actor_id=actor.id
        request_id=secrets.token_hex(16)
        db.add(Audit(actor_id=actor_id,user_id=actor_id,action="inference.stage_logs.request",
            after=json.dumps(value.model_dump()),request_id=request_id))
        db.commit()
        # Release the access advisory lock before network I/O.
        result=None
        code="stale_target"
        async with httpx.AsyncClient(timeout=2,follow_redirects=False,trust_env=False) as client:
            observed=await probe(value.monitor_id,monitor,client)
        snap=observed.snapshot
        if (observed.status=="ok" and snap is not None and snap.docker_status=="ok"
                and any(stage.service==value.service and any(r.id==value.replica for r in stage.replicas)
                        for stage in snap.stages)):
            code="logs_unavailable"
            async with httpx.AsyncClient(timeout=15,follow_redirects=False,trust_env=False) as client:
                result=await fetch_logs(connection,value,client)
        # A distinct result record associates the observation with its intent.
        db.add(Audit(actor_id=actor_id,user_id=actor_id,action="inference.stage_logs.observe",
            after=json.dumps({"request_id":request_id,"status":"returned" if result is not None else code}),
            request_id=secrets.token_hex(16)))
        db.commit()
        if result is None:
            raise HTTPException(409 if code=="stale_target" else 502,code)
        response.headers["Cache-Control"]="no-store"
        return result

    return api
