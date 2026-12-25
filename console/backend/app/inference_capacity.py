"""Console administrator access to the matching Node Agent capacity record."""
import asyncio
import json
import logging
import secrets
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from .models import Audit

Service = Literal['head', 'asr', 'judge', 'llm', 'talker', 'code2wav', 'asr-api', 'llm-api', 'tts-api']
ROOT = '/api/admin/inference/capacity'
log = logging.getLogger(__name__)
CONFLICT_CODES = {'stale_capacity_revision','capacity_readback_unavailable','maintenance_in_progress','operation_in_progress','maintenance_lock_unavailable','invalid_capacity_request'}
SAVE_CODES = {'capacity_storage_unavailable','capacity_save_unconfirmed'}


class CapacityWrite(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    service: Service
    value: int = Field(ge=1, le=1024)
    revision: int = Field(ge=0, lt=2**53)


class CapacityRow(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    service: Service
    startup: int | None = Field(ge=1, le=1024)
    effective: int | None = Field(ge=1, le=1024)
    loaded_revision: int | None = Field(ge=0, lt=2**53)
    maximum: Literal[128, 1024]
    editable: bool

    @model_validator(mode='after')
    def coherent(self):
        if (self.editable != (self.effective is not None and self.loaded_revision is not None)
                or any(v is not None and v > self.maximum for v in (self.startup, self.effective))):
            raise ValueError('Invalid capacity row')
        return self


class CapacityView(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid')
    project: str = Field(pattern=r'^[a-z0-9][a-z0-9_-]{0,63}$')
    profile: Literal['aura', 'cascade_judge_9b', 'cascade_shared']
    revision: int = Field(ge=0, lt=2**53)
    rows: list[CapacityRow] = Field(max_length=9)

    @model_validator(mode='after')
    def coherent(self):
        if len({r.service for r in self.rows}) != len(self.rows) or any(
                r.loaded_revision is not None and r.loaded_revision > self.revision for r in self.rows):
            raise ValueError('Invalid capacity revision')
        return self


def connection(cfg, monitor_id):
    monitor, control = cfg.inference_monitors.get(monitor_id), cfg.stage_controls.get(monitor_id)
    if not control or not monitor or monitor.profile == 'e2e':
        raise HTTPException(404, 'capacity_unavailable')
    m, c = urlsplit(monitor.endpoint), urlsplit(control.endpoint)
    project = c.path.removesuffix('/v1/control').removeprefix('/projects/')
    # Strictly match the two private project endpoints; do not assume a legacy
    # unscoped monitor or similar name refers to the same Compose instance.
    if (not project or not c.path.startswith('/projects/') or
            (m.scheme,m.netloc,m.path.removesuffix('/v1/monitor/snapshot')) !=
            (c.scheme,c.netloc,c.path.removesuffix('/v1/control'))):
        raise HTTPException(409, 'capacity_project_mismatch')
    return monitor, control, project


async def remote(cfg, mid, body=None):
    monitor, control, project = connection(cfg, mid)
    try:
        async with asyncio.timeout(5):
            async with httpx.AsyncClient(timeout=4, trust_env=False, follow_redirects=False) as client:
                async with client.stream('POST' if body else 'GET', control.endpoint + '/capacity',
                    headers={'Authorization':'Bearer '+control.token.get_secret_value(), 'Accept-Encoding':'identity'},
                    json=body.model_dump() if body else None) as response:
                    if response.headers.get('Content-Encoding','identity').lower() != 'identity':
                        raise ValueError()
                    raw=bytearray()
                    async for chunk in response.aiter_bytes():
                        raw.extend(chunk)
                        if len(raw)>8192:
                            raise ValueError()
                    if response.status_code != 200:
                        try:
                            error=json.loads(raw)
                            code=error.get('code') if isinstance(error,dict) else None
                        except (ValueError,UnicodeError):
                            code=None
                        if response.status_code==409:
                            raise HTTPException(409,code if isinstance(code,str) and code in CONFLICT_CODES else 'capacity_unavailable')
                        if body and response.status_code==503 and isinstance(code,str) and code in SAVE_CODES:
                            raise HTTPException(503,code)
                        # Do not forward arbitrary upstream messages or assume
                        # that HTTP failure means a requested write was not applied.
                        raise HTTPException(502,'capacity_save_unconfirmed' if body else 'capacity_unavailable')
        result=CapacityView.model_validate_json(raw)
        if result.project != project or result.profile not in (monitor.profile, 'cascade_shared' if monitor.profile=='cascade_judge_9b' else monitor.profile):
            raise ValueError()
        return result
    except (httpx.HTTPError, TimeoutError, ValidationError, ValueError) as exc:
        if body:
            log.warning("capacity_save_unconfirmed reason=%s",type(exc).__name__)
        raise HTTPException(502, 'capacity_save_unconfirmed' if body else 'capacity_unavailable') from None


def capacity_router(cfg, database, admin):
    router=APIRouter(prefix=ROOT)

    @router.get('/{monitor_id}', response_model=CapacityView)
    async def get(monitor_id:str, actor=Depends(admin)):
        return await remote(cfg, monitor_id)

    @router.post('/{monitor_id}', response_model=CapacityView)
    async def save(monitor_id:str, value:CapacityWrite, db=Depends(database), actor=Depends(admin)):
        result=await remote(cfg, monitor_id, value)
        db.add(Audit(actor_id=actor.id, user_id=actor.id, action='inference.capacity.save',
            after=json.dumps({'monitor':monitor_id,'service':value.service,'value':value.value,'revision':result.revision}),
            request_id=secrets.token_hex(16)))
        db.commit()
        return result
    return router
