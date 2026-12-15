import asyncio
import base64
from contextlib import asynccontextmanager

import httpx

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


def test_icon_discovery_reads_public_html_without_forwarding_secrets(monkeypatch):
    original = httpx.AsyncClient
    connection = McpConnection(endpoint="https://mcp.test/mcp?token=fixture-secret",
                               authorization="Bearer another-secret")
    image = b"\x89PNG\r\n\x1a\n" + b"fixture"
    visited = []

    def handler(request):
        assert request.method == "GET"
        assert request.url.host == "mcp.test"
        assert not request.url.query
        assert "authorization" not in request.headers
        visited.append(request.url.path)
        if request.url.path == "/favicon.ico":
            return httpx.Response(404)
        if request.url.path == "/":
            return httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"}, text="""
                <link rel="icon" href="https://outside.test/icon.png">
                <link rel="icon" href="/mcp?token=fixture-secret">
                <link rel="icon" href="/mcp">
                <link rel="apple-touch-icon" href="/assets/brand.png">
            """)
        assert request.url.path == "/assets/brand.png"
        return httpx.Response(200, content=image)

    def client(**kwargs):
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(mcp_metadata.httpx, "AsyncClient", client)
    result = asyncio.run(mcp_metadata.discover_icon(connection, {}))
    assert result == "data:image/png;base64," + base64.b64encode(image).decode()
    assert visited == ["/favicon.ico", "/", "/assets/brand.png"]


def test_public_domain_uses_psl_without_private_names():
    assert mcp_metadata._public_domain("mcp.juhe.cn") == "juhe.cn"
    assert mcp_metadata._public_domain("api.service.example.co.uk") == "example.co.uk"
    assert mcp_metadata._public_domain("127.0.0.1") is None
    assert mcp_metadata._public_domain("fd00::1") is None
    assert mcp_metadata._public_domain("mcp.internal") is None
    assert mcp_metadata._public_domain("mcp.test") is None
    assert mcp_metadata._public_domain("tenant.github.io") is None


def test_automatic_icon_lookup_uses_parent_website(monkeypatch):
    original = httpx.AsyncClient
    connection = McpConnection(endpoint="https://mcp.example.co.uk/private?token=fixture-secret",
                               authorization="Bearer another-secret")
    image = b"\x89PNG\r\n\x1a\n" + b"fixture"
    visited = []

    def handler(request):
        assert not request.url.query
        assert "authorization" not in request.headers
        visited.append((request.url.host, request.url.path))
        if request.url.host == "example.co.uk" and request.url.path == "/favicon.ico":
            return httpx.Response(200, content=image)
        assert request.url.host in ("mcp.example.co.uk", "example.co.uk", "www.example.co.uk")
        return httpx.Response(404)

    monkeypatch.setattr(mcp_metadata.httpx, "AsyncClient",
                        lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    assert asyncio.run(mcp_metadata.discover_icon(connection, {})) == (
        "data:image/png;base64," + base64.b64encode(image).decode())
    assert ("example.co.uk", "/favicon.ico") in visited


def test_favicon_index_receives_only_public_domain_and_checks_redirects(monkeypatch):
    original = httpx.AsyncClient
    image = b"\x89PNG\r\n\x1a\n" + b"fixture"
    connection = McpConnection(endpoint="https://mcp.example.co.uk/private?token=fixture-secret",
                               authorization="Bearer another-secret")
    visited = []
    redirect = "https://t2.gstatic.com/faviconV2?size=128"

    def handler(request):
        assert request.method == "GET"
        assert "authorization" not in request.headers
        assert "fixture-secret" not in str(request.url)
        assert "another-secret" not in str(request.url)
        visited.append(request.url.host)
        if request.url.host == "www.google.com":
            assert request.url.path == "/s2/favicons"
            assert dict(request.url.params) == {"domain": "example.co.uk", "sz": "128"}
            return httpx.Response(302, headers={"location": redirect})
        if request.url.host == "t2.gstatic.com":
            return httpx.Response(200, content=image)
        assert request.url.host in ("mcp.example.co.uk", "example.co.uk", "www.example.co.uk")
        assert not request.url.query
        return httpx.Response(404)

    def client(**kwargs):
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(mcp_metadata.httpx, "AsyncClient", client)
    result = asyncio.run(mcp_metadata.discover_icon(connection, {}))
    assert result == "data:image/png;base64," + base64.b64encode(image).decode()
    assert visited[-2:] == ["www.google.com", "t2.gstatic.com"]
    redirect = "http://127.0.0.1:8080/secret"
    visited.clear()
    assert asyncio.run(mcp_metadata.discover_icon(connection, {})) is None
    assert visited[-1] == "www.google.com"
