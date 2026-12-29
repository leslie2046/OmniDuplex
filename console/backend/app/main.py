import secrets
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Literal

import httpx
import jwt
from authlib.integrations.base_client.errors import OAuthError
from authlib.oauth2 import OAuth2Error
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import case, create_engine, delete, event, func, or_, select
from sqlalchemy.orm import Session, aliased

from .access import digest, identity, lock_access, now, record, revoke, snapshot
from .apps import router, revoke_owner_keys
from .config import Settings
from .logging_filters import configure_connection_logging
from .dashboard import dashboard_router
from .performance_api import performance_router
from .platform import effective, platform_router
from .console_time import ConsoleTimeZone, DEFAULT_CONSOLE_ZONE, configured_zone
from .lifecycle import maintain
from .local_admin import initialize, local_router
from .gateway import gateway_router
from .gateway_routing import maintain_route_health
from .inference import inference_router
from .inference_alerts import alerts_router, maintain_alerts
from .alert_webhooks import webhook_router, maintain_webhooks
from .alert_policies import policy_router
from .inference_runtime import runtime_router
from .stage_operations import stage_router
from .inference_capacity import capacity_router
from .service_maintenance import maintenance_router
from .native_probes import native_probe_router
from .rolling import rolling_router,maintain_rolling
from .stage_logs import log_router
from .gpu_history import gpu_history_router, maintain_gpu_history
from .host_resources import host_resources_router, maintain_host_resources
from .host_network import host_network_router, maintain_host_network
from .models import Audit, LoginFlow, LoginSession, User
from .oidc import IdentityProvider, preferred_username
from .realtime import ticket_router
from .providers import provider_router
from .tts_catalog import initialize_tts_presets
from .provider_probes import provider_probe_router
from .provider_usage import provider_usage_router
from .mcp_catalog import mcp_router

Role = Literal["admin", "user"]
Status = Literal["pending", "active", "disabled"]


