from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import DateTime, case, false, func, literal_column, or_, select, distinct, tuple_
from sqlalchemy.orm import Session, aliased

from .access import account_label, now
from .console_time import configured_zone, date_bounds, zone_info
from .apps import shared_application
from .session_activity import active_user_count, sdk_default_groups, sdk_display_user
from .models import Application, RealtimeResponse, RealtimeSession, User
from .turn_latency import completed_turn_latency


class DashboardApp(BaseModel):
    id: str
    name: str
    owner: str
    owned: bool


class DashboardRollupApp(BaseModel):
    id: str
    name: str


class HourBucket(BaseModel):
    hour: datetime
    sessions: int
    completed_sessions: int
    turns: int
    responses: int = 0


class DashboardRow(BaseModel):
    id: str
    app_id: str
    app_name: str | None
    owner: str
    owned: bool
    user_id: int | None
    user_username: str | None = None
    source: Literal["browser", "sdk"]
    status: Literal["open", "ended", "failed"]
    active: bool
    started_at: datetime
    ended_at: datetime | None
    duration_seconds: int | None
    avg_ttfa_ms: int | None = None


class UsageRollup(BaseModel):
    active_users: int
    sdk_default_groups: int = 0
    start: date
    end: date
    sessions: int
    active_sessions: int
    completed_sessions: int
    turns: int
    closed_duration_seconds: int
    browser_sessions: int
    sdk_sessions: int
    hours: list[HourBucket]
    responses: int = 0
    linked_inputs: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    token_samples: int = 0
    avg_ttfa_ms: int | None = None
    ttfa_samples: int = 0
    ready_sessions: int = 0
    measured_attempts: int = 0


class AppMonitor(UsageRollup):
    app_id: str


class DashboardView(UsageRollup):
    apps: list[DashboardApp]
    platform_apps: list[DashboardRollupApp]
    session_history_scope: Literal["issuer"]
    rows: list[DashboardRow]
    total: int


def first_audio_by_input(scope):
    turn = completed_turn_latency(scope)
    return select(turn.c.session_id, turn.c.ended_at, turn.c.ttfa_ms.label("latency")).where(
        turn.c.ttfa_ms.is_not(None)).subquery()


