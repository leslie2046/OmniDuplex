from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import Application, ProviderAsrSample, RealtimeMcpCall, RealtimeResponse, RealtimeSession, User
from .performance import merge_stages, obj


class GatewayTimeline(BaseModel):
    input_ms: int | None
    endpoint_ms: int | None
    response_created_ms: int | None
    first_text_ms: int | None
    first_audio_ms: int | None
    response_end_ms: int | None


class StageMetadata(BaseModel):
    stages: dict[str, dict[str, float | int | bool]]

    @field_validator("stages", mode="before")
    @classmethod
    def allowlisted_metrics(cls, value):
        projected = {}
        merge_stages(projected, obj(value))
        return {stage: metrics for stage, metrics in projected.items() if metrics}


class NativeRequestTrace(StageMetadata):
    request_ref: str


class LocalTraceDetail(BaseModel):
    gateway: GatewayTimeline
    native_requests: list[NativeRequestTrace]
    native_requests_truncated: bool


class ResponseTrace(StageMetadata):
    model_config = ConfigDict(from_attributes=True)
    id: str
    input_ref: str | None
    origin: str | None
    started_at: datetime
    ended_at: datetime
    status: str
    ttft_ms: int | None
    ttfa_ms: int | None
    endpoint_to_audio_ms: int | None
    browser_packet_to_playback_ms: int | None
    browser_asr_to_playback_ms: int | None
    browser_endpoint_to_playback_ms: int | None
    input_tokens: int | None
    output_tokens: int | None
    token_source: str | None
    trace_detail: LocalTraceDetail | None


class SessionDetail(BaseModel):
    id: str
    app_id: str
    app_name: str | None
    source: Literal["browser", "sdk"]
    status: Literal["open", "ended", "failed"]
    started_at: datetime
    ready_at: datetime | None
    ended_at: datetime | None


class TracePage(BaseModel):
    model: str | None
    llm_model: str | None
    trace_enabled: bool
    mcp_trace_enabled: bool
    ready_at: datetime | None
    total: int
    items: list[ResponseTrace]


class AsrCallTrace(BaseModel):
    id: str
    input_ref: str | None
    observed_at: datetime
    status: Literal["unknown", "succeeded", "empty", "failed", "cancelled"]
    total_ms: int | None
    response_trace_observed: bool | None


class AsrCallPage(BaseModel):
    asr_model: str | None
    total: int
    items: list[AsrCallTrace]


class McpCallTrace(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    response_ref: str | None
    tool_name: str
    server_id: str
    tool_id: str
    started_at: datetime
    ended_at: datetime | None
    status: str
    queue_ms: int | None
    execution_ms: int | None
    total_ms: int | None


class McpCallPage(BaseModel):
    trace_enabled: bool
    total: int
    items: list[McpCallTrace]


def platform_trace_session(db, actor, session_id):
    if actor.status != "active":
        raise HTTPException(403, "active_required")
    scope = [User.issuer == actor.issuer, RealtimeSession.id == session_id]
    record = db.scalar(select(RealtimeSession).join(User, User.id == RealtimeSession.user_id).where(*scope))
    if not record:
        raise HTTPException(404, "session_missing")
    return record


def performance_router(database, current):
    api = APIRouter()

    @api.get("/api/me/sessions/{session_id}")
    def connection(session_id: str, actor: User = Depends(current), db: Session = Depends(database)) -> SessionDetail:
        record = platform_trace_session(db, actor, session_id)
        app_name = db.scalar(select(Application.name).where(Application.id == record.app_id,
                                                           Application.owner_id == record.user_id))
        state = ("open" if record.ended_at is None else
                 "ended" if record.end_reason in ("client_closed", "upstream_closed", "revoked") else "failed")
        return SessionDetail(id=record.id, app_id=record.app_id, app_name=app_name,
                             source=record.source, status=state, started_at=record.started_at,
                             ready_at=record.ready_at, ended_at=record.ended_at)

    @api.get("/api/me/sessions/{session_id}/responses")
    def traces(session_id: str, actor: User = Depends(current), db: Session = Depends(database),
               page: int = Query(1, ge=1, le=1000000)) -> TracePage:
        record = platform_trace_session(db, actor, session_id)
        query = select(RealtimeResponse).where(RealtimeResponse.session_id == record.id)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        items = db.scalars(query.order_by(RealtimeResponse.started_at, RealtimeResponse.id)
                           .offset((page - 1) * 10).limit(10)).all()
        return TracePage(model=record.model, llm_model=record.llm_model, trace_enabled=record.trace_enabled,
                         mcp_trace_enabled=record.mcp_trace_enabled, ready_at=record.ready_at, total=total, items=items)

    @api.get("/api/me/sessions/{session_id}/asr-calls")
    def asr_calls(session_id: str, actor: User = Depends(current), db: Session = Depends(database),
                  page: int = Query(1, ge=1, le=1000000)) -> AsrCallPage:
        record = platform_trace_session(db, actor, session_id)
        sample = ProviderAsrSample
        scope = sample.session_id == record.id
        linked = select(RealtimeResponse.id).where(
            RealtimeResponse.session_id == sample.session_id,
            RealtimeResponse.input_ref == sample.input_ref).correlate(sample).exists()
        total = db.scalar(select(func.count()).select_from(sample).where(scope))
        rows = db.execute(select(sample, linked.label("linked")).where(scope)
            .order_by(sample.observed_at, sample.id).offset((page-1)*10).limit(10)).all()
        items = [AsrCallTrace(id=row.id, input_ref=row.input_ref, observed_at=row.observed_at,
            status=row.status, total_ms=row.total_ms,
            response_trace_observed=bool(observed) if row.input_ref is not None else None)
            for row, observed in rows]
        return AsrCallPage(asr_model=record.asr_upstream_model, total=total, items=items)

    @api.get("/api/me/sessions/{session_id}/mcp-calls")
    def mcp_calls(session_id: str, actor: User = Depends(current), db: Session = Depends(database),
                  page: int = Query(1, ge=1, le=1000000),
                  response_ref: str | None = Query(None, pattern=r'^[0-9a-f]{64}$')) -> McpCallPage:
        record = platform_trace_session(db, actor, session_id)
        query = select(RealtimeMcpCall).where(RealtimeMcpCall.session_id == record.id)
        if response_ref is not None:
            if not db.scalar(select(RealtimeResponse.id).where(RealtimeResponse.session_id == record.id,
                                                                 RealtimeResponse.id == response_ref)):
                raise HTTPException(404, 'response_missing')
            query = query.where(RealtimeMcpCall.response_ref == response_ref)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        items = db.scalars(query.order_by(RealtimeMcpCall.started_at, RealtimeMcpCall.id)
                          .offset((page - 1) * 10).limit(10)).all()
        return McpCallPage(trace_enabled=record.mcp_trace_enabled, total=total, items=items)

    return api
