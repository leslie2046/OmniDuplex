"""Per-Realtime-connection MCP lifetime; no process-global credential or result cache."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import logging
from time import monotonic

log = logging.getLogger("uvicorn.error.omniduplex.mcp")
IDLE_SECONDS = 60


@dataclass(eq=False)
class Entry:
    context: object
    rpc: object
    connection: object
    touched: float
    busy: int = 0
    retired: bool = False


class SessionPool:
    """Only the owning Relay holds this pool. Initialization is single-flight per server."""
    def __init__(self, idle=IDLE_SECONDS, maximum=32):
        self.idle = idle
        self.maximum = maximum
        self.entries = {}
        self.locks = {}
        self.retired = set()
        self.closed = False
        self.sweeper = None
        self.closing = set()
        self.allowed = None
        self.scope = None
        self.revoked = set()
        self.pending = 0
        self.generation = 0

    @staticmethod
    def key(route):
        return route.server_id, route.server_version

    def _close_when_idle(self, entry):
        if entry.retired and not entry.busy and entry in self.retired:
            self.retired.discard(entry)
            task = asyncio.create_task(self._close(entry))
            self.closing.add(task)
            task.add_done_callback(self.closing.discard)

    async def _close(self, entry):
        started = monotonic()
        try:
            async with asyncio.timeout(3):
                await entry.context.__aexit__(None, None, None)
        except Exception:
            pass
        finally:
            log.info("mcp_session_close elapsed_ms=%d", round((monotonic()-started)*1000))

    def _retire(self, key, entry):
        if self.entries.get(key) is entry:
            del self.entries[key]
        if not entry.retired:
            entry.retired = True
            self.retired.add(entry)
            self._close_when_idle(entry)

    def restrict(self, routes):
        self.scope = {self.key(route) for route in routes.values()}
        self.prune(routes)

    def invalidate_all(self):
        self.generation += 1
        for key, entry in list(self.entries.items()):
            self._retire(key, entry)

    def prune(self, routes):
        allowed = {self.key(route) for route in routes.values()}
        if self.scope is not None:
            allowed &= self.scope
        if self.allowed is not None:
            self.revoked.update(self.allowed - allowed)
        self.allowed = allowed - self.revoked
        for key, entry in list(self.entries.items()):
            if key not in self.allowed:
                self._retire(key, entry)

    async def _sweep(self):
        while True:
            await asyncio.sleep(max(.01, min(self.idle / 2, 5)))
            for key, entry in list(self.entries.items()):
                if not entry.busy and monotonic() - entry.touched >= self.idle:
                    self._retire(key, entry)

    @asynccontextmanager
    async def session(self, route, connection, factory):
        key = self.key(route)
        if self.closed or (self.allowed is not None and key not in self.allowed):
            raise ValueError("MCP route unavailable")
        if key not in self.locks:
            # Server versions in an authenticated Relay are bounded. Do not
            # create an unbounded collection during repeated catalog changes.
            if len(self.locks) >= self.maximum:
                raise ValueError("MCP session limit")
            self.locks[key] = asyncio.Lock()
        if self.sweeper is None:
            self.sweeper = asyncio.create_task(self._sweep())
        async with self.locks[key]:
            if self.closed or (self.allowed is not None and key not in self.allowed):
                raise ValueError("MCP route unavailable")
            entry = self.entries.get(key)
            if entry is not None and (entry.connection != connection or getattr(entry.rpc, "expired", False)
                    or (not entry.busy and monotonic() - entry.touched >= self.idle)):
                self._retire(key, entry)
                entry = None
            warm = entry is not None
            if not warm:
                # Closing/retired entries still consume the same resource budget.
                if len(self.entries) + len(self.retired) + len(self.closing) + self.pending >= self.maximum:
                    raise ValueError("MCP session limit")
                context = factory(connection, persistent=True)
                started = monotonic()
                generation = self.generation
                self.pending += 1
                try:
                    rpc = await context.__aenter__()
                finally:
                    self.pending -= 1
                entry = Entry(context, rpc, connection, monotonic())
                self.entries[key] = entry
                log.info("mcp_session_initialize elapsed_ms=%d", round((monotonic()-started)*1000))
                if self.closed or generation != self.generation or (self.allowed is not None and key not in self.allowed):
                    self._retire(key, entry)
                    raise ValueError("MCP route unavailable")
            entry.busy += 1
        try:
            yield entry.rpc, warm
        except BaseException:
            # Never retry a possibly dispatched call. Any failure retires the
            # logical session; unrelated already-running calls may drain.
            self._retire(key, entry)
            raise
        finally:
            entry.busy -= 1
            entry.touched = monotonic()
            self._close_when_idle(entry)

    async def close(self):
        self.closed = True
        if self.sweeper is not None:
            self.sweeper.cancel()
            await asyncio.gather(self.sweeper, return_exceptions=True)
        for key, entry in list(self.entries.items()):
            self._retire(key, entry)
        # Relay first cancels and joins owned operations.
        if self.closing:
            await asyncio.gather(*list(self.closing), return_exceptions=True)
