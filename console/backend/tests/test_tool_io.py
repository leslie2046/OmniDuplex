import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

from pydantic import SecretStr
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session

from app.models import Audit, RealtimeSession, RealtimeToolIO
from app.mcp_trace import CallObservation
from app.tool_io import ToolIOWriter, project, persist
from tests.test_access import change, profile, setup, signin

REF = "a"*32


def test_exact_terminal_observation():
    rows, captured = [], []
    route = SimpleNamespace(name="same-tool", server_id="s", tool_id="t")
    a = CallObservation(rows.append, "session", REF, route, "response", content=lambda *v: captured.append(v))
    b = CallObservation(rows.append, "session", "b"*32, route, "response", content=lambda *v: captured.append(v))
    a.enter()
    b.enter()
    b.arguments = '{"b":2}'
    b.finish("completed", '{"value":"second"}')
    a.finish("cancelled")
    a.finish("completed", '{"value":"late"}')
    assert captured == [("b"*32, '{"b":2}', '{"value":"second"}', "completed"), (REF, None, None, "cancelled")]
    assert not any("arguments" in row or "output" in row for _, row in rows)
    c = CallObservation(rows.append, "session", "c"*32, route, "response", content=lambda *v: captured.append(v))
    c.enter('{"private":"not allowed"}')
    c.finish("tool_not_authorized", "remote private content")
    assert captured[-1] == ("c"*32,None,None,"tool_not_authorized")


def test_projection_redacts_and_limits():
    _, view, raw = project(REF, '{"api_key":"fake-secret","nested":{"password":"secret2"},"city":"Beijing"}',
        json.dumps({"content":[{"type":"audio","data":"abc"},{"type":"text","text":"actual result"},
                                {"type":"image","data":"tiny"}], "access_token":"secret3"}),
        "completed")
    assert view["status"] == "recorded"
    assert "Beijing" in raw and "actual result" in raw
    assert all(f["redacted"] for f in view["fields"])
    assert all(s not in raw for s in ["fake-secret","secret2","secret3","abc","tiny"])
    _, view, raw = project(REF, json.dumps({"text":"文"*30000}, ensure_ascii=False), '"output"', "completed")
    assert view["status"] == "partial" and len(raw.encode()) <= 65536
    assert view["fields"][0]["truncated"]
    assert project(REF, 'malformed key private', None, "cancelled") is None
    _, invalid, raw = project(REF, 'malformed key private', None, "invalid_tool_arguments")
    assert "malformed key private" not in raw and invalid["status"] == "partial"
    _, nested, raw = project(REF, '{}', json.dumps({"content":[{"type":"text","text":json.dumps({"secret":"nested-secret"})}]}), "completed")
    assert "nested-secret" not in raw and nested["fields"][1]["redacted"]
    assert not nested["fields"][0]["redacted"]
    _, view, raw = project(REF, "private", "provider secret", "tool_not_authorized")
    assert view == {"status":"partial","fields":[{"label":"输出","value":"本地执行错误：tool_not_authorized","truncated":False,"redacted":False}]}


def test_owner_encryption_session_bound_and_retention(setup):
    admin, member = signin(setup,"owner"), signin(setup,"member")
    assert change(admin, profile(member), "approve").is_success
    owner, viewer = profile(admin)["id"], profile(member)["id"]
    app = admin.post("/api/me/apps", json={"name":"tool-private","model":"cascade"}).json()
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.add_all([RealtimeSession(id=id, user_id=owner, browser_user_id=viewer, app_id=app["id"],
                        app_version=1,source="browser",trace_enabled=True,mcp_trace_enabled=enabled)
                        for id,enabled in [("tool1",True),("tool2",True),("tool3",False)]])
        record = project(REF,'{"city":"Beijing"}','{"text":"actual result"}',"completed")
        persist(engine,setup,"tool1",[record])
        persist(engine,setup,"tool3",[record])
        url = f"/api/me/sessions/tool1/tool-io/{REF}"
        assert admin.get(url).status_code == 200
        result = member.get(url)
        assert result.status_code == 200 and result.headers["cache-control"] == "no-store"
        assert "actual result" in result.json()["fields"][1]["value"]
        assert result.json()["fields"][1]["redacted"] is False
        assert member.get(url.replace("tool1","tool2")).json() == {"status":"unavailable","fields":[]}
        assert member.get(url.replace("tool1","tool3")).json() == {"status":"unavailable","fields":[]}
        assert "actual result" not in member.get("/api/me/sessions/tool1/responses").text
        with Session(engine) as db:
            row = db.get(RealtimeToolIO,("tool1",REF))
            assert row.ciphertext.startswith("v1:") and "actual result" not in row.ciphertext
            audits = db.scalars(select(Audit).where(Audit.action=="tool_io.read")).all()
            assert {audit.actor_id for audit in audits} == {owner, viewer}
            assert all("actual result" not in audit.after for audit in audits)
        big = [project(f"{i:032x}", json.dumps({"text":"文"*30000}, ensure_ascii=False), '"'+("答"*30000)+'"', "completed") for i in range(1,15)]
        persist(engine,setup,"tool1",big)
        with Session(engine) as db:
            rows = db.scalars(select(RealtimeToolIO).where(RealtimeToolIO.session_id=="tool1")).all()
            assert sum(r.size_bytes for r in rows) <= 512*1024 and len(rows)<len(big)+1
        with Session(engine) as db, db.begin():
            db.execute(delete(RealtimeSession).where(RealtimeSession.id=="tool1"))
        with Session(engine) as db:
            assert db.get(RealtimeToolIO,("tool1",REF)) is None
        assert member.get(url).status_code==404
    finally:
        engine.dispose()


