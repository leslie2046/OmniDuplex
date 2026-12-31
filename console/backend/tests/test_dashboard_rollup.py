from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.access import now
from app.main import create_app
from app.models import Application, PlatformSettings, ProviderAsrSample, RealtimeMcpCall, RealtimeResponse, RealtimeSession, User
from tests.test_access import change, profile, setup, signin


def test_hourly_dashboard_uses_active_leases_and_deduplicated_input_hours(setup, monkeypatch):
    admin = signin(setup, "owner")
    settings = admin.get("/api/admin/settings").json()
    assert settings["time_zone"] == "UTC+08:00"
    change_zone = {"site_name": settings["site_name"], "auto_approve": settings["auto_approve"], "version": settings["version"]}
    changed = admin.patch("/api/admin/settings", json={**change_zone, "time_zone": "Africa/Abidjan"}).json()
    assert changed["time_zone"] == "Africa/Abidjan"
    uid = profile(admin)["id"]
    app = admin.post("/api/me/apps", json={"name": "Dashboard", "model": "cascade"}).json()
    day = datetime(2026, 12, 20, tzinfo=timezone.utc)
    stamp = day + timedelta(hours=12)
    monkeypatch.setattr("app.dashboard.now", lambda: stamp)
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.add_all([
                RealtimeSession(id=sid, user_id=uid, app_id=app["id"], app_version=1,
                                source="browser", started_at=day + timedelta(hours=hour),
                                ended_at=ended_at, end_reason=end_reason, lease_until=lease_until)
                for sid, hour, ended_at, end_reason, lease_until in (
                    ("active", 1, None, None, stamp + timedelta(seconds=30)),
                    ("finished", 2, day + timedelta(hours=5), "client_closed", None),
                    ("orphan", 2, None, None, stamp - timedelta(seconds=1)),
                    ("failed", 2, day + timedelta(hours=2, minutes=1), "upstream_error", None),
                    ("yesterday", -2, day + timedelta(hours=5), "client_closed", None),
                )
            ])
            db.flush()
            for i, (sid, ref, offset, timing) in enumerate((
                ("active", "a", timedelta(hours=2, seconds=1), {"input_ms": 0, "response_created_ms": 2000}),
                ("active", "a", timedelta(hours=3), None),
                ("finished", None, timedelta(hours=2), None),
                ("yesterday", "b", timedelta(seconds=-1), None),
                ("yesterday", "b", timedelta(minutes=3), None),
                ("yesterday", "c", timedelta(hours=2, minutes=20), {"input_ms": "invalid", "response_created_ms": 20}),
            )):
                started = day + offset
                db.add(RealtimeResponse(id=f"{i:064x}", session_id=sid, input_ref=ref, started_at=started,
                                        ended_at=started + timedelta(seconds=1), status="completed",
                                        trace_detail={"gateway": timing} if timing is not None else None))
    finally:
        engine.dispose()

    response = admin.get("/api/me/dashboard", params={"app_id": app["id"]})
    assert response.is_success, response.text
    data = response.json()
    assert (data["sessions"], data["active_sessions"], data["completed_sessions"], data["turns"]) == (4, 1, 2, 2)
    assert (data["hours"][1]["completed_sessions"], data["hours"][2]["completed_sessions"]) == (0, 2)
    assert [(h["hour"][11:13], h["turns"]) for h in data["hours"] if h["turns"]] == [("01", 1), ("02", 1)]
    rows = {row["id"]: row for row in data["rows"]}
    assert rows["active"]["active"] and rows["active"]["user_id"] == uid
    assert not rows["orphan"]["active"] and rows["orphan"]["ended_at"] is None
    assert rows["finished"]["ended_at"].startswith("2026-12-20T05:00:00")
    # Simulate an existing legacy deployment value, not a newly selectable fixed zone.
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.get(PlatformSettings, setup.oidc_issuer).time_zone = "UTC+08:00"
    finally:
        engine.dispose()
    local = admin.get("/api/me/dashboard", params={"app_id": app["id"]}).json()
    assert local["sessions"] == 5
    assert local["hours"][0]["hour"] == "2026-12-19T16:00:00Z"
    assert any(row["id"] == "yesterday" for row in local["rows"])


