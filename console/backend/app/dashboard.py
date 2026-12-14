from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from .access import now
from .models import Application, RealtimeSession, User


class DashboardApp(BaseModel):
    id: str
    name: str
    owner: str
    owned: bool


class HourBucket(BaseModel):
    hour: datetime
    sessions: int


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


class DashboardView(BaseModel):
    apps: list[DashboardApp]
    start: date
    end: date
    sessions: int
    closed_duration_seconds: int
    browser_sessions: int
    sdk_sessions: int
    hours: list[HourBucket]
    rows: list[DashboardRow]
    total: int


def dashboard_router(database, current):
    api = APIRouter()

    @api.get("/api/me/dashboard")
    def dashboard(actor: User = Depends(current), db: Session = Depends(database),
                  start: date | None = None, end: date | None = None,
                  app_id: str | None = Query(None, max_length=36),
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

        # Scope every query by issuer and, for non-admins, the authenticated owner.
        scope = [User.issuer == actor.issuer]
        if actor.role != "admin":
            scope.append(User.id == actor.id)
        app_rows = db.execute(select(Application.id, Application.name, User.name, User.id)
                              .join(User, User.id == Application.owner_id)
                              .where(*scope).order_by(Application.name, Application.id))
        apps = [DashboardApp(id=aid, name=name, owner=owner, owned=uid == actor.id)
                for aid, name, owner, uid in app_rows]
        log = RealtimeSession
        base = [*scope, log.started_at >= lower, log.started_at < upper]
        if app_id:
            base.append(log.app_id == app_id)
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

        hour = func.date_trunc("hour", func.timezone("UTC", log.started_at))
        counts = dict(db.execute(select(hour, func.count(log.id))
                                 .join(User, User.id == log.user_id)
                                 .where(*base).group_by(hour)).all())
        hours = []
        point = lower
        # Include empty hours, but no future hours.
        limit = min(upper, now())
        while point < limit:
            hours.append(HourBucket(hour=point, sessions=counts.get(point.replace(tzinfo=None), 0)))
            point += timedelta(hours=1)

        query = (select(log, Application.name, User.name, state)
                 .join(User, User.id == log.user_id)
                 .outerjoin(Application, (Application.id == log.app_id) &
                            (Application.owner_id == log.user_id)).where(*base))
        if term := q.strip():
            query = query.where(or_(log.id.icontains(term, autoescape=True),
                                    log.app_id.icontains(term, autoescape=True),
                                    Application.name.icontains(term, autoescape=True),
                                    User.name.icontains(term, autoescape=True)))
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(log.started_at.desc(), log.id.desc())
                          .offset((page - 1) * 10).limit(10))
        return DashboardView(apps=apps, start=start, end=end, sessions=metrics[0],
                             closed_duration_seconds=int(metrics[1]), browser_sessions=metrics[2],
                             sdk_sessions=metrics[3], hours=hours, total=total, rows=[
            DashboardRow(id=row.id, app_id=row.app_id, app_name=name, owner=owner,
                         owned=row.user_id == actor.id, source=row.source, status=label,
                         started_at=row.started_at, ended_at=row.ended_at,
                         duration_seconds=max(0, int((row.ended_at - row.started_at).total_seconds()))
                         if row.ended_at is not None else None)
            for row, name, owner, label in rows
        ])

    return api
