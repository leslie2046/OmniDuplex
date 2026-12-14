import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.access import now
from app.lifecycle import maintenance
from app.mcp_executor import ToolRoute
from app.mcp_relay import McpRelay
from app.mcp_trace import CallObservation
from app.models import RealtimeMcpCall, RealtimeSession, User
from app.performance import TraceWriter, persist
from tests.test_access import change, profile, setup, signin
from tests.test_lifecycle import settings

ROUTE = ToolRoute("test__lookup", "lookup", "test", "internal", "tool_1", "server_1", 1)


def test_observation_monotonic_and_terminal_once():
    tick, records = [0.0], []
    obs = CallObservation(records.append, "session", "a"*32, ROUTE, "private-response",
                          clock=lambda: tick[0])
    assert records[0][1]["status"] == "pending"
    tick[0] = .025
    obs.enter()
    tick[0] = .125
    obs.finish("completed")
    obs.finish("cancelled")
    assert len(records) == 2
    row = records[-1][1]
    assert (row["queue_ms"], row["execution_ms"], row["total_ms"]) == (25, 100, 125)
    assert "private-response" not in str(row)
    assert records[0][1]["ended_at"] is None


def test_cancel_before_dispatch_and_while_executing(monkeypatch):
    async def scenario():
        started = asyncio.Event()
        records, sent = [], []
        async def execute(*args):
            started.set()
            await asyncio.Future()
        async def send(event):
            sent.append(event)
        monkeypatch.setattr("app.mcp_executor.execute", execute)
        relay = McpRelay(None,None,SimpleNamespace(id="ses"),SimpleNamespace(send=send),
                         SimpleNamespace(send_json=send),records.append)
        relay.routes = {ROUTE.name: ROUTE}
        async def call(rid,cid):
            await relay.observe(json.dumps({"type":"response.created","response":{"id":rid}}))
            await relay.observe(json.dumps({"type":"response.function_call_arguments.done",
                "response_id":rid,"call_id":cid,"name":ROUTE.name,"arguments":'{"private":"secret"}'}))
        await call("r1","c1")
        # Cancel synchronously before the newly created task runs.
        await relay.input({"type":"response.cancel"})
        await call("r2","c2")
        await asyncio.wait_for(started.wait(),1)
        await relay.input({"type":"response.cancel"})
        await relay.close()
        ends = [row for kind,row in records if row["ended_at"] is not None]
        assert len(ends) == 2 and all(row["status"] == "cancelled" for row in ends)
        assert ends[0]["execution_ms"] is None and ends[1]["execution_ms"] is not None
        assert len({r["id"] for r in ends}) == 2 and "secret" not in str(records)
        assert not sent
    asyncio.run(scenario())


def test_mcp_history_scope_upsert_and_retention(setup):
    admin, member, pending = signin(setup,"owner"), signin(setup,"member"), signin(setup,"pending")
    assert change(admin,profile(member),"approve").is_success
    assert settings(admin,retention_days=30,confirm_retention=True).is_success
    stamp = now()
    old = stamp-timedelta(days=40)
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            outside = User(issuer="https://outside.test",subject="outside",name="Outside",role="admin",status="active")
            db.add(outside)
            db.flush()
            for sid,uid,start,end,enabled in [
                    ("observed",profile(member)["id"],stamp,None,True),
                    ("admin-only",profile(admin)["id"],stamp,None,True),
                    ("foreign",outside.id,stamp,None,True),
                    ("legacy",profile(member)["id"],stamp,None,False),
                    ("old",profile(member)["id"],old,old,True)]:
                db.add(RealtimeSession(id=sid,user_id=uid,app_id="historical",app_version=1,
                       source="browser",model="cascade-local",started_at=start,ended_at=end,mcp_trace_enabled=enabled))
        async def capture():
            writer = TraceWriter(engine,"observed")
            for i in range(12):
                obs = CallObservation(writer.enqueue,"observed",f"{i:032x}",ROUTE,"private-rid")
                if i != 11:
                    obs.enter()
                    obs.finish("completed" if i%2 else "tool_error")
            await writer.close()
            assert not writer.dropped
        asyncio.run(capture())
        records=[]
        obs=CallObservation(records.append,"old","f"*32,ROUTE,"old-response")
        obs.enter()
        obs.finish("completed")
        persist(engine,"old",records)
        persist(engine,"old",[records[0]])  # Late pending cannot erase terminal outcome.
        with Session(engine) as db:
            assert db.get(RealtimeMcpCall,"f"*32).status=="completed"
        root="/api/me/sessions/"
        url=root+"observed/mcp-calls"
        data=member.get(url).json()
        assert data["total"]==12 and len(data["items"])==10
        assert len(member.get(url+"?page=2").json()["items"])==2
        assert member.get(url+"?page=0").status_code==422
        assert admin.get(url).is_success
        assert pending.get(url).status_code==403
        assert member.get(root+"admin-only/mcp-calls").status_code==404
        assert admin.get(root+"foreign/mcp-calls").status_code==404
        assert member.get(root+"legacy/mcp-calls").json()=={"trace_enabled":False,"total":0,"items":[]}
        assert member.get(root+"observed/responses").json()["mcp_trace_enabled"]
        page2=member.get(url+"?page=2")
        pending_rows=[r for r in page2.json()["items"] if r["status"]=="pending"]
        assert len(pending_rows)==1 and pending_rows[0]["total_ms"] is None
        assert "private-rid" not in page2.text
        assert maintenance(engine,setup)==(0,1)
        with Session(engine) as db:
            assert db.get(RealtimeMcpCall,"f"*32) is None
            assert db.get(RealtimeMcpCall,"0"*32) is not None
    finally:
        engine.dispose()
