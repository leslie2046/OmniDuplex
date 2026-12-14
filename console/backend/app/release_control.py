"""Fixed release control protocol. No user-supplied URLs or image references."""
import asyncio
from datetime import datetime
from typing import Literal

import httpx
from fastapi import HTTPException
from pydantic import BaseModel,ConfigDict,Field,ValidationError

from .access import digest
from .models import Audit,StageOperation
from .service_maintenance import (maintenance_ready,operation_target_ref,
    paused,unresolved_operations)
from .gateway_routing import healthy_peer
from .probe_guard import probe_running
from .stage_operations import apply,now
import json
import secrets


class ReleaseStatus(BaseModel):
    model_config=ConfigDict(extra="forbid",strict=True)
    version:Literal[1]
    profile:Literal["aura","cascade_judge_9b"]
    release_ref:str=Field(pattern=r"^[a-f0-9]{64}$")
    image_id:str=Field(pattern=r"^sha256:[a-f0-9]{64}$")
    replica:str=Field(pattern=r"^[a-f0-9]{12}$")
    started_at:datetime
    installed:bool


def release_ref(image):
    return digest("release:"+image)


async def release_status(connection):
    if not connection.allow_release:
        return None
    try:
        async with asyncio.timeout(5):
            async with httpx.AsyncClient(timeout=4,follow_redirects=False,trust_env=False) as client:
                async with client.stream("GET",connection.endpoint+"/release",
                        headers={"Authorization":"Bearer "+connection.token.get_secret_value(),
                                 "Accept-Encoding":"identity","Accept":"application/json"}) as response:
                    if response.status_code!=200 or response.headers.get("Content-Encoding","identity").lower()!="identity":
                        return None
                    data=bytearray()
                    async for chunk in response.aiter_bytes():
                        data.extend(chunk)
                        if len(data)>4096:
                            return None
                    result=ReleaseStatus.model_validate_json(data)
                    return result if result.started_at.utcoffset() is not None else None
    except (httpx.HTTPError,TimeoutError,ValidationError,ValueError,RecursionError):
        return None


def matches(cfg,name,status,expected):
    return bool(status and status.profile==cfg.inference_monitors[name].profile
                and status.release_ref==expected and cfg.stage_controls[name].allow_release)


async def submit_release(cfg,db,actor,job,name,head,status,remote):
    monitor=cfg.inference_monitors[name]
    expected=job.plan[job.cursor]["release_ref"]
    if not matches(cfg,name,status,expected):
        raise HTTPException(409,"release_not_prepared")
    if (status.replica!=head.id or status.started_at!=head.started_at
            or not maintenance_ready(db,cfg,monitor) or paused(db,cfg,job.service)
            or not healthy_peer(db,cfg,job.service,monitor.gateway_upstream)
            or probe_running(db,cfg) or unresolved_operations(db,cfg,job.service)):
        raise HTTPException(409,"release_precondition_failed")
    row=StageOperation(issuer_ref=job.issuer_ref,id=job.operation_id,actor_id=actor.id,
        monitor_id=name,target_ref=operation_target_ref(cfg,name),service="release",
        replica=head.id,started_at=head.started_at,state="submitting",code=None,
        created_at=now(),updated_at=now())
    db.add(row)
    db.add(Audit(actor_id=actor.id,user_id=actor.id,action="inference.release.request",
        after=json.dumps(dict(id=row.id,monitor_id=name,release_ref=expected,replica=head.id)),
        request_id=secrets.token_hex(16)))
    db.commit()
    result=await remote(cfg.stage_controls[name],"POST","/upgrade",dict(id=row.id,service="release",
        replica=head.id,started_at=head.started_at.isoformat(),confirm=True,release_ref=expected))
    return apply(db,row,result)
