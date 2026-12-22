from datetime import UTC, date, datetime, timedelta

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.console_time import date_bounds, zone_info
from app.models import PlatformSettings, RealtimeResponse, RealtimeSession
from tests.test_access import change, profile, setup, signin


def test_catalog_update_is_admin_only_and_preserves_legacy_values(setup):
    owner = signin(setup, "owner")
    user = signin(setup, "member")
    assert change(owner, profile(user), "approve").is_success
    endpoint = "/api/admin/settings"
    view = owner.get(endpoint).json()
    assert view["time_zone"] == "UTC+08:00"
    options = {o["id"]: o for o in view["time_zones"]}
    assert len(options) > 350
    assert options["Asia/Kathmandu"]["label"] == "尼泊尔时间 · 加德满都"
    assert options["Asia/Kathmandu"]["offset"] == "+05:45"
    assert "北京" in options["Asia/Shanghai"]["label"]
    assert "America/Los_Angeles" in options and "Australia/Lord_Howe" in options
    assert {"UTC", "UTC+08:00", "UTC-08:00"}.isdisjoint(options)
    assert all(1 <= len(z) <= 32 and "/" in z for z in options)
    assert user.get(endpoint).status_code == 403

    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db:
            pg = set(db.scalars(text("select name from pg_catalog.pg_timezone_names")))
            assert options.keys() <= pg
            for name in options:
                assert zone_info(name).key == name

        for legacy in ("UTC+08:00", "UTC", "UTC-08:00", "America/Los_Angeles"):
            current = owner.get(endpoint).json()
            payload = {k: current[k] for k in ("version", "site_name", "auto_approve")}
            with Session(engine) as db, db.begin():
                row = db.get(PlatformSettings, setup.oidc_issuer)
                if row is None:
                    row = PlatformSettings(issuer=setup.oidc_issuer, site_name=current["site_name"],
                                           auto_approve=current["auto_approve"], version=current["version"])
                    db.add(row)
                row.time_zone = legacy
            assert user.get("/api/me").json()["time_zone"] == legacy
            result = owner.patch(endpoint, json={**payload, "site_name": "Existing " + legacy})
            assert result.is_success, result.text
            assert result.json()["time_zone"] == legacy
            assert user.get("/api/me").json()["time_zone"] == legacy

        current = owner.get(endpoint).json()
        payload = {k: current[k] for k in ("version", "site_name", "auto_approve")}
        # These are not newly selectable, not permitted aliases/pseudo-zones or too long.
        for bad in ("UTC", "UTC+08:00", "UTC-08:00", "Etc/GMT-8", "Asia/No_Such_City", "xxx/" + "z" * 30):
            failure = owner.patch(endpoint, json={**payload, "time_zone": bad})
            assert failure.status_code == 422
        assert user.patch(endpoint, json={**payload, "time_zone": "Asia/Kathmandu"}).status_code == 403
        changed = owner.patch(endpoint, json={**payload, "time_zone": "Asia/Kathmandu"})
        assert changed.is_success, changed.text
        assert user.get("/api/me").json()["time_zone"] == "Asia/Kathmandu"
        assert owner.patch(endpoint, json={**payload, "time_zone": "Australia/Lord_Howe"}).status_code == 409
    finally:
        engine.dispose()


@pytest.mark.parametrize(("name", "day", "lower", "upper"), [
    ("Asia/Kathmandu", date(2027, 1, 15), "2027-01-14T18:15:00+00:00", "2027-01-15T18:15:00+00:00"),
    ("Australia/Lord_Howe", date(2026, 10, 4), "2026-10-03T13:30:00+00:00", "2026-10-04T13:00:00+00:00"),
])
def test_fractional_local_day_filters_and_hour_buckets(setup, monkeypatch, name, day, lower, upper):
    owner = signin(setup, "owner")
    app = owner.post("/api/me/apps", json={"name": "Calendar test", "model": "cascade"}).json()
    user_id = profile(owner)["id"]
    # PostgreSQL session TZ intentionally differs from both selected city zones.
    monkeypatch.setenv("PGTZ", "America/Los_Angeles")
    lower, upper = datetime.fromisoformat(lower), datetime.fromisoformat(upper)
    current = owner.get("/api/admin/settings").json()
    changed = owner.patch("/api/admin/settings", json={**{k: current[k] for k in ("site_name", "auto_approve", "version")}, "time_zone": name})
    assert changed.is_success, changed.text
    _, _, wall_low, wall_high = date_bounds(day, day, upper, zone_info(name))
    assert (wall_low.astimezone(UTC), wall_high.astimezone(UTC)) == (lower, upper)
    for module in ("dashboard", "apps", "platform", "provider_usage"):
        monkeypatch.setattr("app."+module+".now", lambda: upper)
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            for num, start in enumerate((lower - timedelta(seconds=1), lower, lower+timedelta(hours=1), upper)):
                session = RealtimeSession(id=f"tz-{num}", user_id=user_id, app_id=app["id"], app_version=1,
                                          source="browser", started_at=start, ended_at=start+timedelta(seconds=1),
                                          end_reason="client_closed")
                db.add(session)
                db.flush()
                db.add(RealtimeResponse(id=f"{num:064x}", session_id=session.id, status="completed",
                                        input_ref=f"turn-{num}", started_at=start, ended_at=session.ended_at))
        scope = {"start": day.isoformat(), "end": day.isoformat()}
        response = owner.get("/api/me/dashboard", params={**scope, "app_id": app["id"]})
        assert response.is_success, response.text
        rollup = response.json()
        assert len(rollup["hours"]) == 24
        assert (rollup["sessions"], rollup["responses"], rollup["turns"]) == (2, 2, 2)
        assert {row["id"] for row in rollup["rows"]} == {"tz-1", "tz-2"}
        first, second = rollup["hours"][:2]
        assert datetime.fromisoformat(first["hour"]) == lower
        assert datetime.fromisoformat(second["hour"]) == lower+timedelta(hours=1)
        assert [(x["sessions"], x["responses"], x["turns"]) for x in (first, second)] == [(1, 1, 1), (1, 1, 1)]
        base = "/api/me/apps/"+app["id"]
        monitor = owner.get(base+"/monitor?days=7")
        assert monitor.is_success, monitor.text
        assert sum(h["sessions"] for h in monitor.json()["hours"]) == 4
        usage = owner.get(base+"/session-usage?days=7")
        assert usage.is_success, usage.text
        assert next(b for b in usage.json()["buckets"] if b["day"] == day.isoformat())["browser"] == 2
        assert owner.get("/api/admin/audit", params=scope).is_success
    finally:
        engine.dispose()