def test_platform_rollup_and_read_only_trace_are_filterable_within_issuer(setup):
    admin = signin(setup, "owner", claims={"nickname": "admin"})
    first = signin(setup, "first", claims={"nickname": "first"})
    second = signin(setup, "second", claims={"nickname": "other-owner-private"})
    empty = signin(setup, "empty", claims={"nickname": "empty"})
    pending = signin(setup, "pending")
    disabled = signin(setup, "disabled")
    for client in (first, second, empty, disabled):
        assert change(admin, profile(client), "approve").is_success
    assert change(admin, profile(disabled), "disable").is_success
    a = first.post("/api/me/apps", json={"name": "Browser", "model": "cascade"}).json()
    b = second.post("/api/me/apps", json={"name": "SDK", "model": "cascade"}).json()
    key = second.post("/api/me/apps/" + b["id"] + "/keys", json={"name": "private-sdk-name"}).json()
    uid_a, uid_b = (profile(c)["id"] for c in (first, second))
    stamp = now()
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            outsider = User(issuer="https://other.test", subject="outside", name="Outside Private",
                            role="user", status="active")
            db.add(outsider)
            db.flush()
            db.add(Application(id="outside-app", owner_id=outsider.id, name="Outside App Private",
                               description="", model="cascade"))
            db.add_all([
                RealtimeSession(id="own-browser-sess", user_id=uid_a, app_id=a["id"],
                                app_version=1, source="browser", started_at=stamp,
                                ended_at=stamp + timedelta(seconds=5), end_reason="client_closed"),
                RealtimeSession(id="other-sdk-private-sess", user_id=uid_b, app_id=b["id"],
                                app_version=1, source="sdk", key_id=key["key"]["id"],
                                started_at=stamp, ended_at=stamp + timedelta(seconds=8),
                                end_reason="client_closed"),
                RealtimeSession(id="outside-private-sess", user_id=outsider.id, app_id="outside-app",
                                app_version=1, source="browser", started_at=stamp),
            ])
            db.flush()
            for index, sid in enumerate(("own-browser-sess", "other-sdk-private-sess", "outside-private-sess"), 1):
                ref = f"{index:064x}"
                db.add(RealtimeResponse(id=ref, session_id=sid, started_at=stamp, ended_at=stamp,
                                        status="completed", ttfa_ms=150,
                                        stages={"0": {"omni_observed_first_ms": 17, "credential-like-key": 1},
                                                "stage-leak-marker": {"omni_observed_first_ms": 99}}))
                db.add(ProviderAsrSample(id=ref, session_id=sid, observed_at=stamp, status="succeeded", total_ms=66))
                db.add(RealtimeMcpCall(id=f"{index:032x}", session_id=sid, response_ref=ref, tool_name="lookup",
                                       tool_id="tool1", server_id="server1", started_at=stamp, ended_at=stamp,
                                       status="completed", total_ms=25))
    finally:
        engine.dispose()

    endpoint = "/api/me/dashboard"
    metrics = ("sessions", "browser_sessions", "sdk_sessions", "closed_duration_seconds", "hours",
               "responses", "linked_inputs", "avg_ttfa_ms", "input_tokens", "output_tokens")
    expected_catalog = [{"id": a["id"], "name": "Browser"}, {"id": b["id"], "name": "SDK"}]
    views = {role: c.get(endpoint).json() for role, c in [("admin", admin), ("first", first),
                                                        ("second", second), ("empty", empty)]}
    for role, result in views.items():
        assert result["active_users"] == 2 and result["sdk_default_groups"] == 1
        assert (result["sessions"], result["browser_sessions"], result["sdk_sessions"]) == (2, 1, 1)
        assert result["closed_duration_seconds"] == 13
        assert result["platform_apps"] == expected_catalog
        assert all(result[k] == views["admin"][k] for k in metrics)
        assert "outside-" not in str(result).lower()
        assert key["key"]["id"] not in str(result)
        assert "private-sdk-name" not in str(result)
    for result in views.values():
        assert result["session_history_scope"] == "issuer"
        assert result["total"] == 2
        assert {row["id"] for row in result["rows"]} == {"own-browser-sess", "other-sdk-private-sess"}
    # All active users share the same issuer application directory.
    for result in views.values():
        assert {row["id"] for row in result["apps"]} == {row["id"] for row in expected_catalog}
        assert all(row["owner"] for row in result["rows"])
    assert {row["id"]: row["user_id"] for row in views["admin"]["rows"]} == {
        "own-browser-sess": uid_a, "other-sdk-private-sess": uid_b,
    }
    assert {row["id"]: row["user_id"] for row in views["first"]["rows"]} == {
        "own-browser-sess": uid_a, "other-sdk-private-sess": uid_b,
    }
    assert {row["user_id"] for row in views["empty"]["rows"]} == {uid_a, uid_b}
    assert {row["id"]: row["user_username"] for row in views["admin"]["rows"]} == {
        "own-browser-sess": profile(first)["username"], "other-sdk-private-sess": "defaultUser",
    }
    assert {row["id"]: row["user_username"] for row in views["empty"]["rows"]} == {
        "own-browser-sess": profile(first)["username"], "other-sdk-private-sess": "defaultUser",
    }
    assert first.get(endpoint, params={"q": "other-owner-private"}).json()["total"] == 1
    for client in (admin, first, second, empty):
        filtered = client.get(endpoint, params={"app_id": b["id"]}).json()
        assert (filtered["sessions"], filtered["browser_sessions"], filtered["sdk_sessions"]) == (1, 0, 1)
        assert filtered["platform_apps"] == expected_catalog
        forbidden = client.get(endpoint, params={"app_id": "outside-app"}).json()
        unknown = client.get(endpoint, params={"app_id": "not-real"}).json()
        assert {k: forbidden[k] for k in metrics} == {k: unknown[k] for k in metrics}
        assert forbidden["sessions"] == 0
        assert forbidden["platform_apps"] == expected_catalog
    a_viewing_b = first.get(endpoint, params={"app_id": b["id"], "detail_app_id": a["id"]}).json()
    assert a_viewing_b["sessions"] == a_viewing_b["total"] == 1
    assert a_viewing_b["rows"][0]["id"] == "own-browser-sess"
    other_detail = first.get(endpoint, params={"detail_app_id": b["id"]}).json()
    assert other_detail["sessions"] == 2
    assert [row["id"] for row in other_detail["rows"]] == ["other-sdk-private-sess"]
    assert first.get(endpoint, params={"detail_app_id": "outside-app"}).json()["rows"] == []
    assert first.get(endpoint, params={"q": "outside-private-sess"}).json()["rows"] == []

    other_root = "/api/me/sessions/other-sdk-private-sess/"
    foreign_root = "/api/me/sessions/outside-private-sess/"
    unknown_root = "/api/me/sessions/unknown-sess/"
    app_root = "/api/me/apps/" + b["id"]
    monitor = first.get(app_root + "/monitor?days=7").json()
    assert monitor["sessions"] == 1 and monitor["active_users"] == monitor["sdk_default_groups"] == 1
    assert "rows" not in monitor and "apps" not in monitor
    assert first.get(app_root + "/monitor?days=2").status_code == 422
    assert first.get("/api/me/apps/outside-app/monitor").status_code == 404
    foreign_app = "/api/me/apps/outside-app/sessions"
    stranger = TestClient(create_app(setup), base_url=setup.origin)
    for suffix in ("responses", "asr-calls", "mcp-calls"):
        for client in (admin, first, second, empty):
            page = client.get(other_root + suffix)
            assert page.status_code == 200 and page.json()["total"] == 1
            assert client.get(foreign_root + suffix).json() == client.get(unknown_root + suffix).json()
            assert client.get(foreign_root + suffix).status_code == 404
            for marker in ("credential-like-key", "stage-leak-marker", "private-sdk-name", key["secret"]):
                assert marker not in page.text
        assert pending.get(other_root + suffix).status_code == 403
        assert disabled.get(other_root + suffix).status_code == 401
        assert stranger.get(other_root + suffix).status_code == 401
    for suffix in ("messages", "stage-io/" + "a"*64 + "/2", "tool-io/" + "b"*32,
                   "history-round?response_ref=" + "c"*64):
        for client in (admin, first, second, empty):
            assert client.get(foreign_root+suffix).status_code == 404
            assert client.get(foreign_root+suffix).json() == client.get(unknown_root+suffix).json()
        assert pending.get(other_root+suffix).status_code == 403
        assert disabled.get(other_root+suffix).status_code == 401
        assert stranger.get(other_root+suffix).status_code == 401
    assert first.get(other_root + "responses").json()["items"][0]["stages"] == {"0": {"omni_observed_first_ms": 17}}
    assert first.get(other_root + "mcp-calls", params={"response_ref": f"{2:064x}"}).json()["total"] == 1
    for ref in (f"{1:064x}", f"{3:064x}", "f"*64):
        mismatch = first.get(other_root + "mcp-calls", params={"response_ref": ref})
        assert mismatch.status_code == 404 and mismatch.json() == {"detail": "response_missing"}
    assert first.get(foreign_app).status_code == 404
    assert first.get(app_root + "/sessions").json()["items"][0]["key_name"] == "private-sdk-name"
    assert first.get(app_root + "/sessions", params={"q": "private-sdk-name"}).json()["total"] == 1
    assert second.get(app_root + "/sessions").json()["items"][0]["key_name"] == "private-sdk-name"
    assert first.get(app_root + "/keys").is_success
    assert first.post("/v1/realtime/tickets", json={"app_id": b["id"]}).status_code == 204
    assert first.delete(app_root + "?version=1").status_code == 204
    assert first.delete(other_root + "responses").status_code == 405
    assert first.get("/api/admin/audit-events").status_code == 403
    assert pending.get(endpoint).status_code == 403
    assert disabled.get(endpoint).status_code == stranger.get(endpoint).status_code == 401