def rollup(db: Session, platform_scope, start: date, end: date, lower: datetime, upper: datetime,
           stamp: datetime) -> UsageRollup:
    log = RealtimeSession
    base = [*platform_scope, log.started_at >= lower, log.started_at < upper, log.started_at <= stamp]
    ended = log.ended_at.is_not(None)
    active = log.ended_at.is_(None) & (log.lease_until > stamp)
    origin = lower.astimezone(timezone.utc)

    def bucket(stamp_column):
        # A fractional zone may start the selected day at e.g. 18:15 UTC.
        # SQL and the returned timeline must share that origin. Elapsed hours
        # also keep the two repeated fall-back hours as distinct instants.
        return func.date_bin(literal_column("INTERVAL '1 hour'"), stamp_column, origin,
                             type_=DateTime(timezone=True))

    hour = bucket(log.started_at)
    seconds = func.greatest(0, func.extract("epoch", log.ended_at - log.started_at))
    session_hours = db.execute(select(
        hour.label("hour"), func.count(log.id).label("sessions"),
        func.count(log.id).filter(active).label("active"),
        func.count(log.id).filter(ended).label("completed"),
        func.coalesce(func.sum(seconds).filter(ended), 0).label("duration"),
        func.count(log.id).filter(log.source == "browser").label("browser"),
        func.count(log.id).filter(log.source == "sdk").label("sdk"),
    ).join(User, User.id == log.user_id).where(*base).group_by(hour)).all()
    session_counts = {row.hour.astimezone(timezone.utc): row for row in session_hours}

    trace = RealtimeResponse
    scoped = select(log.id).join(User, User.id == log.user_id).where(*base).subquery()
    # Latency follows turn completion, not when the containing connection opened.
    latency_scope = select(log.id).join(User, User.id == log.user_id).where(*platform_scope).subquery()
    audio = first_audio_by_input(latency_scope)
    average, audio_count = db.execute(select(func.avg(audio.c.latency), func.count(audio.c.latency))
        .where(audio.c.ended_at >= lower, audio.c.ended_at < upper, audio.c.ended_at <= stamp)).one()
    samples = db.execute(select(
        func.count(trace.id),
        func.count(distinct(tuple_(trace.session_id, trace.input_ref))).filter(trace.input_ref.is_not(None)),
        func.sum(trace.input_tokens), func.sum(trace.output_tokens),
        func.count(trace.input_tokens),
    ).join(scoped, scoped.c.id == trace.session_id)).one()
    ready = db.execute(select(
        func.count(log.id).filter(log.trace_enabled, log.ready_at.is_not(None)),
        active_user_count(log),
        func.count(log.id).filter(log.trace_enabled, or_(log.ready_at.is_not(None), log.ended_at.is_not(None))),
        sdk_default_groups(log)
    ).join(User, User.id == log.user_id).where(*base)).one()
    response_counts = {stamp.astimezone(timezone.utc): count for stamp, count in db.execute(select(hour, func.count(trace.id))
        .join(log, log.id == trace.session_id).join(User, User.id == log.user_id)
        .where(*base).group_by(hour)).all()}

    # Gateway timings share a monotonic origin with the response-created timestamp.
    # Prefer an observed input time across continuations, falling back to the first response.
    gateway = trace.trace_detail["gateway"]
    input_time, response_time = gateway["input_ms"], gateway["response_created_ms"]
    recorded_input = case((
        (func.jsonb_typeof(input_time) == "number") & (func.jsonb_typeof(response_time) == "number"),
        trace.started_at + (input_time.as_float() - response_time.as_float()) * literal_column("INTERVAL '1 millisecond'"),
    ))
    turns = (select(func.coalesce(func.min(recorded_input), func.min(trace.started_at)).label("started_at"))
             .join(log, log.id == trace.session_id).join(User, User.id == log.user_id)
             .where(*platform_scope, trace.input_ref.is_not(None), log.started_at < upper,
                    or_(log.ended_at.is_(None), log.ended_at >= lower))
             .group_by(trace.session_id, trace.input_ref).subquery())
    turn_hour = bucket(turns.c.started_at)
    turn_counts = {stamp.astimezone(timezone.utc): count for stamp, count in db.execute(select(turn_hour, func.count()).where(
        turns.c.started_at >= lower, turns.c.started_at < upper, turns.c.started_at <= stamp,
    ).group_by(turn_hour)).all()}
    hours = []
    point = origin
    # Include empty hours, but no future hours.
    while point < upper and point <= stamp:
        sessions = session_counts.get(point)
        hours.append(HourBucket(hour=point, sessions=sessions.sessions if sessions else 0,
                                completed_sessions=sessions.completed if sessions else 0,
                                turns=turn_counts.get(point, 0), responses=response_counts.get(point, 0)))
        point += timedelta(hours=1)

    return UsageRollup(
        active_users=ready[1], sdk_default_groups=ready[3],
        start=start, end=end, sessions=sum(h.sessions for h in hours),
        active_sessions=sum(row.active for row in session_hours),
        completed_sessions=sum(h.completed_sessions for h in hours), turns=sum(turn_counts.values()),
        closed_duration_seconds=int(sum(row.duration for row in session_hours)),
        browser_sessions=sum(row.browser for row in session_hours),
        sdk_sessions=sum(row.sdk for row in session_hours), hours=hours,
        responses=samples[0], linked_inputs=samples[1],
        input_tokens=int(samples[2]) if samples[2] is not None else None,
        output_tokens=int(samples[3]) if samples[3] is not None else None,
        token_samples=samples[4], avg_ttfa_ms=round(average) if average is not None else None,
        ttfa_samples=audio_count, ready_sessions=ready[0], measured_attempts=ready[2]
    )


