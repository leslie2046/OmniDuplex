from datetime import datetime
import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from pydantic import BaseModel, ConfigDict, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .access import now
from .session_history import ConnectionParameters
from .session_activity import sdk_display_user
from .models import Application, RealtimeMessage, RealtimeSharedMessage, ProviderAsrSample, RealtimeMcpCall, RealtimeResponse, RealtimeSession, RealtimeStageIO, RealtimeToolIO, User, Audit
from .performance import merge_stages, obj
from .stage_io import read as read_stage_io
from .tool_io import read as read_tool_io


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
    preflight_offset_ms: float | None = None


class SpeechTiming(BaseModel):
    source: Literal["speech"]
    audio_samples: int
    confirmed_ms: int = 0
    submit_ms: int | None = None
    commit_ms: int | None = None
    end_ms: int | None = None
    accepted_to_first_audio_ms: int | None = None
    accepted_to_last_audio_ms: int | None = None
    first_audio_ms: int | None
    last_audio_ms: int | None
    playback_ack_ms: int | None = None


class LocalTraceDetail(BaseModel):
    speech: SpeechTiming | None = None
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


class IgnoredJudge(BaseModel):
    duration_ms: float | None
    native_request: NativeRequestTrace | None = None


class HistoryMessage(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    role: Literal["user", "assistant"]
    observed_at: datetime
    content: str
    ignored_judge: IgnoredJudge | None = None
    source: Literal["speech"] | None = None


def history_messages(items, speech_ids):
    result = []
    for item in items:
        view = HistoryMessage.model_validate(item)
        if view.role == "assistant" and view.id in speech_ids:
            view.source = "speech"
        result.append(view)
    return result


class MessagePage(BaseModel):
    total: int
    items: list[HistoryMessage]


class SessionDetail(BaseModel):
    app_version: int
    user_username: str | None
    can_read_messages: bool
    model: str | None
    active: bool
    duration_seconds: int
    end_reason: str | None
    parameters: ConnectionParameters | None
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


class HistoryRound(BaseModel):
    group_id: str
    complete: bool
    responses: list[ResponseTrace]
    messages: list[HistoryMessage]
    calls: list[McpCallTrace]


def platform_trace_session(db, actor, session_id):
    if actor.status != "active":
        raise HTTPException(403, "active_required")
    scope = [User.issuer == actor.issuer, RealtimeSession.id == session_id]
    record = db.scalar(select(RealtimeSession).join(User, User.id == RealtimeSession.user_id).where(*scope))
    if not record:
        raise HTTPException(404, "session_missing")
    return record


def message_actor(record):
    return record.browser_user_id if record.browser_user_id is not None else record.user_id


class StageIOField(BaseModel):
    label: str
    value: str
    truncated: bool


class StageIOView(BaseModel):
    status: Literal["recorded", "partial", "unavailable"]
    fields: list[StageIOField]


class ToolIOField(StageIOField):
    redacted: bool


class ToolIOView(BaseModel):
    status: Literal["recorded", "partial", "unavailable"]
    fields: list[ToolIOField]


def performance_router(database, current, cfg):
    api = APIRouter()

    @api.get("/api/me/sessions/{session_id}")
    def connection(session_id: str, actor: User = Depends(current), db: Session = Depends(database)) -> SessionDetail:
        record = platform_trace_session(db, actor, session_id)
        app_name = db.scalar(select(Application.name).where(Application.id == record.app_id,
                                                           Application.owner_id == record.user_id))
        state = ("open" if record.ended_at is None else
                 "ended" if record.end_reason in ("client_closed", "upstream_closed", "revoked") else "failed")
        stamp = now()
        username = sdk_display_user(record)
        if record.source == "browser":
            username = db.scalar(select(User.username).where(
                User.id == message_actor(record), User.issuer == actor.issuer))
        return SessionDetail(id=record.id, app_id=record.app_id, app_name=app_name,
                             app_version=record.app_version, model=record.model, user_username=username,
                             active=not record.ended_at and bool(record.lease_until and record.lease_until > stamp),
                             duration_seconds=max(0, int(((record.ended_at or stamp)-record.started_at).total_seconds())),
                             end_reason=record.end_reason, parameters=record.connection_parameters,
                             can_read_messages=True,
                             source=record.source, status=state, started_at=record.started_at,
                             ready_at=record.ready_at, ended_at=record.ended_at)

    @api.get("/api/me/sessions/{session_id}/messages")
    def messages(session_id: str, response: Response, actor: User = Depends(current),
                 db: Session = Depends(database), page: int = Query(1, ge=1, le=1000000)) -> MessagePage:
        record = platform_trace_session(db, actor, session_id)
        response.headers["Cache-Control"] = "private, no-store"
        table = RealtimeSharedMessage if message_actor(record) != record.user_id else RealtimeMessage
        scope = table.session_id == record.id
        total = db.scalar(select(func.count()).select_from(table).where(scope))
        items = db.scalars(select(table).where(scope)
            .order_by(table.observed_at, table.id).offset((page-1)*20).limit(20)).all()
        speech_ids = set(db.scalars(select(RealtimeResponse.id).where(
            RealtimeResponse.session_id == record.id, RealtimeResponse.origin == "speech",
            RealtimeResponse.id.in_([item.id for item in items if item.role == "assistant"]))))
        result = MessagePage(total=total, items=history_messages(items, speech_ids))
        if items and message_actor(record) != actor.id:
            db.add(Audit(actor_id=actor.id, user_id=record.user_id, action="session.messages.read",
                         after=record.id, request_id=secrets.token_hex(16)))
            db.commit()
        return result

    @api.get("/api/me/sessions/{session_id}/stage-io/{request_ref}/{stage_id}")
    def stage_io(session_id: str, response: Response,
                 request_ref: str = Path(pattern=r"^[0-9a-f]{64}$"),
                 stage_id: str = Path(pattern=r"^(?:[0-9]|[12][0-9]|3[01])$"),
                 actor: User = Depends(current), db: Session = Depends(database)) -> StageIOView:
        record = platform_trace_session(db, actor, session_id)
        response.headers["Cache-Control"] = "private, no-store"
        row = db.get(RealtimeStageIO, (record.id, request_ref, stage_id))
        if row is None:
            return StageIOView(status="unavailable", fields=[])
        view = StageIOView.model_validate(read_stage_io(cfg, actor.issuer, row))
        if view.status != "unavailable":
            # Only identifiers and actor, never the contents, enter the audit.
            db.add(Audit(actor_id=actor.id, user_id=record.user_id, action="stage_io.read",
                         after=f"{record.id}/{request_ref}/{stage_id}", request_id=secrets.token_hex(16)))
            db.commit()
        return view

    @api.get("/api/me/sessions/{session_id}/tool-io/{request_id}")
    def tool_io(session_id: str, response: Response,
                request_id: str = Path(pattern=r"^[0-9a-f]{32}$"),
                actor: User = Depends(current), db: Session = Depends(database)) -> ToolIOView:
        record = platform_trace_session(db, actor, session_id)
        response.headers["Cache-Control"] = "private, no-store"
        row = db.get(RealtimeToolIO, (record.id, request_id))
        if row is None:
            return ToolIOView(status="unavailable", fields=[])
        view = ToolIOView.model_validate(read_tool_io(cfg, actor.issuer, row))
        if view.status != "unavailable":
            db.add(Audit(actor_id=actor.id, user_id=record.user_id, action="tool_io.read",
                         after=f"{record.id}/{request_id}", request_id=secrets.token_hex(16)))
            db.commit()
        return view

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

    @api.get("/api/me/sessions/{session_id}/history-round")
    def history_round(session_id: str, response: Response, actor: User = Depends(current), db: Session = Depends(database),
                      input_ref: str | None = Query(None, pattern=r'^[0-9a-f]{64}$'),
                      response_ref: str | None = Query(None, pattern=r'^[0-9a-f]{64}$')) -> HistoryRound:
        """Resolve only the current visible group, by exact stored identity."""
        record = platform_trace_session(db, actor, session_id)
        if bool(input_ref) == bool(response_ref):
            raise HTTPException(422, "one_group_ref_required")
        response.headers["Cache-Control"] = "private, no-store"
        scope = RealtimeResponse.session_id == record.id
        if response_ref:
            linked = db.scalar(select(RealtimeResponse).where(scope, RealtimeResponse.id == response_ref))
            if linked is not None:
                input_ref = linked.input_ref
        group_id = "input:" + input_ref if input_ref else "response:" + response_ref
        # Bound pathological tool chains; never show a partial aggregate as
        # complete. Existing paginated history remains a complete fallback.
        rows = list(db.scalars(select(RealtimeResponse).where(scope,
            RealtimeResponse.input_ref == input_ref if input_ref else RealtimeResponse.id == response_ref)
            .order_by(RealtimeResponse.started_at, RealtimeResponse.id).limit(65)).all())
        ids = [row.id for row in rows]
        calls = list(db.scalars(select(RealtimeMcpCall).where(
            RealtimeMcpCall.session_id == record.id, RealtimeMcpCall.response_ref.in_(ids))
            .order_by(RealtimeMcpCall.started_at, RealtimeMcpCall.id).limit(257)).all()) if record.mcp_trace_enabled and ids else []
        if len(rows) > 64 or len(calls) > 256:
            return HistoryRound(group_id=group_id, complete=False, responses=[], messages=[], calls=[])
        table = RealtimeSharedMessage if message_actor(record) != record.user_id else RealtimeMessage
        keys = [*ids, *([input_ref] if input_ref else [response_ref])]
        messages = list(db.scalars(select(table).where(table.session_id == record.id, table.id.in_(keys))
            .order_by(table.observed_at, table.id)).all())
        messages = history_messages(messages, {row.id for row in rows if row.origin == "speech"})
        if messages and message_actor(record) != actor.id:
            db.add(Audit(actor_id=actor.id, user_id=record.user_id, action="session.history.read",
                         after=record.id, request_id=secrets.token_hex(16)))
            db.commit()
        # A historical message-only orphan remains a message-only group.
        if not rows and not input_ref:
            group_id = "message:" + response_ref
        return HistoryRound(group_id=group_id, complete=True,
                            responses=rows, messages=messages, calls=calls)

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
