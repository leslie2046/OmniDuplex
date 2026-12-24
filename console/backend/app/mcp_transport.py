"""Bounded Streamable HTTP transport; no model or database dependencies."""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
import json
import logging
from time import monotonic

import httpx

log = logging.getLogger("uvicorn.error.omniduplex.mcp")


@asynccontextmanager
async def mcp_session(connection, *, persistent=False):
    """A bounded logical MCP session; only Realtime retains it across calls."""
    headers = {"Accept": "application/json, text/event-stream"}
    if auth := connection.authorization.get_secret_value():
        headers["Authorization"] = auth
    endpoint = connection.endpoint.get_secret_value()
    async with AsyncExitStack() as stack:
        if not persistent:
            await stack.enter_async_context(asyncio.timeout(12))
        client = await stack.enter_async_context(httpx.AsyncClient(
            timeout=3, follow_redirects=False, trust_env=False,
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=4, keepalive_expiry=60)))
        sequence = 0

        async def request(method, params=None, rid=None):
            payload = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                payload["params"] = params
            if rid is not None:
                payload["id"] = rid
            async with client.stream("POST", endpoint, headers=dict(headers), json=payload) as response:
                if response.status_code not in (200, 202, 204):
                    if response.status_code == 404 and "Mcp-Session-Id" in headers:
                        rpc.expired = True
                    raise ValueError("HTTP failure")
                if session := response.headers.get("Mcp-Session-Id"):
                    if method == "initialize":
                        if len(session) > 4096 or not all(33 <= ord(c) <= 126 for c in session):
                            raise ValueError("invalid MCP session")
                        headers["Mcp-Session-Id"] = session
                    elif session != headers.get("Mcp-Session-Id"):
                        raise ValueError("unexpected MCP session")
                size = 0
                if rid is None:
                    # Consume the short notification response for HTTP keepalive.
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        size += len(chunk)
                        if size > 1048576:
                            raise ValueError("response too large")
                    return None
                if "text/event-stream" in response.headers.get("content-type", ""):
                    data = []
                    async for line in response.aiter_lines():
                        size += len(line)
                        if size > 1048576:
                            raise ValueError("response too large")
                        if line.startswith("data:"):
                            data.append(line[5:].lstrip())
                        elif not line and data:
                            event = json.loads("\n".join(data))
                            data = []
                            if isinstance(event, dict) and event.get("id") == rid:
                                return event["result"]
                    raise ValueError("missing response")
                body = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    body.extend(chunk)
                    if len(body) > 1048576:
                        raise ValueError("response too large")
                event = json.loads(body)
                if not isinstance(event, dict) or event.get("id") != rid:
                    raise ValueError("unexpected response")
                return event["result"]

        async def rpc(method, params=None, rid=None):
            nonlocal sequence
            if rid is not None:
                sequence += 1
                rid = sequence
            try:
                async with asyncio.timeout(12):
                    return await request(method, params, rid)
            except (asyncio.CancelledError, TimeoutError, httpx.TimeoutException):
                if method == "tools/call" and rid is not None and not rpc.expired:
                    # This exact request may already have been dispatched.
                    # Notify rather than repeat it; a server that never saw it
                    # can ignore the unique request ID.
                    try:
                        async with asyncio.timeout(.5):
                            await request("notifications/cancelled", {"requestId":rid}, None)
                    except Exception:
                        pass
                raise

        rpc.expired = False
        try:
            async with asyncio.timeout(12):
                stamp = monotonic()
                init = await rpc("initialize", {"protocolVersion": "2025-06-18",
                    "capabilities": {}, "clientInfo": {"name": "OmniDuplex Console", "version": "1"}}, 1)
                log.info("mcp_handshake phase=initialize elapsed_ms=%d", round((monotonic()-stamp)*1000))
                version = init["protocolVersion"]
                if version not in ("2025-03-26", "2025-06-18", "2025-11-25"):
                    raise ValueError("unsupported protocol")
                headers["MCP-Protocol-Version"] = version
                stamp = monotonic()
                await rpc("notifications/initialized")
                log.info("mcp_handshake phase=initialized elapsed_ms=%d", round((monotonic()-stamp)*1000))
                rpc.server_info = init.get("serverInfo", {})
            yield rpc
        finally:
            if "Mcp-Session-Id" in headers and not rpc.expired:
                try:
                    async with asyncio.timeout(2):
                        async with client.stream("DELETE", endpoint, headers=dict(headers)):
                            pass
                except (httpx.HTTPError, TimeoutError):
                    pass