class Profile(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    email: str | None
    status: Status
    role: Role
    version: int
    last_login: datetime | None
    auth_source: Literal['oidc', 'local'] = 'oidc'
    username: str | None = None


class Me(BaseModel):
    user: Profile
    csrf: str
    auto_approve: bool
    site_name: str = 'OmniDuplex'
    time_zone: ConsoleTimeZone = DEFAULT_CONSOLE_ZONE


class UserList(BaseModel):
    items: list[Profile]
    total: int
    pending: int


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    action: Literal["approve", "disable", "restore", "promote", "demote"]


class Event(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    request_id: str
    actor_id: int | None
    actor_username: str | None = None
    user_id: int
    action: str
    before: str | None
    after: str
    created_at: datetime


def create_app(settings: Settings | None = None, *, transport=None):
    configure_connection_logging()
    cfg = settings or Settings()
    engine = create_engine(cfg.database_url.get_secret_value(), pool_pre_ping=True, hide_parameters=True)

    @event.listens_for(engine, "connect")
    def use_utc(connection, _):
        # psycopg decodes timestamptz in the connection zone. Local datetime
        # subtraction loses elapsed time when both endpoints share a DST fold.
        with connection.transaction():
            connection.execute("SET TIME ZONE 'UTC'")

    provider = IdentityProvider(cfg, transport)
    sid, flow = cfg.cookie("session"), cfg.cookie("flow")
    cookie_args = dict(secure=cfg.secure, httponly=True, samesite="lax", path="/")

    @asynccontextmanager
    async def lifespan(_):
        await asyncio.to_thread(initialize, engine, cfg)
        await asyncio.to_thread(initialize_tts_presets, engine, cfg)
        tasks = [asyncio.create_task(maintain(engine, cfg)),
                 asyncio.create_task(maintain_gpu_history(engine, cfg)),
                 asyncio.create_task(maintain_host_resources(engine, cfg)),
                 asyncio.create_task(maintain_host_network(engine, cfg)),
                 asyncio.create_task(maintain_alerts(engine, cfg)),
                 asyncio.create_task(maintain_webhooks(engine, cfg)),
                 asyncio.create_task(maintain_route_health(engine, cfg)),
                 asyncio.create_task(maintain_rolling(engine, cfg))]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)

    @app.exception_handler(RequestValidationError)
    async def safe_validation_error(request, exc):
        if request.url.path == "/api/admin/mcp" or request.url.path.startswith("/api/admin/mcp/"):
            return JSONResponse({"detail": "mcp_invalid_input"}, status_code=422)
        if request.url.path.startswith("/api/admin/inference/webhook"):
            return JSONResponse({"detail": "invalid_webhook_configuration"}, status_code=422)
        if request.url.path.startswith("/api/admin/providers"):
            # Pydantic validation errors can contain the raw request input.
            return JSONResponse({"detail": "invalid_provider_request"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def database():
        with Session(engine, expire_on_commit=False) as db:
            yield db

    def current(request: Request, db: Session = Depends(database)):
        token = request.cookies.get(sid, "")
        if request.method not in ("GET", "HEAD"):
            if (request.headers.get("origin") != cfg.origin or
                    not secrets.compare_digest(request.headers.get("x-csrf-token", "").encode(),
                                               digest("csrf:" + token).encode())):
                raise HTTPException(403, "csrf")
            lock_access(db)
        user = db.scalar(select(User).join(LoginSession).where(
            LoginSession.digest == digest(token), LoginSession.expires > now(),
            User.issuer == cfg.oidc_issuer, User.status != "disabled"))
        if not user:
            raise HTTPException(401, "session_expired")
        return user

    def admin(user: User = Depends(current), db: Session = Depends(database)):
        if user.status != "active" or user.role != "admin":
            # Record authenticated role denials, at most once per actor per minute.
            # Never store raw paths, headers, parameters or unauthenticated claims.
            lock_access(db)
            recent = db.scalar(select(Audit.id).where(Audit.user_id == user.id,
                Audit.action == 'admin.access', Audit.created_at >= now() - timedelta(minutes=1)).limit(1))
            if not recent:
                db.add(Audit(actor_id=user.id, user_id=user.id, action='admin.access',
                    after='admin_required', result='denied', request_id=secrets.token_hex(16)))
                db.commit()
            raise HTTPException(403, "admin_required")
        return user

    def redirect(path):
        return RedirectResponse(cfg.origin + path, status_code=303)

    @app.get("/auth/login", status_code=303, response_class=RedirectResponse)
    def login(db: Session = Depends(database)):
        state, browser, nonce, verifier = [secrets.token_urlsafe(48) for _ in range(4)]
        try:
            target = provider.authorize(state, nonce, verifier)
        except (httpx.HTTPError, ValueError, KeyError, TypeError, OAuthError, OAuth2Error):
            return redirect("/?auth=unavailable")
        db.execute(delete(LoginFlow).where(LoginFlow.expires <= now()))
        db.execute(delete(LoginSession).where(LoginSession.expires <= now()))
        db.add(LoginFlow(digest=digest(browser + ":" + state), nonce=nonce, verifier=verifier,
                         expires=now() + timedelta(minutes=5)))
        db.commit()
        response = RedirectResponse(target, status_code=303)
        response.set_cookie(flow, browser, max_age=300, **cookie_args)
        return response

    @app.get("/auth/callback", status_code=303, response_class=RedirectResponse)
    def callback(request: Request, db: Session = Depends(database)):
        params = request.query_params
        key = digest(request.cookies.get(flow, "") + ":" + params.get("state", ""))
        # Consume before any network call. A parallel callback can never reuse this flow.
        attempt = db.scalar(delete(LoginFlow).where(
            LoginFlow.digest == key, LoginFlow.expires > now()).returning(LoginFlow))
        db.commit()
        if not attempt:
            return redirect("/?auth=expired")
        result = redirect("/?auth=failed")
        result.delete_cookie(flow, **cookie_args)
        if ("error" in params or not params.get("code") or
                params.get("iss", cfg.oidc_issuer) != cfg.oidc_issuer):
            return result
        try:
            claims = provider.exchange(params["code"], attempt.nonce, attempt.verifier)
        except (jwt.PyJWTError, httpx.HTTPError, OAuthError, OAuth2Error, KeyError, TypeError, ValueError):
            return result
        lock_access(db)
        user = identity(db, cfg.oidc_issuer, claims["sub"])
        if user is not None and user.auth_source != 'oidc':
            return result
        fresh = user is None
        if fresh:
            user = User(issuer=cfg.oidc_issuer, subject=claims["sub"], role="user",
                        status="active" if effective(db, cfg)[1] else "pending")
            db.add(user)
        if user.status == "disabled":
            result.headers["location"] = cfg.origin + "/?auth=disabled"
            return result
        user.username = preferred_username(claims.get("preferred_username"))
        name = claims.get("name") or user.username
        user.name = name[:255] if isinstance(name, str) and name.strip() else user.name or "用户"
        email = claims.get("email")
        user.email = email[:320] if isinstance(email, str) else None
        user.last_login = now()
        if fresh:
            record(db, user, "register")
        db.execute(delete(LoginSession).where(LoginSession.digest == digest(request.cookies.get(sid, ""))))
        token = secrets.token_urlsafe(48)
        db.add(LoginSession(digest=digest(token), user_id=user.id,
                            expires=now() + timedelta(hours=cfg.session_hours)))
        db.commit()
        result.headers["location"] = cfg.origin + "/"
        result.set_cookie(sid, token, max_age=3600 * cfg.session_hours, **cookie_args)
        return result

    @app.get("/api/me")
    def me(request: Request, user: User = Depends(current), db: Session = Depends(database)) -> Me:
        name, approval, _ = effective(db, cfg)
        return Me(user=Profile.model_validate(user), csrf=digest("csrf:" + request.cookies[sid]),
                  auto_approve=approval, site_name=name, time_zone=configured_zone(db, cfg.oidc_issuer))

    @app.post("/auth/logout", status_code=204)
    def logout(request: Request, user: User = Depends(current), db: Session = Depends(database)):
        db.execute(delete(LoginSession).where(LoginSession.digest == digest(request.cookies[sid])))
        db.commit()
        result = Response(status_code=204)
        for key in (sid, flow):
            result.delete_cookie(key, **cookie_args)
        return result

    @app.get("/api/admin/users")
    def users(q: str = Query("", max_length=100), status: Status | None = None,
              role: Role | None = None, page: int = Query(1, ge=1, le=1000000),
              actor: User = Depends(admin), db: Session = Depends(database)) -> UserList:
        base = select(User).where(User.issuer == cfg.oidc_issuer)
        pending = db.scalar(select(func.count()).select_from(base.filter_by(status="pending").subquery()))
        query = base
        if q.strip():
            query = query.where(or_(User.username.icontains(q.strip(), autoescape=True),
                                    User.name.icontains(q.strip(), autoescape=True),
                                    User.email.icontains(q.strip(), autoescape=True)))
        if status:
            query = query.filter_by(status=status)
        if role:
            query = query.filter_by(role=role)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        items = db.scalars(query.order_by(case((User.status == "pending", 0), else_=1),
                                          User.id.desc()).offset((page - 1) * 10).limit(10))
        return UserList(items=[Profile.model_validate(u) for u in items], total=total, pending=pending)

    @app.patch("/api/admin/users/{user_id}", response_model=Profile)
    def change(user_id: int, update: Change, actor: User = Depends(admin), db: Session = Depends(database)):
        user = db.scalar(select(User).filter_by(id=user_id, issuer=cfg.oidc_issuer).with_for_update())
        if not user:
            raise HTTPException(404, "unknown_user")
        if user.auth_source == 'local':
            raise HTTPException(409, 'protected_super_admin')
        if user.version != update.version:
            raise HTTPException(409, "stale")
        before = snapshot(user)
        action = update.action
        if action == "approve" and user.status == "pending":
            user.status = "active"
        elif action == "disable" and user.status in ("pending", "active"):
            user.status = "disabled"
        elif action == "restore" and user.status == "disabled":
            user.status = "active"
        elif action in ("promote", "demote") and user.status == "active" and (
                (user.role == "user") == (action == "promote")):
            user.role = "admin" if action == "promote" else "user"
        else:
            raise HTTPException(409, "invalid_transition")
        if before == "active/admin" and not db.scalar(select(User.id).where(
                User.issuer == cfg.oidc_issuer, User.id != user.id,
                User.status == "active", User.role == "admin").limit(1)):
            raise HTTPException(409, "last_admin")
        if action == "disable":
            revoke_owner_keys(db, user.id)
        if action != "approve":
            revoke(db, user)
        user.version += 1
        record(db, user, action, before, actor.id)
        db.commit()
        return user

    @app.get("/api/admin/audit-events", response_model=list[Event])
    def events(user_id: int | None = None, actor: User = Depends(admin), db: Session = Depends(database)):
        operator = aliased(User)
        query = (select(Audit, operator.username).join(User, Audit.user_id == User.id)
                 .outerjoin(operator, (operator.id == Audit.actor_id) & (operator.issuer == cfg.oidc_issuer))
                 .where(User.issuer == cfg.oidc_issuer))
        if user_id is not None:
            query = query.where(Audit.user_id == user_id)
        return [Event.model_validate(row).model_copy(update={"actor_username": username})
                for row, username in db.execute(query.order_by(Audit.id.desc()).limit(50))]

    app.include_router(local_router(cfg, engine))
    app.include_router(platform_router(cfg, database, admin))
    app.include_router(mcp_router(cfg, database, current, admin))
    app.include_router(provider_router(cfg, database, admin))
    app.include_router(provider_probe_router(cfg, database, admin))
    app.include_router(provider_usage_router(cfg, database, admin))
    from .api_llm_resolver import resolver_router
    app.include_router(resolver_router(cfg, engine))
    from .api_asr_resolver import asr_resolver_router
    app.include_router(asr_resolver_router(cfg, engine))
    from .tts_catalog import managed_tts_config
    app.include_router(resolver_router(cfg, engine, path="/internal/omniduplex/api-tts/resolve",
        lookup_config=managed_tts_config, token=cfg.api_tts_resolve_token.get_secret_value(), tts_timing=True))
    app.include_router(inference_router(cfg, database, admin))
    app.include_router(alerts_router(cfg, database, admin))
    app.include_router(webhook_router(cfg, database, admin))
    app.include_router(policy_router(database, admin))
    app.include_router(runtime_router(cfg, admin))
    app.include_router(stage_router(cfg, database, admin))
    app.include_router(capacity_router(cfg, database, admin))
    app.include_router(maintenance_router(cfg, database, admin))
    app.include_router(native_probe_router(cfg, database, admin))
    app.include_router(rolling_router(cfg, database, admin))
    app.include_router(log_router(cfg, database, admin))
    app.include_router(gpu_history_router(cfg, database, admin))
    app.include_router(host_resources_router(cfg, database, admin))
    app.include_router(host_network_router(cfg, database, admin))
    app.include_router(dashboard_router(database, current))
    app.include_router(performance_router(database, current, cfg))
    app.include_router(router(database, current, cfg))
    app.include_router(ticket_router(cfg, database, current))
    app.include_router(gateway_router(cfg, engine))
    return app
