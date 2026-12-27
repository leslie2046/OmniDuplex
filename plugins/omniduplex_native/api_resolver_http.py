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
