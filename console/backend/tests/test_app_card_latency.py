"""App cards use the same completed-turn Gateway TTFA, scoped to today's completion."""
from datetime import datetime,timedelta,timezone
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.console_time import configured_zone,date_bounds,zone_info
from app.models import Application,RealtimeResponse,RealtimeSession,User
from tests.test_access import setup,signin,profile,change


def test_app_card_daily_p50_is_gateway_turn_scoped(setup,monkeypatch):
    stamp=datetime(2026,12,20,12,tzinfo=timezone.utc)
    monkeypatch.setattr("app.apps.now",lambda:stamp)
    admin,member=signin(setup,"owner"),signin(setup,"member")
    assert change(admin,profile(member),"approve").is_success
    app_ids=[]
    for name in ("p50","no-audio","true-zero"):
        result=admin.post("/api/me/apps",json={"name":name,"model":"cascade"})
        assert result.is_success,result.text
        app_ids.append(result.json()["id"])
    owner=profile(admin)["id"]
    engine=create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db,db.begin():
            zone=zone_info(configured_zone(db,setup.oidc_issuer))
            _,_,lower,upper=date_bounds(None,None,stamp,zone)
            old=lower-timedelta(hours=1)
            # A session started yesterday, but its completed turns belong to today.
            for i,aid in enumerate(app_ids):
                db.add(RealtimeSession(id=f"session-{i}",app_id=aid,app_version=1,user_id=owner,
                    source="browser",started_at=old))
            outsider=User(issuer="https://foreign.example",subject="other",name="Other",role="user",status="active")
            db.add(outsider);db.flush()
            # A malformed foreign owner/app association must never contribute.
            db.add(RealtimeSession(id="foreign-session",app_id=app_ids[0],app_version=1,user_id=outsider.id,
                source="browser",started_at=old))
            db.flush()
            def response(rid,session,link,when,value,status="completed",pending=False):
                db.add(RealtimeResponse(id=rid,session_id=session,input_ref=link,started_at=when-timedelta(milliseconds=1),
                    ended_at=when,status=status,ttfa_ms=value,trace_detail={"turn_pending":pending}))
            # Earlier cancelled fragment contains the real first audio and must win.
            response("prefix","session-0","turn-a",lower-timedelta(seconds=1),100,"cancelled")
            response("tail","session-0","turn-a",lower+timedelta(seconds=1),999)
            response("turn-b","session-0","turn-b",lower+timedelta(seconds=2),300)
            response("legacy","session-0",None,lower+timedelta(seconds=3),900)
            response("failed","session-0","failed",lower+timedelta(seconds=4),1,"failed")
            response("pending","session-0","pending",lower+timedelta(seconds=5),1,pending=True)
            response("past","session-0","past",lower-timedelta(seconds=5),1)
            response("future","session-0","future",stamp+timedelta(seconds=5),1)
            response("text","session-1","text",lower+timedelta(seconds=6),None)
            response("zero","session-2","zero",lower+timedelta(seconds=7),0)
            response("foreign","foreign-session","other",lower+timedelta(seconds=7),1)
        for client in (admin,member):
            result=client.get("/api/me/apps")
            assert result.is_success,result.text
            rows={row["id"]:row for row in result.json()}
            assert rows[app_ids[0]]["today_p50_ttfa_ms"]==300
            assert rows[app_ids[0]]["today_sessions"]==0
            assert rows[app_ids[1]]["today_p50_ttfa_ms"] is None
            assert rows[app_ids[2]]["today_p50_ttfa_ms"]==0
            assert rows[app_ids[0]]["mcp_tool_count"]==0  # Other consumers retain the tool contract.
    finally:engine.dispose()
