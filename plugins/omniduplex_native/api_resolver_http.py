"""Private Console HTTP client lifetime; no configuration or credential cache."""
from contextlib import asynccontextmanager
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx


class _RejectCookies(DefaultCookiePolicy):
    def set_ok(self, cookie, request):
        return False

    def return_ok(self, cookie, request):
        return False


def resolver_http_client(*, transport=None):
    # Private resolver requests have an explicit deployment-token header.
    # Never retain or relay issuer/tenant state from HTTP response cookies.
    return httpx.AsyncClient(timeout=3, trust_env=False, follow_redirects=False,
                             transport=transport, cookies=CookieJar(policy=_RejectCookies()))


@asynccontextmanager
async def request_client(existing=None, *, transport=None):
    if existing is not None:
        yield existing
    else:
        async with resolver_http_client(transport=transport) as client:
            yield client


class ResolverTiming:
    """One bounded request-local summary; never read HTTP trace payloads."""
    def __init__(self, kind):
        from time import monotonic
        self.now = monotonic
        self.started = self.now()
        self.kind = kind
        self.points = {}
        self.outcome = "not_completed"

    def mark(self, name):
        self.points.setdefault(name, round((self.now() - self.started)*1000))

    async def trace(self, name, _info):
        marks = {
            "connection.connect_tcp.started": "tcp_start_ms",
            "connection.connect_tcp.complete": "tcp_end_ms",
            "connection.start_tls.started": "tls_start_ms",
            "connection.start_tls.complete": "tls_end_ms",
            "http11.send_request_body.complete": "request_sent_ms",
            "http2.send_request_body.complete": "request_sent_ms",
        }
        if name in marks:
            self.mark(marks[name])

    def headers(self, response):
        self.mark("headers_ms")
        for field in ("queue", "lookup", "input", "return", "encode", "handler"):
            value = response.headers.get("X-OD-Resolver-" + field + "-Ms", "")
            if value.isascii() and value.isdecimal() and len(value) <= 8:
                self.points["server_" + field + "_ms"] = int(value)

    def finish(self):
        import json
        import logging
        from omniduplex_native.api_resolver_cache import PREWARM_LOOKUP
        from omniduplex_native import otel_logs
        purpose = "prewarm" if PREWARM_LOOKUP.get() else "task"
        self.mark("total_ms")
        ref={}
        if self.kind=="llm":
            from omniduplex_native.api_llm_timing import CURRENT
            current=CURRENT.get()
            if current is not None:ref={"request_ref":current.ref}
        logging.getLogger("uvicorn.error").info("API resolver timing %s",
            json.dumps({"kind": self.kind, "purpose": purpose, "outcome": self.outcome, **ref, **self.points}, separators=(",", ":")))
        otel_logs.emit_detail(self.kind, "provider.resolver.timing.finished", phase=purpose + "_" + self.outcome,
                              timing=self.points,**ref)
