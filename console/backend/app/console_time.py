"""Site timezone settings and explicit local-day boundaries."""
import json
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from pydantic import BaseModel, StringConstraints
from sqlalchemy import text

from .models import PlatformSettings


ConsoleTimeZone = Annotated[str, StringConstraints(min_length=1, max_length=32)]
DEFAULT_CONSOLE_ZONE: ConsoleTimeZone = "UTC+08:00"
_LEGACY = {"UTC+08:00": "Etc/GMT-8", "UTC": "UTC", "UTC-08:00": "Etc/GMT+8"}


class ConsoleZoneOption(BaseModel):
    id: ConsoleTimeZone
    label: str
    offset: str
    aliases: str = ""


@lru_cache(maxsize=1)
def _catalog():
    # CLDR Chinese city labels and curated aliases from the approved prototype.
    with Path(__file__).with_name("console_time_catalog.json").open(encoding="utf-8") as source:
        return tuple(json.load(source))


def zone_name(zone: ConsoleTimeZone) -> str:
    return _LEGACY.get(zone, zone)


def zone_info(zone: ConsoleTimeZone) -> ZoneInfo:
    return ZoneInfo(zone_name(zone))


def configured_zone(db, issuer: str) -> ConsoleTimeZone:
    settings = db.get(PlatformSettings, issuer)
    return settings.time_zone if settings else DEFAULT_CONSOLE_ZONE


def _postgres_zones(db) -> set[str]:
    return set(db.scalars(text("SELECT name FROM pg_catalog.pg_timezone_names")))


def _zone_offset(zone: ZoneInfo, stamp: datetime) -> str:
    seconds = int(stamp.astimezone(zone).utcoffset().total_seconds())
    hours, minutes = divmod(abs(seconds) // 60, 60)
    return f"{'-' if seconds < 0 else '+'}{hours:02d}:{minutes:02d}"


def zone_options(db, stamp: datetime | None = None) -> list[ConsoleZoneOption]:
    stamp = stamp or datetime.now(UTC)
    postgres = _postgres_zones(db)
    choices = []
    for entry in _catalog():
        zone_id = entry["id"]
        if len(zone_id) > 32 or zone_id not in postgres:
            continue
        try:
            zone = zone_info(zone_id)
        except ZoneInfoNotFoundError:
            continue
        choices.append(ConsoleZoneOption(offset=_zone_offset(zone, stamp), **entry))
    return choices


def check_zone_change(db, old_zone: ConsoleTimeZone, new_zone: ConsoleTimeZone) -> None:
    # Upgrades and clients which echo the unchanged old value must remain safe.
    # Fixed legacy choices are not available for a *new* write.
    if new_zone == old_zone:
        return
    if new_zone not in {entry["id"] for entry in _catalog()}:
        raise HTTPException(422, "invalid_console_time_zone")
    try:
        zone_info(new_zone)
    except ZoneInfoNotFoundError as exc:
        raise HTTPException(422, "invalid_console_time_zone") from exc
    if new_zone not in _postgres_zones(db):
        raise HTTPException(422, "invalid_console_time_zone")


def date_bounds(start: date | None, end: date | None, stamp: datetime, zone: ZoneInfo):
    today = stamp.astimezone(zone).date()
    start, end = start or today, end or today
    if start > end or end > today or (end - start).days > 30:
        raise HTTPException(422, "invalid_date_range")
    return start, end, datetime.combine(start, time.min, zone), datetime.combine(end + timedelta(days=1), time.min, zone)
