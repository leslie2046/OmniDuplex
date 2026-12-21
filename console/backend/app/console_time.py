from datetime import date, datetime, time, timedelta
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException

from .models import PlatformSettings


ConsoleTimeZone = Literal["UTC+08:00", "UTC", "UTC-08:00", "America/Los_Angeles"]
DEFAULT_CONSOLE_ZONE: ConsoleTimeZone = "UTC+08:00"
ZONE_NAMES = {
    "UTC+08:00": "Etc/GMT-8",
    "UTC": "UTC",
    "UTC-08:00": "Etc/GMT+8",
    "America/Los_Angeles": "America/Los_Angeles",
}


def configured_zone(db, issuer: str) -> ConsoleTimeZone:
    settings = db.get(PlatformSettings, issuer)
    return settings.time_zone if settings else DEFAULT_CONSOLE_ZONE


def date_bounds(start: date | None, end: date | None, stamp: datetime, zone: ZoneInfo):
    today = stamp.astimezone(zone).date()
    start, end = start or today, end or today
    if start > end or end > today or (end - start).days > 30:
        raise HTTPException(422, "invalid_date_range")
    return start, end, datetime.combine(start, time.min, zone), datetime.combine(end + timedelta(days=1), time.min, zone)
