from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session
from starlette.datastructures import Headers, QueryParams

from app.access import now
from app.gateway import CapacityExhausted, authorize, finish
from app.lifecycle import active_count, maintenance, renew
from app.models import Audit, RealtimeResponse, RealtimeSession, User
from tests.test_access import profile, setup, signin


def settings(client, **fields):
    current = client.get("/api/admin/settings").json()
    return client.patch("/api/admin/settings", json={
        "version": current["version"], "site_name": current["site_name"],
        "auto_approve": current["auto_approve"], **fields})


def sdk(client, model, name):
    app = client.post("/api/me/apps", json={"name":name, "model":model}).json()
    secret = client.post("/api/me/apps/"+app["id"]+"/keys", json={"name":"sdk"}).json()["secret"]
    return SimpleNamespace(query_params=QueryParams({"model":model}),
                           headers=Headers({"authorization":"Bearer "+secret}))


def test_shared_capacity_and_lease_recovery(setup):
    setup.cascade_upstream = "ws://127.0.0.1:8090/v1/realtime"
    setup.aura_upstream = "ws://127.0.0.1:8091/v1/realtime"
    admin = signin(setup, "owner")
    assert settings(admin, max_sessions=1).is_success
    sockets = [sdk(admin, "cascade-local", "cascade"), sdk(admin, "aura", "aura")]
    engines = [create_engine(setup.database_url.get_secret_value()) for _ in sockets]
    barrier = Barrier(2)

    def attempt(i):
        barrier.wait(timeout=5)
        try:
            return authorize(engines[i], setup, sockets[i])
        except CapacityExhausted:
            return None

    try:
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(attempt, range(2)))
        assert sum(x is not None for x in results) == 1
        winner = next(x for x in results if x is not None)
        other = results.index(None)
        assert admin.get("/api/admin/settings").json()["active_sessions"] == 1
        assert renew(engines[other], winner)
        with pytest.raises(CapacityExhausted):
            authorize(engines[other], setup, sockets[other])
        with Session(engines[0]) as db, db.begin():
            db.execute(update(RealtimeSession).where(RealtimeSession.id == winner.id)
                       .values(lease_until=now()-timedelta(seconds=1)))
        assert not renew(engines[0], winner)
        replacement = authorize(engines[other], setup, sockets[other])
        assert replacement is not None and replacement.model != winner.model
        assert maintenance(engines[0], setup) == (1,0)
        finish(engines[0], winner, "client_closed")
        with Session(engines[0]) as db:
            expired = db.get(RealtimeSession, winner.id)
            assert expired.end_reason == "lease_expired" and expired.lease_until is None
            assert active_count(db,setup) == 1
        finish(engines[other],replacement,"client_closed")
        assert admin.get("/api/admin/settings").json()["active_sessions"] == 0
    finally:
        for engine in engines:
            engine.dispose()


def test_retention_confirm_and_cleanup_scope(setup):
    admin = signin(setup,"owner")
    member = signin(setup,"member")
    assert settings(admin,retention_days=30).status_code == 422
    assert settings(admin,retention_days=-1,confirm_retention=True).status_code == 422
    assert settings(admin,retention_days=30,confirm_retention=True).is_success
    assert settings(admin,retention_days=7).status_code == 422
    assert settings(admin,retention_days=60).is_success
    assert settings(admin,retention_days=30,confirm_retention=True).is_success
    assert settings(admin,max_sessions=10001).status_code == 422
    assert member.patch("/api/admin/settings",json={"version":0,"site_name":"x","auto_approve":False,
                        "retention_days":1,"confirm_retention":True}).status_code == 403
    engine = create_engine(setup.database_url.get_secret_value())
    stamp = now()
    old = stamp-timedelta(days=40)
    uid = profile(admin)["id"]
    try:
        with Session(engine) as db, db.begin():
            outside = User(issuer="https://outside.test",subject="outside",name="Outside",role="admin",status="active")
            db.add(outside)
            db.flush()
            rows = [
                ("old",uid,old,old,None),
                ("recent",uid,old,stamp-timedelta(days=1),None),
                ("legacy_open",uid,old,None,None),
                ("active",uid,old,None,stamp+timedelta(seconds=30)),
                ("outside",outside.id,old,old,None),
            ]
            for sid,user_id,started,ended,lease in rows:
                db.add(RealtimeSession(id=sid,user_id=user_id,app_id="historical",app_version=1,
                    source="browser",started_at=started,ended_at=ended,lease_until=lease))
            db.flush()
            db.add(RealtimeResponse(id="old_response",session_id="old",started_at=old,ended_at=old,status="completed",stages={}))
            before = db.scalar(select(func.count(Audit.id)))
        assert maintenance(engine,setup) == (0,1)
        with Session(engine) as db:
            assert db.get(RealtimeSession,"old") is None
            assert db.get(RealtimeResponse,"old_response") is None
            for sid in ("recent","legacy_open","active","outside"):
                assert db.get(RealtimeSession,sid) is not None
            assert db.scalar(select(func.count(Audit.id))) == before
        assert settings(admin,retention_days=0).is_success
        with Session(engine) as db, db.begin():
            db.add(RealtimeSession(id="keep",user_id=uid,app_id="historical",app_version=1,
                source="browser",started_at=old,ended_at=old))
        assert maintenance(engine,setup) == (0,0)
        with Session(engine) as db:
            assert db.get(RealtimeSession,"keep") is not None
    finally:
        engine.dispose()
