from datetime import datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.models import Application, RealtimeSession, User
from tests.test_access import change, profile, setup, signin


def test_app_cards_count_today_once_per_session_in_monitor_scope(setup, monkeypatch):
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    pending = signin(setup, "pending")
    assert change(admin, profile(member), "approve").is_success
    uid, member_id = profile(admin)["id"], profile(member)["id"]
    a = admin.post("/api/me/apps", json={"name": "Browser", "model": "cascade"}).json()["id"]
    b = member.post("/api/me/apps", json={"name": "SDK", "model": "minicpm-o"}).json()["id"]
    c = admin.post("/api/me/apps", json={"name": "Empty", "model": "cascade"}).json()["id"]
    for name in ("first", "second"):
        assert admin.post(f"/api/me/apps/{a}/keys", json={"name": name}).is_success
    key = member.post(f"/api/me/apps/{b}/keys", json={"name": "SDK key"}).json()["key"]["id"]

    settings = admin.get("/api/admin/settings").json()
    zone = {field: settings[field] for field in ("site_name", "auto_approve", "version")}
    response = admin.patch("/api/admin/settings", json={**zone, "time_zone": "Asia/Kathmandu"})
    assert response.is_success, response.text

    lower = datetime(2026, 12, 21, 18, 15, tzinfo=timezone.utc)  # Kathmandu: Dec 22, 00:00
    stamp = lower + timedelta(hours=9)
    monkeypatch.setattr("app.apps.now", lambda: stamp)
    monkeypatch.setattr("app.dashboard.now", lambda: stamp)
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            other = User(issuer="https://outside.test", subject="owner", name="Outside",
                         role="admin", status="active")
            db.add(other)
            db.flush()
            outside = "app_outside"
            db.add(Application(id=outside, owner_id=other.id, name="Outside", description="", model="minicpm-o"))
            for days, id in enumerate((a, b, c), 1):
                db.get(Application, id).created_at = lower - timedelta(days=days)
            db.add_all([
                RealtimeSession(id=sid, user_id=owner, app_id=app, app_version=1,
                                source="sdk" if key_id else "browser", key_id=key_id, started_at=start)
                for sid, app, owner, start, key_id in (
                    ("browser-at-midnight", a, uid, lower, None),
                    ("previous-natural-day", a, uid, lower - timedelta(seconds=1), None),
                    ("future-within-today", a, uid, stamp + timedelta(seconds=1), None),
                    ("same-issuer-wrong-owner", a, member_id, lower, None),
                    ("cross-issuer-wrong-owner", a, other.id, lower, None),
                    ("sdk-at-current-time", b, member_id, stamp, key),
                    ("outside-app-session", outside, other.id, lower, None),
                )
            ])
    finally:
        engine.dispose()

    for client in (admin, member):
        response = client.get("/api/me/apps")
        assert response.is_success, response.text
        cards = response.json()
        assert [(card["id"], card["today_sessions"], card["active_keys"]) for card in cards] == [
            (a, 1, 2), (b, 1, 1), (c, 0, 0)
        ]
        for card in cards:
            monitor = client.get(f'/api/me/apps/{card["id"]}/monitor', params={"days": 1})
            assert monitor.is_success, monitor.text
            assert monitor.json()["start"] == "2026-12-22"
            assert card["today_sessions"] == monitor.json()["sessions"]
    assert pending.get("/api/me/apps").status_code == 403
