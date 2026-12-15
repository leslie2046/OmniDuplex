import asyncio
import json

import httpx

from app import mcp_catalog
from app.config import McpConnection


def test_streamable_discovery(monkeypatch):
    original = httpx.AsyncClient
    methods = []

    def handler(request):
        assert request.url.host == "mcp.test"
        if request.method == "GET":
            assert request.url.path in ("/favicon.ico", "/") and not request.url.query
            assert "authorization" not in request.headers
            return httpx.Response(404)
        assert request.headers["authorization"] == "Bearer test-only"
        if request.method == "DELETE":
            assert request.headers["mcp-session-id"] == "session-test"
            return httpx.Response(204)
        payload = json.loads(request.content)
        method = payload["method"]
        methods.append(method)
        if method == "initialize":
            return httpx.Response(200, headers={"Mcp-Session-Id": "session-test"},
                                  json={"jsonrpc": "2.0", "id": 1,
                                        "result": {"protocolVersion": "2025-06-18"}})
        assert request.headers["mcp-session-id"] == "session-test"
        if method == "notifications/initialized":
            return httpx.Response(202)
        assert method == "tools/list"
        data = {"jsonrpc": "2.0", "id": payload["id"],
                "result": {"tools": [{"name": "lookup"}, {"name": "bad space"}]}}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="data: " + json.dumps(data) + "\n\n")

    def client(**kwargs):
        assert not kwargs["follow_redirects"]
        assert not kwargs["trust_env"]
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(mcp_catalog.httpx, "AsyncClient", client)
    connection = McpConnection(endpoint="https://mcp.test/mcp", authorization="Bearer test-only")
    assert asyncio.run(mcp_catalog.discover_tools(connection, "test")) == ({"lookup": (None, None)}, None)
    assert methods == ["initialize", "notifications/initialized", "tools/list"]
