from datetime import date, datetime, time, timedelta, timezone
import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import DateTime, case, false, func, literal_column, or_, select, distinct, tuple_
from sqlalchemy.orm import Session, aliased

from .access import account_label, now
from .console_time import configured_zone, date_bounds, zone_info
from .apps import shared_application
from .session_activity import active_user_count, sdk_default_groups, sdk_display_user
from .models import Application, Audit, PlatformSettings, RealtimeResponse, RealtimeSession, User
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


class DashboardComparison(BaseModel):
    start: date
    end: date
    cutoff: datetime | None = None
    sessions: float | None = None
    turns: float | None = None
    total_tokens: float | None = None
    duration: float | None = None
    avg_ttfa_ms: float | None = None
    connection_success_pp: float | None = None
    active_users: float | None = None


class DashboardView(UsageRollup):
    apps: list[DashboardApp]
    platform_apps: list[DashboardRollupApp]
    session_history_scope: Literal["issuer"]
    comparison: DashboardComparison | None = None
    rows: list[DashboardRow]
    total: int


def first_audio_by_input(scope, *, observed_until=None):
    turn = completed_turn_latency(scope, observed_until=observed_until)
    return select(turn.c.session_id, turn.c.ended_at, turn.c.ttfa_ms.label("latency")).where(
        turn.c.ttfa_ms.is_not(None)).subquery()


def rollup(db: Session, platform_scope, start: date, end: date, lower: datetime, upper: datetime,
           stamp: datetime, *, include_hours: bool = True, snapshot_at: datetime | None = None) -> UsageRollup:
    log = RealtimeSession
    base = [*platform_scope, log.started_at >= lower, log.started_at < upper, log.started_at <= stamp]
    ended = log.ended_at.is_not(None)
    ready_at = log.ready_at.is_not(None)
    if snapshot_at is not None:
        ended = ended & (log.ended_at <= snapshot_at)
        ready_at = ready_at & (log.ready_at <= snapshot_at)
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
    audio = first_audio_by_input(latency_scope, observed_until=snapshot_at)
    average, audio_count = db.execute(select(func.avg(audio.c.latency), func.count(audio.c.latency))
        .where(audio.c.ended_at >= lower, audio.c.ended_at < upper, audio.c.ended_at <= stamp)).one()
    sample_query = select(
        func.count(trace.id),
        func.count(distinct(tuple_(trace.session_id, trace.input_ref))).filter(trace.input_ref.is_not(None)),
        func.sum(trace.input_tokens), func.sum(trace.output_tokens),
        func.count(trace.input_tokens),
    ).join(scoped, scoped.c.id == trace.session_id)
    if snapshot_at is not None:
        sample_query = sample_query.where(trace.ended_at <= snapshot_at)
    samples = db.execute(sample_query).one()
    ready = db.execute(select(
        func.count(log.id).filter(log.trace_enabled, ready_at),
        active_user_count(log),
        func.count(log.id).filter(log.trace_enabled, or_(ready_at, ended)),
        sdk_default_groups(log)
    ).join(User, User.id == log.user_id).where(*base)).one()
    response_counts = {stamp.astimezone(timezone.utc): count for stamp, count in db.execute(select(hour, func.count(trace.id))
        .join(log, log.id == trace.session_id).join(User, User.id == log.user_id)
        .where(*base).group_by(hour)).all()} if include_hours else {}

    # Gateway timings share a monotonic origin with the response-created timestamp.
    # Prefer an observed input time across continuations, falling back to the first response.
    gateway = trace.trace_detail["gateway"]
    input_time, response_time = gateway["input_ms"], gateway["response_created_ms"]
    recorded_input = case((
        (func.jsonb_typeof(input_time) == "number") & (func.jsonb_typeof(response_time) == "number"),
        trace.started_at + (input_time.as_float() - response_time.as_float()) * literal_column("INTERVAL '1 millisecond'"),
    ))
    turns_query = (select(func.coalesce(func.min(recorded_input), func.min(trace.started_at)).label("started_at"))
             .join(log, log.id == trace.session_id).join(User, User.id == log.user_id)
             .where(*platform_scope, trace.input_ref.is_not(None), log.started_at < upper,
                    or_(log.ended_at.is_(None), log.ended_at >= lower))
             .group_by(trace.session_id, trace.input_ref))
    if snapshot_at is not None:
        turns_query = turns_query.where(trace.ended_at <= snapshot_at)
    turns = turns_query.subquery()
    turn_hour = bucket(turns.c.started_at)
    turn_counts = {stamp.astimezone(timezone.utc): count for stamp, count in db.execute(select(turn_hour, func.count()).where(
        turns.c.started_at >= lower, turns.c.started_at < upper, turns.c.started_at <= stamp,
    ).group_by(turn_hour)).all()}
    hours = []
    point = origin
    # Include empty hours, but no future hours.
    while include_hours and point < upper and point <= stamp:
        sessions = session_counts.get(point)
        hours.append(HourBucket(hour=point, sessions=sessions.sessions if sessions else 0,
                                completed_sessions=sessions.completed if sessions else 0,
                                turns=turn_counts.get(point, 0), responses=response_counts.get(point, 0)))
        point += timedelta(hours=1)

    return UsageRollup(
        active_users=ready[1], sdk_default_groups=ready[3],
        start=start, end=end, sessions=sum(row.sessions for row in session_hours),
        active_sessions=sum(row.active for row in session_hours),
        completed_sessions=sum(row.completed for row in session_hours), turns=sum(turn_counts.values()),
        closed_duration_seconds=int(sum(row.duration for row in session_hours)),
        browser_sessions=sum(row.browser for row in session_hours),
        sdk_sessions=sum(row.sdk for row in session_hours), hours=hours,
        responses=samples[0], linked_inputs=samples[1],
        input_tokens=int(samples[2]) if samples[2] is not None else None,
        output_tokens=int(samples[3]) if samples[3] is not None else None,
        token_samples=samples[4], avg_ttfa_ms=round(average) if average is not None else None,
        ttfa_samples=audio_count, ready_sessions=ready[0], measured_attempts=ready[2]
    )


