from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .models import RealtimeResponse, RealtimeSession, User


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
    input_tokens: int | None
    output_tokens: int | None
    token_source: str | None
    stages: dict[str, dict[str, float | int | bool]]


class TracePage(BaseModel):
    model: str | None
    llm_model: str | None
    trace_enabled: bool
    ready_at: datetime | None
    total: int
    items: list[ResponseTrace]


def performance_router(database, current):
    api = APIRouter()

    @api.get("/api/me/sessions/{session_id}/responses")
    def traces(session_id: str, actor: User = Depends(current), db: Session = Depends(database),
               page: int = Query(1, ge=1, le=1000000)) -> TracePage:
        if actor.status != "active":
            raise HTTPException(403, "active_required")
        scope = [User.issuer == actor.issuer, RealtimeSession.id == session_id]
        if actor.role != "admin":
            scope.append(RealtimeSession.user_id == actor.id)
        record = db.scalar(select(RealtimeSession).join(User, User.id == RealtimeSession.user_id).where(*scope))
        if not record:
            raise HTTPException(404, "session_missing")
        query = select(RealtimeResponse).where(RealtimeResponse.session_id == record.id)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        items = db.scalars(query.order_by(RealtimeResponse.started_at, RealtimeResponse.id)
                           .offset((page - 1) * 10).limit(10)).all()
        return TracePage(model=record.model, llm_model=record.llm_model, trace_enabled=record.trace_enabled,
                         ready_at=record.ready_at, total=total, items=items)

    return api