def test_queue_bound_and_storage_failure(monkeypatch):
    async def run():
        def fail(*args):
            raise RuntimeError("no raw content logged")
        monkeypatch.setattr("app.tool_io.persist",fail)
        writer=ToolIOWriter(None,None,"test")
        for i in range(100):
            writer.observe(f"{i:032x}", "input", "result", "completed")
        assert writer.queue.qsize()==8
        await writer.close()
    asyncio.run(run())


def test_actual_relay_out_of_order_and_unforwarded(monkeypatch):
    from app.mcp_relay import McpRelay
    from app.mcp_executor import ToolRoute
    async def run():
        results, forwarded, traces = [], [], []
        first, second = asyncio.Event(), asyncio.Event()
        async def execute(*args):
            arguments = args[4]
            await (first if arguments == '{"a":1}' else second).wait()
            return SimpleNamespace(request_id=args[-2], status="completed", elapsed_ms=1, output=arguments,
                                   private_arguments=arguments, private_output=arguments)
        async def send(raw):
            forwarded.append(raw)
        monkeypatch.setattr("app.mcp_executor.execute", execute)
        route = ToolRoute("test__lookup","lookup","test","tool_1","server_1",1)
        relay = McpRelay(None,None,SimpleNamespace(id="session",key_id="sdk"),SimpleNamespace(send=send),
                         SimpleNamespace(send_json=send),traces.append,lambda *v:results.append(v))
        relay.routes={route.name:route}
        await relay.observe(json.dumps({"type":"response.created","response":{"id":"r"}}))
        for cid,arg in (("one",'{"a":1}'),("two",'{"b":2}')):
            await relay.observe(json.dumps({"type":"response.function_call_arguments.done","response_id":"r",
                "call_id":cid,"name":route.name,"arguments":arg}))
        async with relay.lock:
            second.set()
            for _ in range(100):
                if results:
                    break
                await asyncio.sleep(.001)
            assert results[0][1:] == ('{"b":2}','{"b":2}',"completed")
            first.set()
            for _ in range(100):
                if len(results)==2:
                    break
                await asyncio.sleep(.001)
            assert results[1][1:] == ('{"a":1}','{"a":1}',"completed")
            assert results[0][0]!=results[1][0]
            relay.reset()
        await relay.close()
        assert not forwarded
        assert len(results)==2
        assert {v[0] for v in results} == {row["id"] for _,row in traces if row["status"]=="completed"}
    asyncio.run(run())


def test_executor_private_capture_redacts_exact_route_secret(monkeypatch):
    from app import mcp_executor
    route = mcp_executor.ToolRoute("test__lookup","lookup","test","tool_1","server_1",1)
    connection = SimpleNamespace(endpoint=SecretStr("https://example.test/mcp?auth=fixture_query_value"),
                                 authorization=SecretStr("Bearer fixture_header_value"))
    monkeypatch.setattr(mcp_executor,"routes",lambda *a:{route.name:route})
    monkeypatch.setattr(mcp_executor,"connection_for_route",lambda *a:connection)
    @asynccontextmanager
    async def scope(*a):
        async def rpc(*args):
            return {"content":[{"type":"text","text":"fixture_header_value fixture_query_value"}]}
        yield rpc, False
    monkeypatch.setattr(mcp_executor,"session_scope",scope)
    result = asyncio.run(mcp_executor.execute(None,None,None,route.name,'{"q":"fixture_query_value"}',route))
    assert result.status=="completed"
    assert "fixture_header_value" in result.output
    assert "fixture_query_value" not in result.private_arguments
    assert "fixture_header_value" not in result.private_output and "fixture_query_value" not in result.private_output
    def broken_redactor(connection):
        def redact(value):
            raise RuntimeError("unexpected redaction failure")
        return redact
    monkeypatch.setattr(mcp_executor,"connection_redactor",broken_redactor)
    result = asyncio.run(mcp_executor.execute(None,None,None,route.name,'{"q":"fixture_query_value"}',route))
    assert result.status=="completed" and result.private_arguments is None and result.private_output is None
    assert "fixture_header_value" in result.output


def test_relay_never_falls_back_to_raw_or_mismatched_result(monkeypatch):
    from app.mcp_relay import McpRelay
    from app.mcp_executor import ToolRoute
    async def run():
        records = []
        route = ToolRoute("test__lookup","lookup","test","tool_1","server_1",1)
        async def execute(*args):
            rid = args[-2] if args[4] == "{}" else "wrong"
            return SimpleNamespace(request_id=rid,status="completed",elapsed_ms=1,output="unredacted secret")
        async def send(raw):
            pass
        monkeypatch.setattr("app.mcp_executor.execute",execute)
        relay = McpRelay(None,None,SimpleNamespace(id="session",key_id="sdk"),SimpleNamespace(send=send),
                         SimpleNamespace(send_json=send),lambda _:None,lambda *v:records.append(v))
        relay.routes={route.name:route}
        await relay.observe(json.dumps({"type":"response.created","response":{"id":"r"}}))
        for cid,arg in (("one","{}"),("two",'{"q":1}')):
            await relay.observe(json.dumps({"type":"response.function_call_arguments.done","response_id":"r",
                "call_id":cid,"name":route.name,"arguments":arg}))
        await asyncio.gather(*list(relay.tasks))
        assert len(records)==2
        assert {v[1:] for v in records} == {(None,None,"completed"),(None,None,"tool_execution_failed")}
        await relay.close()
    asyncio.run(run())