def test_console_days_and_elapsed_time_across_dst(setup, monkeypatch):
    # Simulate a database session that would otherwise return local timestamps.
    monkeypatch.setenv("PGTZ", "America/Los_Angeles")
    admin = signin(setup, "owner")
    settings = admin.get("/api/admin/settings").json()
    edit = {key: settings[key] for key in ("version", "site_name", "auto_approve")}
    assert admin.patch("/api/admin/settings", json={**edit, "time_zone": "America/Los_Angeles"}).is_success
    app = admin.post("/api/me/apps", json={"name": "DST", "model": "cascade"}).json()
    uid = profile(admin)["id"]
    monkeypatch.setattr("app.dashboard.now", lambda: datetime(2026, 11, 3, tzinfo=timezone.utc))

    # 01:30 occurs twice on November 1. The connection lasts one real hour.
    first = datetime(2026, 11, 1, 8, 30, tzinfo=timezone.utc)
    second = first + timedelta(hours=1)
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            for sid, start in (("first", first), ("second", second),
                               ("next-day", datetime(2026, 11, 2, 8, tzinfo=timezone.utc))):
                db.add(RealtimeSession(id=sid, user_id=uid, app_id=app["id"], app_version=1,
                                       source="browser", started_at=start, ended_at=start + timedelta(hours=1),
                                       end_reason="client_closed"))
    finally:
        engine.dispose()

    def day(value):
        return admin.get("/api/me/dashboard", params={"app_id": app["id"], "start": value, "end": value}).json()

    assert len(day("2026-03-08")["hours"]) == 23
    fall = day("2026-11-01")
    assert len(fall["hours"]) == 25
    assert [h["hour"] for h in fall["hours"] if h["sessions"]] == ["2026-11-01T08:00:00Z", "2026-11-01T09:00:00Z"]
    assert fall["sessions"] == 2 and fall["closed_duration_seconds"] == 7200
    assert sum(row["duration_seconds"] for row in fall["rows"]) == fall["closed_duration_seconds"]
    logs = admin.get("/api/me/apps/" + app["id"] + "/sessions").json()
    assert {row["id"]: row["duration_seconds"] for row in logs["items"]} == {
        "first": 3600, "second": 3600, "next-day": 3600,
    }