def dashboard_router(database, current):
    api = APIRouter()

    @api.get("/api/me/apps/{app_id}/monitor")
    def monitor(app_id: str, days: int = Query(1, ge=1, le=30),
                actor: User = Depends(current), db: Session = Depends(database)) -> AppMonitor:
        if actor.status != "active":
            raise HTTPException(403, "active_required")
        if days not in (1, 7, 30):
            raise HTTPException(422, "invalid_date_range")
        app = shared_application(db, actor, app_id)
        stamp = now()
        zone = zone_info(configured_zone(db, actor.issuer))
        today = stamp.astimezone(zone).date()
        bounds = date_bounds(today - timedelta(days=days - 1), today, stamp, zone)
        scope = [User.issuer == actor.issuer, RealtimeSession.app_id == app.id,
                 RealtimeSession.user_id == app.owner_id]
        return AppMonitor(app_id=app.id, **rollup(db, scope, *bounds, stamp).model_dump())

    @api.get("/api/me/dashboard")
    def dashboard(actor: User = Depends(current), db: Session = Depends(database),
                  start: date | None = None, end: date | None = None,
                  app_id: str | None = Query(None, max_length=36),
                  detail_app_id: str | None = Query(None, max_length=36),
                  q: str = Query("", max_length=100),
                  page: int = Query(1, ge=1, le=1000000)) -> DashboardView:
        if actor.status != "active":
            raise HTTPException(403, "active_required")
        stamp = now()
        zone = zone_info(configured_zone(db, actor.issuer))
        start, end, lower, upper = date_bounds(start, end, stamp, zone)

        # The shared application directory already allows active users to see same-issuer names.
        # Rollup options intentionally omit owner and any application configuration or credentials.
        issuer_scope = User.issuer == actor.issuer
        app_query = (select(Application.id, Application.name, User.username, User.id)
                     .join(User, User.id == Application.owner_id)
                     .where(issuer_scope).order_by(Application.name, Application.id))
        app_rows = db.execute(app_query).all()
        platform_apps = [DashboardRollupApp(id=aid, name=name) for aid, name, _, _ in app_rows]
        apps = [DashboardApp(id=aid, name=name, owner=account_label(owner, uid), owned=uid == actor.id)
                for aid, name, owner, uid in app_rows if actor.role == "admin" or uid == actor.id]

        log = RealtimeSession
        date_scope = [log.started_at >= lower, log.started_at < upper, log.started_at <= stamp]
        platform_scope = [issuer_scope]
        if app_id:
            # A guessed foreign, deleted or nonexistent ID gets the same zero rollup.
            owner_id = next((uid for aid, _, _, uid in app_rows if aid == app_id), None)
            platform_scope.append((log.app_id == app_id) & (log.user_id == owner_id)
                                  if owner_id is not None else false())
        usage = rollup(db, platform_scope, start, end, lower, upper, stamp)
        detail = [issuer_scope, *date_scope]
        if detail_app_id:
            detail_owner = next((uid for aid, _, _, uid in app_rows if aid == detail_app_id), None)
            detail.append((log.app_id == detail_app_id) & (log.user_id == detail_owner)
                          if detail_owner is not None else false())
        state = case((log.ended_at.is_(None), "open"),
                     (log.end_reason.in_(("client_closed", "upstream_closed", "revoked")), "ended"),
                     else_="failed")
        active = log.ended_at.is_(None) & (log.lease_until > stamp)
        detail_sessions = select(log.id).join(User, User.id == log.user_id).where(*detail).subquery()
        audio = first_audio_by_input(detail_sessions)
        per_session = (select(audio.c.session_id, func.avg(audio.c.latency).label("avg_ttfa"))
                       .group_by(audio.c.session_id).subquery())

        initiator = aliased(User)
        actor_id = func.coalesce(log.browser_user_id, log.user_id)
        query = (select(log, Application.name, User.username, initiator.username, state, active, per_session.c.avg_ttfa)
                 .join(User, User.id == log.user_id)
                 .outerjoin(initiator, (initiator.id == actor_id) & (log.source == "browser") &
                            (initiator.issuer == actor.issuer))
                 .outerjoin(Application, (Application.id == log.app_id) &
                            (Application.owner_id == log.user_id)).outerjoin(per_session, per_session.c.session_id == log.id).where(*detail))
        if term := q.strip():
            matches = [log.id.icontains(term, autoescape=True), log.app_id.icontains(term, autoescape=True),
                       Application.name.icontains(term, autoescape=True)]
            if actor.role == "admin":
                matches.extend([User.name.icontains(term, autoescape=True),
                                User.username.icontains(term, autoescape=True),
                                initiator.name.icontains(term, autoescape=True),
                                initiator.username.icontains(term, autoescape=True)])
            query = query.where(or_(*matches))
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(log.started_at.desc(), log.id.desc())
                          .offset((page - 1) * 10).limit(10))
        return DashboardView(apps=apps, platform_apps=platform_apps, session_history_scope="issuer",
                             **usage.model_dump(), total=total, rows=[
            DashboardRow(id=row.id, app_id=row.app_id, app_name=name, owner=(account_label(owner, row.user_id)
                                if actor.role == "admin" or row.user_id == actor.id else ""),
                         owned=row.user_id == actor.id, source=row.source, status=label,
                         user_username=(browser_name if actor.role == "admin" or (row.browser_user_id or row.user_id) == actor.id
                                        else None) if row.source == "browser" else sdk_display_user(row),
                         user_id=row.user_id if actor.role == "admin" or row.user_id == actor.id else None,
                         active=bool(is_active),
                         started_at=row.started_at, ended_at=row.ended_at,
                         duration_seconds=max(0, int((row.ended_at - row.started_at).total_seconds()))
                         if row.ended_at is not None else None,
                         avg_ttfa_ms=round(avg_ttfa) if avg_ttfa is not None else None)
            for row, name, owner, browser_name, label, is_active, avg_ttfa in rows
        ])

    return api
