import asyncio
import base64
from contextlib import asynccontextmanager

from app import mcp_catalog, mcp_metadata
from app.config import McpConnection
from app.credential_preview import authorization_preview, endpoint_preview, key_preview


def test_previews_hide_path_query_and_short_credentials():
    assert endpoint_preview("https://mcp.test/secret-path?token=abcdef&private-name=xyz") == (
        "https://mcp.test/******?token=********&******=********")
    assert authorization_preview("Bearer a-secret") == "Bearer ********"
    assert key_preview("short") == "********"
    assert key_preview("sk-secret-example-1234") == "sk-********1234"


def test_discovery_uses_remote_metadata_without_calling_tool(monkeypatch):
    connection = McpConnection(endpoint="https://mcp.test/private-path?token=fixture-secret",
                               authorization="Bearer another-secret")
    # A small fixture with a passive PNG signature is sufficient for the signature gate.
    data = b"\x89PNG\r\n\x1a\n" + b"fixture"
    icon = "data:image/png;base64," + base64.b64encode(data).decode()

    @asynccontextmanager
    async def session(conn):
        assert conn is connection

        async def rpc(method, params, rid):
            assert method == "tools/list"
            return {"tools": [{"name": "lookup", "description": "fixture-secret private-path",
                "inputSchema": {"type": "object", "properties": {"q": {
                    "type": "string", "description": "another-secret"}}}}]}

        rpc.server_info = {"icons": [{"src": icon}]}
        yield rpc

    monkeypatch.setattr(mcp_catalog, "mcp_session", session)
    tools, discovered = asyncio.run(mcp_catalog.discover_tools(connection, "fixture"))
    assert discovered == icon
    description, schema = tools["lookup"]
    assert "fixture-secret" not in description and "private-path" not in description
    assert "another-secret" not in schema
    assert '"type": "string"' in schema
    assert mcp_metadata._raster_icon(b"<svg onload='alert(1)'/>") is None
    assert mcp_metadata._raster_icon(b"\x89PNG\r\n\x1a\n" + b"x" * 65536) is None