def test_previous_window_local_calendar_and_cutoff():
    from datetime import date
    from zoneinfo import ZoneInfo
    from app.dashboard import previous_window, relative_delta
    zone = ZoneInfo("Asia/Kathmandu")
    # Local noon on New Year's Day, crossing both month/year boundaries.
    stamp = datetime(2027, 1, 1, 6, 15, tzinfo=timezone.utc)
    start, end, lower, upper, cutoff = previous_window(
        date(2026, 12, 26), date(2027, 1, 1), stamp, zone)
    assert (start, end) == (date(2026, 12, 19), date(2026, 12, 25))
    assert lower.astimezone(timezone.utc) == datetime(2026, 12, 18, 18, 15, tzinfo=timezone.utc)
    assert upper.astimezone(timezone.utc) == datetime(2026, 12, 25, 18, 15, tzinfo=timezone.utc)
    assert cutoff == datetime(2026, 12, 25, 6, 15, tzinfo=timezone.utc)
    completed = previous_window(date(2026, 12, 24), date(2026, 12, 25), stamp, zone)
    assert completed[:2] == (date(2026, 12, 22), date(2026, 12, 23))
    assert completed[-1] is None

    # Previous local day includes the spring-forward transition; cutoff is a
    # real instant and follows the wall clock, not a fixed UTC offset.
    la = ZoneInfo("America/Los_Angeles")
    after = datetime(2026, 3, 9, 19, tzinfo=timezone.utc)
    dst = previous_window(date(2026, 3, 9), date(2026, 3, 9), after, la)
    assert dst[0] == dst[1] == date(2026, 3, 8)
    assert dst[-1] == datetime(2026, 3, 8, 19, tzinfo=timezone.utc)
    assert (dst[3].astimezone(timezone.utc) - dst[2].astimezone(timezone.utc)).total_seconds() == 23 * 3600
    fall = previous_window(date(2026, 11, 2), date(2026, 11, 2),
                           datetime(2026, 11, 2, 20, tzinfo=timezone.utc), la)
    assert fall[-1] == datetime(2026, 11, 1, 20, tzinfo=timezone.utc)
    assert (fall[3].astimezone(timezone.utc) - fall[2].astimezone(timezone.utc)).total_seconds() == 25 * 3600
    assert previous_window(date.min, date.min, stamp, zone) is None
    for current, previous in ((0, 1), (1, 0), (0, 0), (None, 8), (8, None)):
        assert relative_delta(current, previous) is None
    assert relative_delta(2, 2) == 0.0
    assert relative_delta(3, 2) == 50.0
    assert relative_delta(1, 2) == -50.0


