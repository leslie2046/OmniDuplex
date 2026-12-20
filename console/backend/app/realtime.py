import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response, WebSocket
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, or_, select
from sqlalchemy.orm import Session

from .access import digest, lock_access, now
from .api_binding import resolve
from .asr_binding import resolve_asr
from .tts_catalog import resolve_tts
from .config import Settings
from .models import Application, LoginSession, RealtimeTicket, User
from .protocol import AURA_MODEL, NATIVE_MODELS
from .service_maintenance import paused
from .gateway_routing import choose

TTL_SECONDS = 30


class TicketRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    app_id: str = Field(min_length=1, max_length=36)


def ticket_router(cfg: Settings, database, current):
    api = APIRouter()

    @api.post("/v1/realtime/tickets", status_code=204)
    def issue(value: TicketRequest, request: Request, user: User = Depends(current),
              db: Session = Depends(database)):
        if user.status != "active":
            raise HTTPException(403, "approval_required")
        app = db.scalar(select(Application).filter_by(id=value.app_id, owner_id=user.id))
        if not app:
            raise HTTPException(404, "app_missing")
        if not app.enabled:
            raise HTTPException(409, "app_disabled")
        if app.model not in NATIVE_MODELS:
            raise HTTPException(409, "unsupported_model")
        binding = resolve(db,cfg,app) if app.model == 'cascade' else None
        if app.provider_model_id is not None and not binding:
            raise HTTPException(409, 'api_model_unavailable')
        if app.asr_model_id and resolve_asr(db, cfg, app, binding) is None:
            raise HTTPException(409, 'api_asr_model_unavailable')
        if app.tts_model_id and resolve_tts(db, cfg, app, binding) is None:
            raise HTTPException(409, 'api_tts_model_unavailable')
        if app.model == AURA_MODEL and not cfg.upstreams_for(app.model):
            raise HTTPException(503, "aura_unavailable")

        if paused(db,cfg,app.model):
            raise HTTPException(503,"service_maintenance")
        _,error=choose(db,cfg,app.model,binding)
        if error in ("service_maintenance","no_healthy_instance"):
            raise HTTPException(503,error)

        # current holds the access lock. One outstanding ticket per browser session.
        sid = digest(request.cookies[cfg.cookie("session")])
        token = secrets.token_urlsafe(32)
        stamp = now()
        db.execute(delete(RealtimeTicket).where(or_(
            RealtimeTicket.expires <= stamp, RealtimeTicket.session_digest == sid)))
        db.add(RealtimeTicket(digest=digest(token), session_digest=sid, app_id=app.id,
                              app_version=app.version, expires=stamp + timedelta(seconds=TTL_SECONDS)))
        db.commit()
        response = Response(status_code=204)
        response.set_cookie(cfg.cookie("realtime"), token, max_age=TTL_SECONDS,
                            secure=cfg.secure, httponly=True, samesite="strict", path="/")
        return response

    return api


def consume_ticket(db: Session, cfg: Settings, socket: WebSocket) -> Application | None:
    """Call inside a fresh transaction and commit before accepting the socket."""
    if socket.headers.getlist("origin") != [cfg.origin]:
        return None
    token = socket.cookies.get(cfg.cookie("realtime"))
    session = socket.cookies.get(cfg.cookie("session"))
    if not token or not session:
        return None
    lock_access(db)
    stamp = now()
    sid = digest(session)
    ticket = db.execute(delete(RealtimeTicket).where(
        RealtimeTicket.digest == digest(token), RealtimeTicket.session_digest == sid,
    ).returning(RealtimeTicket.app_id, RealtimeTicket.app_version, RealtimeTicket.expires)).one_or_none()
    if not ticket or ticket.expires <= stamp:
        return None
    return db.scalar(select(Application).join(User, User.id == Application.owner_id)
                     .join(LoginSession, LoginSession.user_id == User.id).where(
                         Application.id == ticket.app_id, Application.version == ticket.app_version,
                         Application.enabled, Application.model.in_(NATIVE_MODELS),
                         LoginSession.digest == sid, LoginSession.expires > stamp,
                         User.status == "active", User.issuer == cfg.oidc_issuer))