_RETENTION = re.compile(r"; retention_days=(\d+)(?:;|$)")


def retained_since(db: Session, issuer: str, stamp: datetime, lower: datetime) -> datetime | None:
    """Conservatively bound possible data loss, including earlier retention settings."""
    settings = db.get(PlatformSettings, issuer)
    days = settings.retention_days if settings else 0
    floor = stamp - timedelta(days=days) if days else None
    # A longer retention period (or disabling cleanup) does not restore deleted
    # sessions. Audit records capture the old policy immediately before each change.
    changes = db.execute(select(Audit.created_at, Audit.before)
        .join(User, User.id == Audit.user_id)
        .where(User.issuer == issuer, Audit.action == "settings.update",
               Audit.result == "success", Audit.created_at > lower, Audit.created_at <= stamp,
               Audit.before.contains("; retention_days=")))
    for at, before in changes:
        match = _RETENTION.search(before or "")
        if match and 0 < int(match.group(1)) <= 3650:
            cutoff = at - timedelta(days=int(match.group(1)))
            floor = cutoff if floor is None else max(floor, cutoff)
    return floor


def previous_window(start: date, end: date, stamp: datetime, zone):
    """Previous contiguous local date range; match the clock when today is partial."""
    days = (end - start).days + 1
    try:
        prior_start, prior_end = start - timedelta(days=days), start - timedelta(days=1)
    except OverflowError:
        return None
    lower = datetime.combine(prior_start, time.min, zone)
    upper = datetime.combine(start, time.min, zone)
    local = stamp.astimezone(zone)
    cutoff = None
    if end == local.date():
        # Convert via UTC so a skipped wall-clock time at a DST transition
        # resolves to a real instant (and the actual cutoff is displayed).
        cutoff = datetime.combine(prior_end, local.time(), zone).astimezone(timezone.utc)
        cutoff = min(cutoff, upper.astimezone(timezone.utc))
    return prior_start, prior_end, lower, upper, cutoff


def relative_delta(current, previous) -> float | None:
    if current is None or previous is None or current <= 0 or previous <= 0:
        return None
    return round((current - previous) / previous * 100, 1) or 0.0


def token_total(usage: UsageRollup) -> int | None:
    if not usage.token_samples or usage.input_tokens is None or usage.output_tokens is None:
        return None
    return usage.input_tokens + usage.output_tokens


def measured_duration(usage: UsageRollup) -> int | None:
    # The existing card displays whole minutes; don't show a trend next to a
    # displayed zero. Use the unrounded duration when calculating change.
    return usage.closed_duration_seconds if usage.closed_duration_seconds >= 30 else None


