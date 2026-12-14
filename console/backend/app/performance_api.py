from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import RealtimeMcpCall, RealtimeResponse, RealtimeSession, User


class GatewayTimeline(BaseModel):
    input_ms: int | None
    endpoint_ms: int | None
    response_created_ms: int | None
    first_text_ms: int | None
    first_audio_ms: int | None
    response_end_ms: int | None


class NativeRequestTrace(BaseModel):
    request_ref: str
    stages: dict[str, dict[str, float | int | bool]]


class LocalTraceDetail(BaseModel):
    gateway: GatewayTimeline
    native_requests: list[NativeRequestTrace]
    native_requests_truncated: bool


class ResponseTrace(BaseModel):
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
    stages: dict[str, dict[str, float | int | bool]]
    trace_detail: LocalTraceDetail | None


class TracePage(BaseModel):
    model: str | None
    llm_model: str | None
    trace_enabled: bool
    mcp_trace_enabled: bool
    ready_at: datetime | None
    total: int
    items: list[ResponseTrace]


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


def visible_session(db, actor, session_id):
    if actor.status != "active":
        raise HTTPException(403, "active_required")
    scope = [User.issuer == actor.issuer, RealtimeSession.id == session_id]
    if actor.role != "admin":
        scope.append(RealtimeSession.user_id == actor.id)
    record = db.scalar(select(RealtimeSession).join(User, User.id == RealtimeSession.user_id).where(*scope))
    if not record:
        raise HTTPException(404, "session_missing")
    return record


def performance_router(database, current):
    api = APIRouter()

    @api.get("/api/me/sessions/{session_id}/responses")
    def traces(session_id: str, actor: User = Depends(current), db: Session = Depends(database),
               page: int = Query(1, ge=1, le=1000000)) -> TracePage:
        record = visible_session(db, actor, session_id)
        query = select(RealtimeResponse).where(RealtimeResponse.session_id == record.id)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        items = db.scalars(query.order_by(RealtimeResponse.started_at, RealtimeResponse.id)
                           .offset((page - 1) * 10).limit(10)).all()
        return TracePage(model=record.model, llm_model=record.llm_model, trace_enabled=record.trace_enabled,
                         mcp_trace_enabled=record.mcp_trace_enabled, ready_at=record.ready_at, total=total, items=items)

    @api.get("/api/me/sessions/{session_id}/mcp-calls")
    def mcp_calls(session_id: str, actor: User = Depends(current), db: Session = Depends(database),
                  page: int = Query(1, ge=1, le=1000000),
                  response_ref: str | None = Query(None, pattern=r'^[0-9a-f]{64}$')) -> McpCallPage:
        record = visible_session(db, actor, session_id)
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
