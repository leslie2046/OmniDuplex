"""Bounded, server-side MCP icon and tool metadata discovery."""
import asyncio
import base64
import binascii
import json
import ipaddress
import re
from html.parser import HTMLParser
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit

import httpx
import tldextract

MAX_ICON_BYTES = 64 * 1024
MAX_HTML_BYTES = 128 * 1024
MAX_SCHEMA_BYTES = 16 * 1024
MAX_DESCRIPTION = 4000
# Use a bundled PSL snapshot rather than downloading suffix data at runtime.
_SUFFIX = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None, include_psl_private_domains=True)
_INDEX_HOSTS = {'www.google.com', 't0.gstatic.com', 't1.gstatic.com', 't2.gstatic.com', 't3.gstatic.com', 'www.gstatic.com'}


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


class _IconLinks(HTMLParser):
    """Only read icon declarations, never execute scripts or follow HTML base URLs."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.sources = []

    def handle_starttag(self, tag, attrs):
        if tag != "link" or len(self.sources) >= 8:
            return
        values = dict(attrs)
        rel = (values.get("rel") or "").lower().split()
        source = values.get("href")
        if isinstance(source, str) and ("icon" in rel or "apple-touch-icon" in rel):
            self.sources.append(source)


def _public_domain(host):
    """Only derive an ICANN registrable domain, never send an internal host or tenant."""
    if not host:
        return None
    try:
        ipaddress.ip_address(host)
        return None
    except ValueError:
        pass
    try:
        name = host.rstrip(".").encode("idna").decode("ascii").lower()
        if len(name) > 253 or not re.fullmatch(r"[a-z0-9.-]+", name):
            return None
        parts = _SUFFIX(name)
        if not parts.domain or not parts.suffix or parts.is_private or parts.suffix == "onion":
            return None
        return parts.top_domain_under_public_suffix
    except (UnicodeError, ValueError):
        return None


async def _image_response(response):
    if response.status_code != 200:
        return None
    data = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=8192):
        data.extend(chunk)
        if len(data) > MAX_ICON_BYTES:
            return None
    return _raster_icon(bytes(data))


async def _site_icon(root, blocked_path, server_info, redact, budget=3):
    """Read icons from one origin, without following arbitrary redirects."""
    icons = server_info.get("icons", []) if isinstance(server_info, dict) else []

    def candidate(source):
        if not isinstance(source, str) or len(source) > 2048:
            return None
        try:
            url = urljoin(root, source)
            parsed = urlsplit(url)
            if (_origin(url) == _origin(root) and not parsed.query and not parsed.fragment
                    and parsed.username is None and parsed.password is None
                    and (parsed.path or "/") != blocked_path and redact(url) == url):
                return url
        except ValueError:
            pass
        return None

    candidates = []
    if isinstance(icons, list):
        for item in icons[:8]:
            if not isinstance(item, dict):
                continue
            source = item.get("src")
            if isinstance(source, str) and source.startswith("data:"):
                if icon := _data_icon(source):
                    return icon
            elif url := candidate(source):
                candidates.append(url)
    if favicon := candidate("/favicon.ico"):
        candidates.append(favicon)
    candidates = list(dict.fromkeys(candidates))[:4]

    async def fetch_icon(client, url):
        try:
            async with client.stream("GET", url, headers={"Accept": "image/*"}) as response:
                return await _image_response(response)
        except (httpx.HTTPError, ValueError):
            return None

    try:
        async with asyncio.timeout(budget):
            async with httpx.AsyncClient(timeout=1.5, follow_redirects=False, trust_env=False) as client:
                for url in candidates:
                    if icon := await fetch_icon(client, url):
                        return icon
                if not candidate(root):
                    return None
                links = _IconLinks()
                async with client.stream("GET", root, headers={"Accept": "text/html"}) as response:
                    if response.status_code != 200 or "text/html" not in response.headers.get("content-type", "").lower():
                        return None
                    html = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        html.extend(chunk[:MAX_HTML_BYTES-len(html)])
                        if len(html) >= MAX_HTML_BYTES:
                            break
                    links.feed(html.decode(response.encoding or "utf-8", errors="replace"))
                seen = set(candidates)
                for source in links.sources:
                    if source.startswith("data:"):
                        if icon := _data_icon(source):
                            return icon
                    elif (url := candidate(source)) and url not in seen:
                        seen.add(url)
                        if icon := await fetch_icon(client, url):
                            return icon
    except (TimeoutError, httpx.HTTPError, ValueError, UnicodeError, LookupError):
        pass
    return None


async def _indexed_icon(domain):
    """Dify-style domain-only favicon lookup with fixed HTTPS redirect destinations."""
    url = "https://www.google.com/s2/favicons?" + urlencode({"domain": domain, "sz": 128})
    try:
        async with asyncio.timeout(3):
            async with httpx.AsyncClient(timeout=1.5, follow_redirects=False, trust_env=False) as client:
                for _ in range(4):
                    target = urlsplit(url)
                    if (target.scheme != "https" or target.hostname not in _INDEX_HOSTS
                            or target.port not in (None, 443) or target.username is not None
                            or target.password is not None or target.fragment):
                        return None
                    async with client.stream("GET", url, headers={"Accept": "image/*"}) as response:
                        if response.status_code in (301, 302, 303, 307, 308):
                            location = response.headers.get("location")
                            if not location:
                                return None
                            url = urljoin(url, location)
                            continue
                        return await _image_response(response)
    except (TimeoutError, httpx.HTTPError, ValueError):
        pass
    return None


async def discover_icon(connection, server_info):
    """Discover MCP metadata, endpoint website, public parent website, favicon index.

    No provider mapping. Only the public registrable domain may be sent to the
    index; no full endpoint, subdomain, path, query or credentials. Internal/IP
    and private-suffix endpoints use their own origin only.
    """
    target = urlsplit(connection.endpoint.get_secret_value())
    root = f"{target.scheme}://{target.netloc}/"
    redact = connection_redactor(connection)
    if icon := await _site_icon(root, target.path or "/", server_info, redact):
        return icon
    domain = _public_domain(target.hostname)
    if not domain:
        return None
    # The parent website is also useful on networks where Google is unavailable.
    roots = [f"https://{host}/" for host in (domain, "www." + domain)
             if _origin(f"https://{host}/") != _origin(root)]
    if roots:
        icons = await asyncio.gather(*(_site_icon(site, None, {}, redact, budget=2) for site in roots))
        for icon in icons:
            if icon:
                return icon
    return await _indexed_icon(domain)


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
