"""Administrative settings and metadata-only audit queries."""
from datetime import date, datetime
from typing import Literal
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session, aliased

from .access import account_label, now
from .models import Audit, McpServer, PlatformSettings, User
from .lifecycle import active_count, limits
from .console_time import ConsoleTimeZone, ConsoleZoneOption, check_zone_change, configured_zone, date_bounds, zone_info, zone_options


def effective(db, cfg):
    row = db.get(PlatformSettings, cfg.oidc_issuer)
    return (row.site_name, row.auto_approve, row.version) if row else ("OmniDuplex", cfg.auto_approve, 0)


class SettingsEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=0, strict=True)
    site_name: str = Field(min_length=1, max_length=48)
    auto_approve: bool = Field(strict=True)
    time_zone: ConsoleTimeZone | None = None
    max_sessions: int | None = Field(default=None, ge=0, le=10000, strict=True)
    retention_days: int | None = Field(default=None, ge=0, le=3650, strict=True)
    confirm_retention: bool = Field(default=False, strict=True)

    @field_validator("site_name")
    @classmethod
    def clean_name(cls, value):
        value = value.strip()
        if not value or not value.isprintable():
            raise ValueError("invalid site name")
        return value


class SettingsView(SettingsEdit):
    time_zone: ConsoleTimeZone
    time_zones: list[ConsoleZoneOption]
    max_sessions: int
    retention_days: int
    active_sessions: int
    session_hours: int
    secure: bool
    cascade_configured: bool
    aura_configured: bool
    mcp_executor_enabled: bool
    provider_connections: int  # Legacy response field for deployment-supplied connections.
    mcp_connections: int


class BrandingView(BaseModel):
    site_name: str


class AuditRow(BaseModel):
    request_id: str
    actor_id: int | None
    actor_name: str | None
    actor_username: str | None = None
    user_id: int
    user_name: str
    user_username: str | None = None
    action: str
    target: str
    result: str
    before: str | None
    after: str
    created_at: datetime


class AuditPage(BaseModel):
    items: list[AuditRow]
    total: int


def platform_router(cfg, database, admin):
    api = APIRouter()

    def settings_view(db):
        name, approval, version = effective(db, cfg)
        maximum, retention = limits(db, cfg)
        return SettingsView(site_name=name, auto_approve=approval, version=version,
            time_zone=configured_zone(db, cfg.oidc_issuer), time_zones=zone_options(db),
            max_sessions=maximum, retention_days=retention, active_sessions=active_count(db, cfg),
            session_hours=cfg.session_hours, secure=cfg.secure,
            cascade_configured=bool(cfg.upstreams_for('cascade')), aura_configured=bool(cfg.upstreams_for('aura')),
            mcp_executor_enabled=cfg.mcp_executor_enabled,
            provider_connections=0, mcp_connections=db.scalar(select(func.count()).select_from(McpServer).where(
                McpServer.issuer == cfg.oidc_issuer, McpServer.connection_ciphertext.is_not(None))))

    @api.get("/api/branding")
    def branding(db: Session = Depends(database)) -> BrandingView:
        return {"site_name": effective(db, cfg)[0]}

    @api.get("/api/admin/settings")
    def settings(actor: User = Depends(admin), db: Session = Depends(database)) -> SettingsView:
        return settings_view(db)

    @api.patch("/api/admin/settings")
    def save_settings(value: SettingsEdit, actor: User = Depends(admin), db: Session = Depends(database)) -> SettingsView:
        # current() already holds the transaction-wide access lock, shared with OIDC registration.
        old_name, old_approval, version = effective(db, cfg)
        if version != value.version:
            raise HTTPException(409, "settings_stale")
        old_max, old_days = limits(db, cfg)
        old_zone = configured_zone(db, cfg.oidc_issuer)
        zone = value.time_zone or old_zone
        check_zone_change(db, old_zone, zone)
        maximum = old_max if value.max_sessions is None else value.max_sessions
        days = old_days if value.retention_days is None else value.retention_days
        if days and (not old_days or days < old_days) and not value.confirm_retention:
            raise HTTPException(422, "retention_confirmation_required")
        if (old_name, old_approval, old_max, old_days, old_zone) != (value.site_name, value.auto_approve, maximum, days, zone):
            row = db.get(PlatformSettings, cfg.oidc_issuer)
            if not row:
                row = PlatformSettings(issuer=cfg.oidc_issuer, version=0)
                db.add(row)
            row.site_name, row.auto_approve = value.site_name, value.auto_approve
            row.max_sessions, row.retention_days = maximum, days
            row.time_zone = zone
            row.version = version + 1
            # No arbitrary administrator-entered strings in audit.
            before = "auto_approve=" + str(old_approval).lower()
            after = "auto_approve=" + str(value.auto_approve).lower()
            if (old_max, old_days) != (maximum, days):
                before += f"; max_sessions={old_max}; retention_days={old_days}"
                after += f"; max_sessions={maximum}; retention_days={days}"
            if old_name != value.site_name:
                after += "; site_name_changed"
            if old_zone != zone:
                before += f"; time_zone={old_zone}"
                after += f"; time_zone={zone}"
            db.add(Audit(actor_id=actor.id, user_id=actor.id, action="settings.update",
                         before=before, after=after, request_id=secrets.token_hex(16)))
            db.commit()
        return settings_view(db)

    @api.get("/api/admin/audit")
    def audit(actor: User = Depends(admin), db: Session = Depends(database),
              q: str = Query("", max_length=100), action: str | None = Query(None, max_length=80),
              result: Literal["success", "denied"] | None = None,
              start: date | None = None, end: date | None = None,
              page: int = Query(1, ge=1, le=1000000)) -> AuditPage:
        zone = zone_info(configured_zone(db, actor.issuer))
        _, _, lower, upper = date_bounds(start, end, now(), zone)
        operator = aliased(User)
        query = (select(Audit, User.name, operator.name, User.username, operator.username)
                 .join(User, User.id == Audit.user_id)
                 .outerjoin(operator, (operator.id == Audit.actor_id) & (operator.issuer == actor.issuer))
                 .where(User.issuer == actor.issuer, Audit.created_at >= lower, Audit.created_at < upper))
        if result:
            query = query.where(Audit.result == result)
        if action:
            query = query.where(Audit.action == action)
        if term := q.strip():
            query = query.where(or_(User.name.icontains(term, autoescape=True),
                operator.name.icontains(term, autoescape=True), User.username.icontains(term, autoescape=True),
                operator.username.icontains(term, autoescape=True), Audit.action.icontains(term, autoescape=True),
                Audit.after.icontains(term, autoescape=True), Audit.request_id.icontains(term, autoescape=True),
                cast(Audit.user_id, String).icontains(term, autoescape=True),
                cast(Audit.actor_id, String).icontains(term, autoescape=True)))
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(Audit.id.desc()).offset((page - 1) * 10).limit(10))
        items = []
        for row, user_name, actor_name, username, actor_username in rows:
            if row.action.startswith(("app.", "key.", "mcp.", "provider.")):
                target = row.after.split(" ", 1)[0]
            elif row.action == "settings.update":
                target = "平台设置"
            elif row.result == "denied":
                target = "管理接口"
            else:
                target = account_label(username, row.user_id)
            items.append(AuditRow(request_id=row.request_id, actor_id=row.actor_id, actor_name=actor_name, actor_username=actor_username,
                user_id=row.user_id, user_name=user_name, user_username=username, action=row.action, target=target, result=row.result,
                before=row.before, after=row.after, created_at=row.created_at))
        return AuditPage(items=items, total=total)

    return api
