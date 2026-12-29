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
            "app_version":1, "can_read_messages":True, "user_username":"defaultUser", "model":None,
            "duration_seconds":12, "end_reason":"client_closed", "active":False, "parameters":None,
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


def test_session_messages_are_issuer_shared_and_separate_from_trace(setup):
    import asyncio
    from sqlalchemy import select
    from app.models import RealtimeMessage
    from app.performance import TraceWriter
    from app.session_history import snapshot
    from app.gateway import Grant

    admin, owner = signin(setup, "owner"), signin(setup, "member")
    assert change(admin, profile(owner), "approve").is_success
    uid = profile(owner)["id"]
    engine = create_engine(setup.database_url.get_secret_value())
    sid = "ses_private"
    with Session(engine) as db, db.begin():
        db.add(RealtimeSession(id=sid, app_id="gone", app_version=4, user_id=uid, source="browser", model="cascade"))
    grant = Grant(sid, uid, "gone", 4, "cascade", "unused", None, None)
    params = snapshot({"instructions":"hidden", "temperature":0, "turn_detection":None,
        "max_tokens":123, "modalities":["text"], "tools":[{"name":"hidden"}],
        "extra_body":{"tts_speaker":"example", "tts_instruct":"hidden"}}, grant)
    assert "hidden" not in str(params)

    async def write():
        writer = TraceWriter(engine, sid)
        writer.enqueue(("parameters", params))
        writer.upload({"type":"conversation.item.create","item":{"id":"input","role":"user","type":"message",
                      "content":[{"type":"input_text","text":"private question od_sk_hidden"}]}})
        writer.upload({"type":"conversation.item.create","item":{"type":"function_call_output","output":"hidden"}})
        writer.observe({"type":"response.created","input_item_id":"input","response":{"id":"r"}})
        writer.observe({"type":"response.output_audio_transcript.delta","response_id":"r","delta":"echo"})
        for part in ("private ", "answer"):
            writer.observe({"type":"response.output_text.delta","response_id":"r","delta":part})
        writer.observe({"type":"response.done","response":{"id":"r","status":"completed"}})
        writer.observe({"type":"conversation.item.input_audio_transcription.completed","item_id":"mic","transcript":"语音"})
        writer.observe({"type":"response.created","input_item_id":"mic","response":{"id":"r2"}})
        writer.observe({"type":"response.output_audio_transcript.done","response_id":"r2","transcript":"已收到"})
        writer.observe({"type":"response.done","response":{"id":"r2","status":"completed"}})
        assert "private " not in str(writer.drain())
        await writer.close()
        assert not writer.dropped
    asyncio.run(write())
    url = "/api/me/sessions/" + sid
    assert admin.get(url+"/messages").json() == owner.get(url+"/messages").json()
    assert admin.get(url).json()["can_read_messages"] is True
    assert "private " not in admin.get(url+"/responses").text
    detail = owner.get(url).json()
    assert detail["parameters"] == params and detail["can_read_messages"]
    response = owner.get(url+"/messages")
    assert "no-store" in response.headers["cache-control"] and "hidden" not in response.text
    items = response.json()["items"]
    assert [m["content"] for m in items] == ["private question [已隐藏]", "private answer", "语音", "已收到"]
    for i, row in enumerate(owner.get(url+"/responses").json()["items"]):
        assert items[2*i]["id"] == row["input_ref"] and items[2*i+1]["id"] == row["id"]
    with Session(engine) as db, db.begin():
        db.delete(db.get(RealtimeSession, sid))
        db.flush()
        assert db.scalar(select(RealtimeMessage)) is None
    engine.dispose()
