import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

from sqlalchemy import create_engine

from app import mcp_catalog, mcp_executor
from app.access import digest
from tests.test_access import change, profile, setup, signin


def test_executor_rechecks_live_permissions(setup, monkeypatch):
    async def discover(connection, label):
        return {"lookup": (None, None), "hidden": (None, None)}, None
    monkeypatch.setattr(mcp_catalog, "discover_tools", discover)
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    root = "/api/admin/mcp"
    spec = {"name": "Tools", "label": "test", "endpoint": "https://mcp.test/mcp?token=private", "authorization": "Bearer private", "enabled": True}
    server = admin.post(root, json=spec).json()
    url = root + "/" + server["id"]
    server = admin.post(url + "/discover").json()
    tool = next(t for t in server["tools"] if t["name"] == "lookup")
    server = admin.patch(url + "/tools", json={"version": server["version"], "tool_ids": [tool["id"]]}).json()
    app = member.post("/api/me/apps", json={"name": "Voice", "model": "cascade"}).json()
    app_url = "/api/me/apps/" + app["id"]
    saved = member.patch(app_url + "/mcp", json={"version": app["version"], "tool_ids": [tool["id"]]}).json()
    issued = member.post(app_url + "/keys", json={"name": "SDK"}).json()
    grant = SimpleNamespace(app_id=app["id"], version=saved["version"], model="cascade", binding=None,
                            user_id=profile(member)["id"], key_id=issued["key"]["id"], key_generation=0, session_digest=None)
    browser = SimpleNamespace(**{**vars(grant), "key_id": None,
        "session_digest": digest(member.cookies[setup.cookie("session")])})
    calls = []

    @asynccontextmanager
    async def session(connection):
        assert connection.endpoint.get_secret_value() == spec["endpoint"]
        assert connection.authorization.get_secret_value() == spec["authorization"]
        async def rpc(method, params, rid):
            if method == "tools/list":
                return {"tools": [{"name": name, "description": "Lookup",
                                   "inputSchema": {"type": "object"}} for name in ("lookup", "hidden")]}
            assert method == "tools/call"
            calls.append(params)
            return {"content": [{"type": "text", "text": "ok"}]}
        yield rpc

    monkeypatch.setattr(mcp_executor, "mcp_session", session)
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        routes = mcp_executor.routes(engine, setup, grant)
        assert set(routes) == {"test__lookup"}
        assert mcp_executor.routes(engine, setup, browser) == routes
        assert mcp_executor.routes(engine, setup, SimpleNamespace(**{**vars(grant), "version": 1})) == {}
        specs, advertised = asyncio.run(mcp_executor.definitions(engine, setup, grant))
        assert [s["name"] for s in specs] == ["test__lookup"]
        assert advertised == routes
        route = advertised["test__lookup"]

        def execute(name="test__lookup", args='{"q":"hello"}', actor=grant, expected=route):
            return asyncio.run(mcp_executor.execute(engine, setup, actor, name, args, expected))

        assert execute("test__hidden").status == "tool_not_authorized"
        assert execute(args="[]").status == "invalid_tool_arguments"
        assert not calls
        done = execute()
        assert done.status == "completed"
        assert json.loads(done.output)["content"][0]["text"] == "ok"
        assert calls == [{"name": "lookup", "arguments": {"q": "hello"}}]
        assert done.request_id and done.elapsed_ms >= 0
        assert "private" not in done.output

        server = admin.patch(url, json={**spec, "enabled": False, "version": server["version"]}).json()
        assert execute().status == "tool_not_authorized"
        server = admin.patch(url, json={**spec, "version": server["version"]}).json()
        assert execute().status == "tool_not_authorized"  # Old route is stale even after re-enable.
        fresh = mcp_executor.routes(engine, setup, grant)["test__lookup"]
        assert execute(expected=fresh).status == "completed"
        assert member.post(app_url + "/keys/" + issued["key"]["id"] + "/revoke").is_success
        assert execute(expected=fresh).status == "tool_not_authorized"
        assert execute(actor=browser, expected=fresh).status == "completed"
        assert member.post("/auth/logout").is_success
        assert execute(actor=browser, expected=fresh).status == "tool_not_authorized"
        assert len(calls) == 3
    finally:
        engine.dispose()


def test_reuse_preserves_every_authorization_check_and_never_replays(monkeypatch):
    from app.mcp_sessions import SessionPool

    async def scenario():
        route = mcp_executor.ToolRoute("test__lookup","lookup","test","tool","server",1)
        active = {route.name:route}
        opened, invoked, checks = [], [], []
        cred = object()
        def allowed(*args):
            checks.append(True)
            return dict(active)
        monkeypatch.setattr(mcp_executor, "routes", allowed)
        monkeypatch.setattr(mcp_executor, "connection_for_route", lambda *a:cred)
        @asynccontextmanager
        async def session(connection, persistent=False):
            assert persistent and connection is cred
            opened.append(True)
            async def rpc(method, params, rid):
                if method == "tools/list":
                    return {"tools":[{"name":"lookup","inputSchema":{"type":"object"}}]}
                invoked.append(params)
                if len(invoked) == 2:
                    active.clear()  # revoked while remote execution was in flight
                return {"content":[{"type":"text","text":"fixture-only"}]}
            yield rpc
        monkeypatch.setattr(mcp_executor, "mcp_session", session)
        pool = SessionPool()
        try:
            _, advertised = await mcp_executor.definitions(None,None,None,pool)
            assert advertised == {route.name:route}
            checks.clear()
            first = await mcp_executor.execute(None,None,None,route.name,"{}",route,"first",pool)
            assert first.status == "completed" and len(checks) == 3
            checks.clear()
            second = await mcp_executor.execute(None,None,None,route.name,"{}",route,"second",pool)
            assert second.status == "tool_not_authorized" and len(checks) == 3
            assert "fixture-only" not in second.output
            third = await mcp_executor.execute(None,None,None,route.name,"{}",route,"third",pool)
            assert third.status == "tool_not_authorized"
            assert len(invoked) == 2 and len(opened) == 1
        finally:
            await pool.close()

    asyncio.run(scenario())
