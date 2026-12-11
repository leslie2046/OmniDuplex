"""Standalone, authenticated MCP transport relay. No inference dependencies."""
import asyncio
import hmac
import json
import os
import re
from urllib.parse import urlsplit

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
MCP_PROXY_KEY = os.getenv("OMNI_MCP_PROXY_KEY", "")
MCP_PROXY_ORIGINS = os.getenv("OMNI_MCP_ALLOWED_ORIGINS", "")
MCP_PROXY_ALIASES = os.getenv("OMNI_MCP_PROXY_ALIASES") or "{}"
MCP_PROXY_SLOTS = asyncio.Semaphore(32)
JUHE_TOKEN = os.getenv("OMNI_MCP_JUHE_TOKEN", "")

def mcp_origin(value):
    if not isinstance(value, str) or len(value) > 8192 or any(ord(c) < 33 or ord(c) == 127 for c in value) or "\\" in value:
        raise ValueError("Invalid MCP URL")
    u = urlsplit(value)
    if u.scheme != "https" or not u.hostname or u.username is not None or u.password is not None or u.fragment or "%" in u.netloc:
        raise ValueError("MCP relay requires a trusted HTTPS URL")
    port = u.port or 443
    return (u.scheme, u.hostname.lower(), port)


def mcp_target(value, origins):
    origin = mcp_origin(value)
    allowed = set()
    for entry in origins.split(","):
        if not entry.strip():
            continue
        raw = entry.strip()
        u = urlsplit(raw)
        if u.path not in ("", "/") or u.query:
            raise ValueError("MCP allowlist entries must be HTTPS origins")
        allowed.add(mcp_origin(raw))
    if origin not in allowed:
        raise ValueError("MCP origin not allowed")
    # HTTPX and URL parser must agree on the destination.
    parsed = httpx.URL(value)
    if (parsed.scheme, parsed.host.lower(), parsed.port or 443) != origin:
        raise ValueError("Ambiguous MCP URL")
    return parsed


def apply_juhe_token(target, alias, token):
    """Only the explicit trusted Juhe alias and exact MCP endpoint receive the secret."""
    if (alias == "juhe" and token
            and mcp_origin(str(target)) == ("https", "mcp.juhe.cn", 443)
            and target.raw_path.split(b"?", 1)[0] == b"/mcp"
            and "token" not in target.params):
        return target.copy_merge_params({"token": token})
    return target


def mcp_headers(value):
    if not isinstance(value, dict) or len(value) > 32:
        raise ValueError("Invalid MCP headers")
    blocked = {"host", "connection", "content-length", "transfer-encoding", "cookie", "origin",
               "referer", "upgrade", "te", "trailer", "keep-alive", "expect", "accept-encoding",
               "forwarded", "via"}
    result = {}
    for k, v in value.items():
        if (not isinstance(k, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", k)
                or not isinstance(v, str) or len(v) > 8192
                or any(ord(c) < 32 or ord(c) > 126 for c in v)):
            raise ValueError("Invalid MCP header")
        low = k.lower()
        if low in blocked or low.startswith(("proxy-", "x-forwarded-", "x-omni-", "sec-")):
            raise ValueError("Forbidden MCP header")
        result[k] = v
    return result


@app.api_route("/mcp-relay", methods=["GET", "POST", "DELETE"])
async def mcp_relay(request: Request):
    # Explicit deployment opt-in, separate secret, exact trusted HTTPS origins.
    # No redirects, ambient proxy credentials, cookies or arbitrary response types.
    auth = request.headers.get("x-omni-mcp-key", "")
    if not MCP_PROXY_KEY or not hmac.compare_digest(auth.encode(), MCP_PROXY_KEY.encode()):
        return JSONResponse({"error": "MCP relay unauthorized"}, status_code=401)
    try:
        target = mcp_target(request.headers.get("x-omni-mcp-url", ""), MCP_PROXY_ORIGINS)
        alias = request.headers.get("x-omni-mcp-alias")
        if alias is not None:
            aliases = json.loads(MCP_PROXY_ALIASES)
            if not isinstance(aliases, dict) or alias not in aliases:
                raise ValueError("Unknown MCP alias")
            if mcp_origin(str(target)) != mcp_origin(aliases[alias]):
                raise ValueError("Alias origin mismatch")
        target = apply_juhe_token(target, alias, JUHE_TOKEN)
        headers = mcp_headers(json.loads(request.headers.get("x-omni-mcp-headers", "{}")))
    except (ValueError, TypeError, UnicodeError, KeyError):
        return JSONResponse({"error": "Invalid or disallowed MCP target/headers"}, status_code=403)
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 1024*1024:
            return JSONResponse({"error": "MCP request too large"}, status_code=413)
    if MCP_PROXY_SLOTS.locked():
        return JSONResponse({"error": "MCP relay busy"}, status_code=429)
    await MCP_PROXY_SLOTS.acquire()
    client = None
    upstream = None
    async def cleanup():
        try:
            if upstream is not None:
                await upstream.aclose()
        finally:
            try:
                if client is not None:
                    await client.aclose()
            finally:
                MCP_PROXY_SLOTS.release()
    try:
        client = httpx.AsyncClient(follow_redirects=False, trust_env=False,
                                   timeout=httpx.Timeout(3600, connect=10, write=30, pool=10))
        upstream = await client.send(client.build_request(request.method, target, headers=headers,
                                                          content=bytes(body)), stream=True)
        status = upstream.status_code
        content_type = upstream.headers.get("content-type", "").split(";")[0].strip().lower()
        out = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
               "Content-Security-Policy": "default-src 'none'; sandbox"}
        for key in ("mcp-session-id", "mcp-protocol-version"):
            if key in upstream.headers:
                out[key] = upstream.headers[key]
        if status >= 400:
            await cleanup()
            return JSONResponse({"error": "MCP upstream HTTP " + str(status)}, status_code=status, headers=out)
        if 300 <= status < 400:
            await cleanup()
            return JSONResponse({"error": "MCP redirects are disabled"}, status_code=502, headers=out)
        if status in (202, 204):
            await cleanup()
            return Response(status_code=status, headers=out)
        if content_type not in ("application/json", "text/event-stream"):
            await cleanup()
            return JSONResponse({"error": "Unsupported MCP upstream content type"}, status_code=502, headers=out)
        async def stream():
            count = 0
            try:
                async for chunk in upstream.aiter_bytes():
                    count += len(chunk)
                    if count > 32*1024*1024:
                        break
                    yield chunk
            finally:
                await cleanup()
        return StreamingResponse(stream(), status_code=status, media_type=content_type, headers=out)
    except asyncio.CancelledError:
        await cleanup()
        raise
    except Exception:
        await cleanup()
        return JSONResponse({"error": "MCP upstream connection failed"}, status_code=502)


@app.get("/health")
async def health():
    return {"status": "ok", "enabled": bool(MCP_PROXY_KEY and MCP_PROXY_ORIGINS)}
