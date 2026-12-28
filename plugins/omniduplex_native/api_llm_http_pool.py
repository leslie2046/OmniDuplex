"""Version-scoped provider transport leases, not an authorization/cache layer."""
import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass
import hashlib
import json
from http.cookiejar import CookieJar
from time import monotonic

import httpx

from .api_resolver_http import _RejectCookies

MAX_SCOPES = 8
IDLE_SECONDS = 30
MAX_AGE_SECONDS = 300


def digest(values):
    return hashlib.sha256(json.dumps(values, ensure_ascii=True, separators=(",", ":")).encode()).digest()


def route_identity(route):
    return digest([route.get("route"), route.get("connection_ref"), route.get("model_id")])


@dataclass(eq=False, repr=False)
class _Lease:
    client: httpx.AsyncClient
    logical: bytes
    route: bytes
    created: float
    last: float
    active: int = 0
    retired: bool = False


@dataclass(eq=False,repr=False)
class AuthorityTicket:
    route: bytes
    logical: bytes
    valid: bool = True


class LLMHTTPPool:
    """Only a freshly authorized actual request may check out a connection.

    One client per exact signed issuer/model/version route and selected config.
    No default credentials, cookies, redirects, environment proxies or retries.
    Idle scope eviction and age are independent of the credential cache.
    """
    def __init__(self, capacity, *, now=monotonic, idle=IDLE_SECONDS, age=MAX_AGE_SECONDS,
                 scopes=MAX_SCOPES, client_factory=None):
        self.capacity = capacity
        self.now, self.idle, self.age, self.scopes = now, idle, age, scopes
        self.factory = client_factory or self._client
        self.entries = OrderedDict()
        self.retiring = set()
        self.pending = set()
        self.closed = False

    def _client(self):
        # Global active requests are already limited by Worker Admission. Each
        # retained scope is capped; at most 8*16 idle sockets per Worker.
        return httpx.AsyncClient(
            limits=httpx.Limits(max_connections=self.capacity,
                                max_keepalive_connections=min(16,self.capacity),
                                keepalive_expiry=self.idle),
            cookies=CookieJar(policy=_RejectCookies()), follow_redirects=False,
            trust_env=False, http2=False)

    def begin(self, route):
        ticket=AuthorityTicket(route_identity(route),digest([route.get("connection_ref")]))
        self.pending.add(ticket)
        return ticket

    def release_ticket(self,ticket):
        if ticket is not None:self.pending.discard(ticket)

    def _detach(self,key,item):
        if self.entries.get(key) is not item:
            return
        self.entries.pop(key)
        item.retired=True
        self.retiring.add(item)

    async def _close_idle(self):
        for entry in tuple(self.retiring):
            if entry in self.retiring and not entry.active:
                self.retiring.discard(entry)
                try:
                    await entry.client.aclose()
                except BaseException:
                    self.retiring.add(entry)
                    raise

    def _expire(self):
        now=self.now()
        for key,item in tuple(self.entries.items()):
            if now-item.created>=self.age or (not item.active and now-item.last>=self.idle):
                self._detach(key,item)

    async def sweep(self):
        self._expire()
        await self._close_idle()

    async def invalidate(self,route):
        # No pending authority result from before this rejection may populate
        # an old socket. Later tasks must perform a new authoritative lookup.
        target=route_identity(route)
        for ticket in self.pending:
            if ticket.route==target:ticket.valid=False
        for key,item in tuple(self.entries.items()):
            if item.route==target:self._detach(key,item)
        await self._close_idle()

    @asynccontextmanager
    async def lease(self,route,config,ticket=None):
        if self.closed or (ticket is not None and not ticket.valid):
            from .api_llm import ApiLLMError
            raise ApiLLMError("Managed API model unavailable or stale")
        target=route_identity(route)
        logical=digest([route.get("connection_ref")])
        key=digest([target.hex(),config.endpoint,config.provider,config.model,config.api_key])
        self._expire()
        # All ownership changes are synchronous on the Worker event loop;
        # neither checkout nor invalidation holds a lock over provider I/O.
        for old,item in tuple(self.entries.items()):
            if item.logical==logical and old!=key:self._detach(old,item)
        for other in self.pending:
            if other.logical==logical and other.route!=target:other.valid=False
        self.release_ticket(ticket)
        entry=self.entries.get(key)
        ephemeral=False
        if entry is None:
            if len(self.entries)>=self.scopes:
                victim=next(((k,v) for k,v in self.entries.items() if not v.active),None)
                if victim:self._detach(*victim)
            # All scopes busy: request-owned fallback, not a cross-tenant queue.
            ephemeral=len(self.entries)>=self.scopes
            now=self.now()
            entry=_Lease(self.factory(),logical,target,now,now)
            if not ephemeral:self.entries[key]=entry
            else:self.retiring.add(entry)
        if not ephemeral:self.entries.move_to_end(key)
        entry.active+=1
        try:
            await self._close_idle()
            if entry.retired or self.closed:
                from .api_llm import ApiLLMError
                raise ApiLLMError("Managed API model unavailable or stale")
            yield entry.client
        finally:
            entry.active-=1
            entry.last=self.now()
            if not entry.active and (ephemeral or entry.retired or self.closed):
                self.retiring.add(entry)
                await self._close_idle()

    async def close(self):
        self.closed=True
        for ticket in self.pending:ticket.valid=False
        self.pending.clear()
        entries=set(self.entries.values()) | self.retiring
        self.entries.clear()
        self.retiring.clear()
        await asyncio.gather(*(e.client.aclose() for e in entries),return_exceptions=True)

    @asynccontextmanager
    async def lifespan(self):
        async def sweep_loop():
            while True:
                await asyncio.sleep(min(self.idle,5))
                await self.sweep()
        task=asyncio.create_task(sweep_loop())
        try:
            yield self
        finally:
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
            await self.close()