def connection_rate(usage: UsageRollup) -> float | None:
    if not usage.measured_attempts or not usage.ready_sessions:
        return None
    rate = usage.ready_sessions / usage.measured_attempts * 100
    return rate if rate >= 0.5 else None


def compare_usage(db: Session, issuer: str, scope, usage: UsageRollup,
                  stamp: datetime, zone, app_created: datetime | None) -> DashboardComparison | None:
    window = previous_window(usage.start, usage.end, stamp, zone)
    if window is None:
        return None
    start, end, lower, upper, cutoff = window
    comparison = DashboardComparison(start=start, end=end, cutoff=cutoff)
    floor = retained_since(db, issuer, stamp, lower)
    if ((floor is not None and lower < floor) or
            (app_created is not None and lower < app_created)):
        return comparison
    previous = rollup(db, scope, start, end, lower, upper, cutoff or stamp, include_hours=False, snapshot_at=cutoff)
    current_rate, prior_rate = connection_rate(usage), connection_rate(previous)
    return comparison.model_copy(update={
        "sessions": relative_delta(usage.sessions, previous.sessions),
        "turns": relative_delta(usage.turns, previous.turns),
        "total_tokens": relative_delta(token_total(usage), token_total(previous)),
        "duration": relative_delta(measured_duration(usage), measured_duration(previous)),
        "avg_ttfa_ms": relative_delta(usage.avg_ttfa_ms if usage.ttfa_samples else None,
                                     previous.avg_ttfa_ms if previous.ttfa_samples else None),
        "connection_success_pp": (round(current_rate - prior_rate, 1) or 0.0)
            if current_rate is not None and prior_rate is not None else None,
        "active_users": relative_delta(usage.active_users, previous.active_users),
    })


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
        app_query = (select(Application.id, Application.name, User.username, User.id, Application.created_at)
                     .join(User, User.id == Application.owner_id)
                     .where(issuer_scope).order_by(Application.name, Application.id))
        app_rows = db.execute(app_query).all()
        platform_apps = [DashboardRollupApp(id=aid, name=name) for aid, name, _, _, _ in app_rows]
        apps = [DashboardApp(id=aid, name=name, owner=account_label(owner, uid), owned=uid == actor.id)
                for aid, name, owner, uid, _ in app_rows]

        log = RealtimeSession
        date_scope = [log.started_at >= lower, log.started_at < upper, log.started_at <= stamp]
        platform_scope = [issuer_scope]
        app_created = None
        if app_id:
            # A guessed foreign, deleted or nonexistent ID gets the same zero rollup.
            owner_id, app_created = next(((uid, created) for aid, _, _, uid, created in app_rows if aid == app_id), (None, None))
            platform_scope.append((log.app_id == app_id) & (log.user_id == owner_id)
                                  if owner_id is not None else false())
        usage = rollup(db, platform_scope, start, end, lower, upper, stamp)
        comparison = compare_usage(db, actor.issuer, platform_scope, usage, stamp, zone, app_created)
        detail = [issuer_scope, *date_scope]
        if detail_app_id:
            detail_owner = next((uid for aid, _, _, uid, _ in app_rows if aid == detail_app_id), None)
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
            matches.extend([User.name.icontains(term, autoescape=True),
                            User.username.icontains(term, autoescape=True),
                            initiator.name.icontains(term, autoescape=True),
                            initiator.username.icontains(term, autoescape=True)])
            query = query.where(or_(*matches))
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(log.started_at.desc(), log.id.desc())
                          .offset((page - 1) * 10).limit(10))
        return DashboardView(apps=apps, platform_apps=platform_apps, session_history_scope="issuer", comparison=comparison,
                             **usage.model_dump(), total=total, rows=[
            DashboardRow(id=row.id, app_id=row.app_id, app_name=name, owner=account_label(owner, row.user_id),
                         owned=row.user_id == actor.id, source=row.source, status=label,
                         user_username=browser_name if row.source == "browser" else sdk_display_user(row),
                         user_id=row.user_id,
                         active=bool(is_active),
                         started_at=row.started_at, ended_at=row.ended_at,
                         duration_seconds=max(0, int((row.ended_at - row.started_at).total_seconds()))
                         if row.ended_at is not None else None,
                         avg_ttfa_ms=round(avg_ttfa) if avg_ttfa is not None else None)
            for row, name, owner, browser_name, label, is_active, avg_ttfa in rows
        ])

    return api
