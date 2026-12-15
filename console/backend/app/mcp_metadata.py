"""Bounded, server-side MCP icon and tool metadata discovery."""
import asyncio
import base64
import binascii
import json
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

import httpx

MAX_ICON_BYTES = 64 * 1024
MAX_SCHEMA_BYTES = 16 * 1024
MAX_DESCRIPTION = 4000


def _raster_icon(data):
    """Only allow known passive raster signatures; never serve arbitrary SVG/HTML."""
    if not data or len(data) > MAX_ICON_BYTES:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif data.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif data[:6] in (b"GIF87a", b"GIF89a"):
        mime = "image/gif"
    elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        mime = "image/webp"
    elif data.startswith(b"\x00\x00\x01\x00"):
        mime = "image/x-icon"
    else:
        return None
    return f"data:{mime};base64," + base64.b64encode(data).decode("ascii")


def _data_icon(source):
    if len(source) > MAX_ICON_BYTES * 2:
        return None
    head, sep, encoded = source.partition(",")
    if not sep or not head.lower().endswith(";base64"):
        return None
    try:
        return _raster_icon(base64.b64decode(encoded, validate=True))
    except (ValueError, binascii.Error):
        return None


def _origin(url):
    target = urlsplit(url)
    return (target.scheme, target.hostname, target.port or (443 if target.scheme == "https" else 80))


async def discover_icon(connection, server_info):
    """Try initialize.serverInfo.icons, then same-origin /favicon.ico.
    Never forward Authorization, endpoint query, or a browser-side remote URL.
    """
    endpoint = connection.endpoint.get_secret_value()
    target = urlsplit(endpoint)
    root = f"{target.scheme}://{target.netloc}/"
    icons = server_info.get("icons", []) if isinstance(server_info, dict) else []
    candidates = []
    if isinstance(icons, list):
        for item in icons[:8]:
            if isinstance(item, dict) and isinstance(item.get("src"), str):
                source = item["src"]
                if source.startswith("data:"):
                    if icon := _data_icon(source):
                        return icon
                elif len(source) <= 2048:
                    try:
                        url = urljoin(root, source)
                        parsed = urlsplit(url)
                        if (_origin(url) == _origin(root) and not parsed.query and not parsed.fragment
                                and parsed.username is None and parsed.password is None
                                and parsed.path != target.path):
                            candidates.append(url)
                    except ValueError:
                        continue
    candidates = list(dict.fromkeys(candidates[:3] + [urljoin(root, "favicon.ico")]))
    try:
        async with asyncio.timeout(3):
            async with httpx.AsyncClient(timeout=1.5, follow_redirects=False, trust_env=False) as client:
                for url in candidates:
                    try:
                        async with client.stream("GET", url, headers={"Accept": "image/*"}) as response:
                            if response.status_code != 200:
                                continue
                            data = bytearray()
                            async for chunk in response.aiter_bytes(chunk_size=8192):
                                data.extend(chunk)
                                if len(data) > MAX_ICON_BYTES:
                                    break
                            if icon := _raster_icon(bytes(data)):
                                return icon
                    except (httpx.HTTPError, ValueError):
                        continue
    except (TimeoutError, httpx.HTTPError):
        pass
    return None


def connection_redactor(connection):
    endpoint = connection.endpoint.get_secret_value()
    auth = connection.authorization.get_secret_value()
    target = urlsplit(endpoint)
    secrets = {endpoint, auth, auth.split(" ", 1)[-1] if auth else ""}
    secrets.update(v for _, v in parse_qsl(target.query, keep_blank_values=False))
    # Custom MCP paths may contain access tokens.
    secrets.update(unquote(part) for part in target.path.split("/") if len(part) >= 8)
    needles = sorted(secrets - {""}, key=len, reverse=True)

    def redact(value):
        for secret in needles:
            value = value.replace(secret, "[redacted]")
            value = value.replace(json.dumps(secret, ensure_ascii=True)[1:-1], "[redacted]")
        return value
    return redact


def tool_metadata(item, redact):
    if not isinstance(item, dict):
        return None, None
    desc = item.get("description")
    description = redact(desc)[:MAX_DESCRIPTION] if isinstance(desc, str) else None
    schema = item.get("inputSchema")
    schema_json = None
    if isinstance(schema, dict) and schema.get("type") == "object":
        try:
            raw = json.dumps(schema, ensure_ascii=True, allow_nan=False, indent=2)
            if len(raw.encode()) <= MAX_SCHEMA_BYTES:
                safe = redact(raw)
                if len(safe.encode()) <= MAX_SCHEMA_BYTES and isinstance(json.loads(safe), dict):
                    schema_json = safe
        except (ValueError, RecursionError, UnicodeError):
            pass
    return description, schema_json