def test_dashboard_comparison_same_scope_and_partial_previous_day(setup, monkeypatch):
    from app.models import Audit
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    app = admin.post("/api/me/apps", json={"name": "Comparison", "model": "cascade"}).json()
    other = admin.post("/api/me/apps", json={"name": "Other", "model": "cascade"}).json()
    uid = profile(admin)["id"]
    actor_id = profile(member)["id"]
    stamp = datetime(2026, 12, 30, 4, tzinfo=timezone.utc)  # UTC+08 local noon
    monkeypatch.setattr("app.dashboard.now", lambda: stamp)
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.get(Application, app["id"]).created_at = stamp - timedelta(days=40)
            db.get(Application, other["id"]).created_at = stamp - timedelta(days=40)
            outsider = User(issuer="https://outside-comparison.test", subject="out", name="Outside",
                            status="active", role="user")
            db.add(outsider)
            db.flush()
            db.add(Application(id="outside-comparison", owner_id=outsider.id, name="Outside",
                               description="", model="cascade"))
            # 2 completed prior / 3 current, plus one crossing cutoff. Prior local 12/23 13:00 and current local
            # 12/30 13:00 are beyond the shared local-noon cutoff.
            rows = [
                ("p1", app["id"], uid, None, 16, 17, 60, True, 400, 50, 50),
                ("p2", app["id"], uid, None, 22, 17, 60, False, 400, 50, 50),
                ("p-after", app["id"], uid, None, 23, 5, 600, True, 900, 999, 999),
                ("c1", app["id"], uid, None, 23, 17, 120, True, 200, 100, 100),
                ("c2", app["id"], uid, actor_id, 25, 17, 120, True, 200, 100, 100),
                ("c3", app["id"], uid, None, 29, 17, 120, True, 200, 100, 100),
                ("c-after", app["id"], uid, None, 30, 5, 600, True, 900, 999, 999),
                ("other-p", other["id"], uid, None, 20, 17, 600, True, 900, 999, 999),
                ("foreign-p", "outside-comparison", outsider.id, None, 20, 17, 600, True, 900, 999, 999),
            ]
            for i, (sid, aid, owner, browser_user, day, hour, seconds, ready, latency, inp, out) in enumerate(rows):
                started = datetime(2026, 12, day, hour, tzinfo=timezone.utc)
                db.add(RealtimeSession(id=sid, user_id=owner, browser_user_id=browser_user, app_id=aid,
                    app_version=1, source="browser", started_at=started, ended_at=started+timedelta(seconds=seconds),
                    ready_at=started if ready else None, trace_enabled=True, end_reason="client_closed"))
                db.flush()
                db.add(RealtimeResponse(id=f"{i+1:064x}", session_id=sid, input_ref=f"{i+1:064x}",
                    started_at=started, ended_at=started+timedelta(seconds=1), status="completed",
                    ttfa_ms=latency, input_tokens=inp, output_tokens=out))
            crossing = datetime(2026, 12, 23, 3, 30, tzinfo=timezone.utc)
            later = crossing + timedelta(hours=2)
            db.add(RealtimeSession(id="cross-cutoff", user_id=uid, app_id=app["id"],
                app_version=1, source="browser", started_at=crossing, ended_at=later,
                ready_at=later, trace_enabled=True, end_reason="client_closed"))
            db.flush()
            db.add(RealtimeResponse(id="f"*64, session_id="cross-cutoff", input_ref="f"*64,
                started_at=crossing, ended_at=later, status="completed",
                ttfa_ms=999, input_tokens=999, output_tokens=999))
            # A later continuation must not make an earlier observed turn's
            # latest terminal timestamp/first packet disappear at the cutoff.
            db.add(RealtimeResponse(id="e"*64, session_id="p1", input_ref=f"{1:064x}",
                started_at=later, ended_at=later+timedelta(seconds=1), status="completed",
                ttfa_ms=1, input_tokens=999, output_tokens=999))
        params = {"app_id": app["id"], "start": "2026-12-24", "end": "2026-12-30"}
        endpoint = "/api/me/dashboard"
        current = member.get(endpoint, params=params)
        assert current.is_success, current.text
        data = current.json()
        assert (data["sessions"], data["turns"], data["active_users"], data["closed_duration_seconds"]) == (3, 3, 2, 360)
        result = data["comparison"]
        assert result["start"] == "2026-12-17" and result["end"] == "2026-12-23"
        assert datetime.fromisoformat(result["cutoff"]) == datetime(2026, 12, 23, 4, tzinfo=timezone.utc)
        assert {k: result[k] for k in ("sessions", "turns", "total_tokens", "duration",
                                        "avg_ttfa_ms", "connection_success_pp", "active_users")} == {
            "sessions": 0.0, "turns": 50.0, "total_tokens": 200.0, "duration": 200.0,
            "avg_ttfa_ms": -50.0, "connection_success_pp": 50.0, "active_users": 100.0,
        }
        # Details filters and pagination never change KPI comparisons.
        filtered = member.get(endpoint, params={**params, "q": "does-not-exist", "page": 2}).json()
        assert filtered["comparison"] == result and not filtered["rows"]
        assert admin.get(endpoint, params=params).json()["comparison"] == result
        assert member.get(endpoint, params={**params, "app_id": "outside-comparison"}).json()["comparison"] == \
               member.get(endpoint, params={**params, "app_id": "unknown"}).json()["comparison"]
        other_comparison = member.get(endpoint, params={**params, "app_id": other["id"]}).json()["comparison"]
        assert all(other_comparison[k] is None for k in result if k not in ("start", "end", "cutoff"))
        assert "comparison" not in member.get("/api/me/apps/" + app["id"] + "/monitor?days=7").json()

        # Prior cutoff is now before the retention floor, even though test data
        # itself has not yet been deleted by maintenance.
        with Session(engine) as db, db.begin():
            settings = db.get(PlatformSettings, setup.oidc_issuer)
            if settings is None:
                settings = PlatformSettings(issuer=setup.oidc_issuer, site_name="OmniDuplex", auto_approve=False, version=1)
                db.add(settings)
            settings.retention_days = 7
        hidden = member.get(endpoint, params=params).json()
        assert hidden["sessions"] == data["sessions"]
        assert all(hidden["comparison"][k] is None for k in result if k not in ("start", "end", "cutoff"))
        # Removing retention policy cannot restore earlier deleted data.
        with Session(engine) as db, db.begin():
            db.get(PlatformSettings, setup.oidc_issuer).retention_days = 0
            db.add(Audit(actor_id=uid, user_id=uid, action="settings.update", result="success",
                         request_id="comparison-retention-change", before="auto_approve=false; max_sessions=0; retention_days=7",
                         after="auto_approve=false; max_sessions=0; retention_days=0", created_at=stamp-timedelta(days=1)))
        hidden = member.get(endpoint, params=params).json()["comparison"]
        assert all(hidden[k] is None for k in result if k not in ("start", "end", "cutoff"))
    finally:
        engine.dispose()


