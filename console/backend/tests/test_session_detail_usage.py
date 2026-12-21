from datetime import datetime, time, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.access import now
from app.models import Application, RealtimeSession, User
from tests.test_access import change, profile, setup, signin


def test_detail_and_trend_are_read_only_and_app_scoped(setup):
    admin, owner, viewer, pending = (signin(setup, sub) for sub in ("owner", "usage-owner", "viewer", "pending"))
    for client in (owner, viewer):
        assert change(admin, profile(client), "approve").is_success
    app = owner.post("/api/me/apps", json={"name": "Scoped app", "model": "cascade"}).json()
    other = viewer.post("/api/me/apps", json={"name": "Other app", "model": "cascade"}).json()
    uid, viewer_id = profile(owner)["id"], profile(viewer)["id"]
    today = (now() + timedelta(hours=8)).date()
    stamp = datetime.combine(today, time.min, timezone.utc)
    yesterday = stamp - timedelta(days=1)
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            foreign = User(issuer="https://foreign.invalid", subject="foreign", name="Foreign", role="admin", status="active")
            db.add(foreign)
            db.flush()
            db.add(Application(id="app_foreign", owner_id=foreign.id, name="Foreign app",
                               description="", model="cascade"))
            db.flush()
            for sid, user_id, app_id, when, source in [
                ("ses_today", uid, app["id"], stamp, "browser"),
                ("ses_yesterday", uid, app["id"], yesterday, "sdk"),
                ("ses_outside_day", uid, app["id"], yesterday-timedelta(days=1), "browser"),
                ("ses_other_app", viewer_id, other["id"], stamp, "browser"),
                ("ses_historical_owner", viewer_id, app["id"], stamp, "browser"),
                ("ses_foreign", foreign.id, "app_foreign", stamp, "browser"),
            ]:
                db.add(RealtimeSession(id=sid, user_id=user_id, app_id=app_id, app_version=1,
                                       source=source, key_id="secret-fixture-key-id" if source=="sdk" else None,
                                       started_at=when, ready_at=None, ended_at=when+timedelta(seconds=12),
                                       end_reason="client_closed"))
    finally:
        engine.dispose()

    for client in (admin, viewer):
        detail = client.get("/api/me/sessions/ses_yesterday")
        assert detail.is_success
        assert detail.json() == {
            "id":"ses_yesterday", "app_id":app["id"], "app_name":"Scoped app", "source":"sdk", "status":"ended",
            "started_at":yesterday.isoformat().replace("+00:00", "Z"), "ready_at":None,
            "ended_at":(yesterday+timedelta(seconds=12)).isoformat().replace("+00:00", "Z")
        }
        assert "secret-fixture" not in detail.text
        assert client.get("/api/me/sessions/ses_foreign").status_code == client.get("/api/me/sessions/unknown").status_code == 404
        endpoint = "/api/me/apps/" + app["id"] + "/session-usage"
        usage = client.get(endpoint, params={"days":2})
        assert usage.is_success
        assert usage.json() == {"app_id":app["id"], "start":yesterday.date().isoformat(), "end":today.isoformat(), "buckets":[
            {"day":yesterday.date().isoformat(), "browser":0, "sdk":1},
            {"day":today.isoformat(), "browser":1, "sdk":0},
        ]}
        assert client.get(endpoint, params={"days":31}).status_code == 422
        assert client.get("/api/me/apps/app_foreign/session-usage").status_code == 404
        assert pending.get(endpoint).status_code == 403
    assert viewer.get("/api/admin/inference/alerts").status_code == 403
    assert pending.get("/api/me/sessions/ses_today").status_code == 403
