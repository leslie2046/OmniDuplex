from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import case, false, func, or_, select, distinct, tuple_
from sqlalchemy.orm import Session

from .access import account_label, now
from .models import Application, RealtimeResponse, RealtimeSession, User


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
    responses: int = 0


class DashboardRow(BaseModel):
    id: str
    app_id: str
    app_name: str | None
    owner: str
    owned: bool
    source: Literal["browser", "sdk"]
    status: Literal["open", "ended", "failed"]
    started_at: datetime
    ended_at: datetime | None
    duration_seconds: int | None
    avg_ttfa_ms: int | None = None


class DashboardView(BaseModel):
    apps: list[DashboardApp]
    platform_apps: list[DashboardRollupApp]
    session_history_scope: Literal["issuer"]
    start: date
    end: date
    sessions: int
    closed_duration_seconds: int
    browser_sessions: int
    sdk_sessions: int
    hours: list[HourBucket]
    rows: list[DashboardRow]
    total: int
    responses: int = 0
    linked_inputs: int = 0
    input_tokens: int | None = None
    output_tokens: int | None = None
    token_samples: int = 0
    avg_ttfa_ms: int | None = None
    ttfa_samples: int = 0
    ready_sessions: int = 0
    measured_attempts: int = 0


def dashboard_router(database, current):
    api = APIRouter()

    @api.get("/api/me/dashboard")
    def dashboard(actor: User = Depends(current), db: Session = Depends(database),
                  start: date | None = None, end: date | None = None,
                  app_id: str | None = Query(None, max_length=36),
                  detail_app_id: str | None = Query(None, max_length=36),
                  q: str = Query("", max_length=100),
                  page: int = Query(1, ge=1, le=1000000)) -> DashboardView:
        if actor.status != "active":
            raise HTTPException(403, "active_required")
        today = now().date()
        start, end = start or today, end or today
        if start > end or end > today or (end - start).days > 30:
            raise HTTPException(422, "invalid_date_range")
        lower = datetime.combine(start, time.min, timezone.utc)
        upper = datetime.combine(end + timedelta(days=1), time.min, timezone.utc)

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
        date_scope = [log.started_at >= lower, log.started_at < upper]
        base = [issuer_scope, *date_scope]
        if app_id:
            # A guessed foreign, deleted or nonexistent ID gets the same zero rollup.
            owner_id = next((uid for aid, _, _, uid in app_rows if aid == app_id), None)
            base.append((log.app_id == app_id) & (log.user_id == owner_id)
                        if owner_id is not None else false())
        detail = [issuer_scope, *date_scope]
        if detail_app_id:
            detail_owner = next((uid for aid, _, _, uid in app_rows if aid == detail_app_id), None)
            detail.append((log.app_id == detail_app_id) & (log.user_id == detail_owner)
                          if detail_owner is not None else false())
        state = case((log.ended_at.is_(None), "open"),
                     (log.end_reason.in_(("client_closed", "upstream_closed", "revoked")), "ended"),
                     else_="failed")
        # Count authorized connection attempts; absent end records are not proof of live calls.
        seconds = func.greatest(0, func.extract("epoch", log.ended_at - log.started_at))
        metrics = db.execute(select(
            func.count(log.id),
            func.coalesce(func.sum(case((log.ended_at.is_not(None), seconds), else_=0)), 0),
            func.count(log.id).filter(log.source == "browser"),
            func.count(log.id).filter(log.source == "sdk")
        ).join(User, User.id == log.user_id).where(*base)).one()

        trace = RealtimeResponse
        scoped = select(log.id).join(User, User.id == log.user_id).where(*base).subquery()
        complete = trace.status == "completed"
        samples = db.execute(select(
            func.count(trace.id),
            func.count(distinct(tuple_(trace.session_id, trace.input_ref))).filter(trace.input_ref.is_not(None)),
            func.sum(trace.input_tokens), func.sum(trace.output_tokens),
            func.count(trace.input_tokens),
            func.avg(trace.ttfa_ms).filter(complete),
            func.count(trace.ttfa_ms).filter(complete)
        ).join(scoped, scoped.c.id == trace.session_id)).one()
        ready = db.execute(select(
            func.count(log.id).filter(log.ready_at.is_not(None)),
            func.count(log.id).filter(or_(log.ready_at.is_not(None), log.ended_at.is_not(None)))
        ).join(User, User.id == log.user_id).where(*base, log.trace_enabled)).one()
        response_hour = func.date_trunc("hour", func.timezone("UTC", log.started_at))
        response_counts = dict(db.execute(select(response_hour, func.count(trace.id))
            .join(log, log.id == trace.session_id).join(User, User.id == log.user_id)
            .where(*base).group_by(response_hour)).all())
        detail_sessions = select(log.id).join(User, User.id == log.user_id).where(*detail).subquery()
        per_session = (select(trace.session_id, func.avg(trace.ttfa_ms).label("avg_ttfa"))
                       .join(detail_sessions, detail_sessions.c.id == trace.session_id)
                       .where(complete).group_by(trace.session_id).subquery())

        hour = func.date_trunc("hour", func.timezone("UTC", log.started_at))
        counts = dict(db.execute(select(hour, func.count(log.id))
                                 .join(User, User.id == log.user_id)
                                 .where(*base).group_by(hour)).all())
        hours = []
        point = lower
        # Include empty hours, but no future hours.
        limit = min(upper, now())
        while point < limit:
            hours.append(HourBucket(hour=point, sessions=counts.get(point.replace(tzinfo=None), 0),
                                    responses=response_counts.get(point.replace(tzinfo=None), 0)))
            point += timedelta(hours=1)

        query = (select(log, Application.name, User.username, state, per_session.c.avg_ttfa)
                 .join(User, User.id == log.user_id)
                 .outerjoin(Application, (Application.id == log.app_id) &
                            (Application.owner_id == log.user_id)).outerjoin(per_session, per_session.c.session_id == log.id).where(*detail))
        if term := q.strip():
            matches = [log.id.icontains(term, autoescape=True), log.app_id.icontains(term, autoescape=True),
                       Application.name.icontains(term, autoescape=True)]
            if actor.role == "admin":
                matches.extend([User.name.icontains(term, autoescape=True),
                                User.username.icontains(term, autoescape=True)])
            query = query.where(or_(*matches))
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(log.started_at.desc(), log.id.desc())
                          .offset((page - 1) * 10).limit(10))
        return DashboardView(apps=apps, platform_apps=platform_apps, session_history_scope="issuer",
                             start=start, end=end, sessions=metrics[0],
                             closed_duration_seconds=int(metrics[1]), browser_sessions=metrics[2],
                             sdk_sessions=metrics[3], hours=hours, total=total,
                             responses=samples[0], linked_inputs=samples[1],
                             input_tokens=int(samples[2]) if samples[2] is not None else None,
                             output_tokens=int(samples[3]) if samples[3] is not None else None,
                             token_samples=samples[4], avg_ttfa_ms=round(samples[5]) if samples[5] is not None else None,
                             ttfa_samples=samples[6], ready_sessions=ready[0], measured_attempts=ready[1], rows=[
            DashboardRow(id=row.id, app_id=row.app_id, app_name=name, owner=(account_label(owner, row.user_id)
                                if actor.role == "admin" or row.user_id == actor.id else ""),
                         owned=row.user_id == actor.id, source=row.source, status=label,
                         started_at=row.started_at, ended_at=row.ended_at,
                         duration_seconds=max(0, int((row.ended_at - row.started_at).total_seconds()))
                         if row.ended_at is not None else None,
                         avg_ttfa_ms=round(avg_ttfa) if avg_ttfa is not None else None)
            for row, name, owner, label, avg_ttfa in rows
        ])

    return api