def test_app_session_users_are_scoped_and_filtered_before_pagination(setup):
    owner = signin(setup, "owner", claims={"preferred_username": "lin"})
    member = signin(setup, "member", claims={"preferred_username": "defaultUser"})
    app = owner.post("/api/me/apps", json={"name": "Voice", "model": "cascade"}).json()
    other = owner.post("/api/me/apps", json={"name": "Other", "model": "cascade"}).json()
    root = "/api/me/apps/" + app["id"]
    users = root + "/session-users"
    logs = root + "/sessions"
    assert member.get(users).status_code == 403
    assert change(owner, profile(member), "approve").is_success
    assert member.get(users).json() == []
    owner_id, member_id = profile(owner)["id"], profile(member)["id"]
    key = owner.post(root + "/keys", json={"name": "office"}).json()["key"]["id"]
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            foreign = User(issuer="https://outside.test", subject="foreign", username="private",
                           name="Other", status="active")
            db.add(foreign)
            db.flush()
            foreign_id = foreign.id
            db.add(Application(id="foreign", owner_id=foreign.id, name="Foreign", description="", model="cascade"))
            for i in range(11):
                db.add(RealtimeSession(id=f"ses_lin_{i:02}", user_id=owner_id, app_id=app["id"],
                                       app_version=1, source="browser"))
            for sid, actor in [("actor", member_id), ("outside", foreign.id)]:
                db.add(RealtimeSession(id=sid, user_id=owner_id, app_id=app["id"], app_version=1,
                                       source="browser", browser_user_id=actor))
            for sid, ref in [("sdk", None), ("hidden", "a" * 64)]:
                db.add(RealtimeSession(id=sid, user_id=owner_id, app_id=app["id"], app_version=1,
                                       source="sdk", sdk_user_ref=ref, key_id=key))
    finally:
        engine.dispose()
    assert member.get("/api/me/apps/foreign/session-users").status_code == 404
    assert member.get("/api/me/apps/" + other["id"] + "/session-users").json() == []
    choices = member.get(users)
    assert choices.status_code == 200
    assert {item["value"]: item["username"] for item in choices.json()} == {
        f"browser:{owner_id}": "lin", f"browser:{member_id}": "defaultUser", "sdk:default": "defaultUser",
    }
    assert member.get(logs).json()["total"] == 15
    assert member.get(logs, params={"session_user": "hidden"}).status_code == 422
    assert member.get(logs, params={"session_user": f"browser:{foreign_id}"}).json()["total"] == 0
    second = member.get(logs, params={"session_user": f"browser:{owner_id}", "page": 2}).json()
    assert second["total"] == 11 and len(second["items"]) == 1
    assert second["items"][0]["user_username"] == "lin"
    for value, expected in [(f"browser:{member_id}", "actor"), ("sdk:default", "sdk")]:
        filtered = member.get(logs, params={"session_user": value, "status": "open"}).json()
        assert [row["id"] for row in filtered["items"]] == [expected]
        assert filtered["items"][0]["user_username"] == "defaultUser"
        by_key = member.get(logs, params={"session_user": value, "q": "office"}).json()
        assert by_key["total"] == int(expected == "sdk")
