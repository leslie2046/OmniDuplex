"""Bounded, session-owned, idle-only provider connections.

The worker event loop owns this manager. An active synthesis owns its socket
exclusively; newer overlapping requests fence older leases from returning it.
"""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import json
import logging
import time

from websockets.protocol import State

logger = logging.getLogger("uvicorn.error")
IDLE_S = {"qwen_audio": 50, "cosyvoice": 50, "volcengine": 30,
          "volcengine_seed3": 30, "vllm": 25}
MAX_AGE_S = 300
MAX_IDLE = 64
PRECONNECTED_IDLE_S = 10
PRECONNECTED_TRANSPORT_S = 5
MAX_PRECONNECT = 6
MAX_RETIRING = 16
RETIRE_TIMEOUT = 1.25
CLOSED_TTL_S = 120
MAX_CLOSED = 256


def connection_scope(route, profile, voice, language, instruct, env, *, speculative=False):
    # Hash only in memory. Never emit the digest or credential values to logs.
    # These providers establish task parameters anew on each reply.
    sticky = ([voice, language, instruct, profile.parameters]
              if speculative or profile.name in {"volcengine_seed3", "vllm"} else None)
    authorization = [env.get("OMNI_TTS_API_" + key, "")
                     for key in ("KEY", "APP_ID", "SECRET")]
    identity = [route, profile.name, profile.endpoint, profile.model, authorization, sticky]
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).digest()


@dataclass(eq=False)
class Lease:
    session: str
    valid: bool = True
    session_closed: bool = False
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    closing: asyncio.Event = field(default_factory=asyncio.Event)
    pool: dict = field(default_factory=dict)
    meta: dict = field(default_factory=dict)
    born: float = 0
    provider: str | None = None
    scope: bytes | None = None


@dataclass
class Idle:
    pool: dict
    meta: dict
    born: float
    stored: float
    provider: str
    scope: bytes


class SessionConnections:
    def __init__(self, *, now=time.monotonic, max_idle=MAX_IDLE):
        self.now = now
        self.max_idle = max_idle
        self.idle = OrderedDict()
        self.active = {}
        self.preparing = {}
        self.invalid_preparing = set()
        self.retiring = {}
        self.closed = OrderedDict()
        self.stopping = False

    async def _close(self, pool, provider, reason, meta=None):
        if pool:
            logger.info("API TTS pool provider=%s action=close reason=%s", provider, reason)
        closer = (meta or {}).get("close")
        results = await asyncio.gather(*(closer(ws) if closer else ws.close() for ws in pool.values()), return_exceptions=True)
        observation = (meta or {}).get("observation")
        if observation is not None:
            for result in results:
                if isinstance(result, BaseException):
                    observation.error(phase="close", code=type(result).__name__, message="socket_close_failed")
                else:
                    observation.emit("provider.connection.closed", phase=reason)
        pool.clear()

    @staticmethod
    def _abort(ws):
        # All provider pool entries are websockets asyncio client connections.
        # Local transport abort is the last resort for an already detached
        # idle/never-used socket, never a live synthesis.
        if ws.state is not State.CLOSED:
            ws.transport.abort()

    def retire(self, session, pool, provider, reason, meta=None):
        """Own a detached pool exclusively until a bounded graceful close.

        No waiter on the synthesis path. On saturation force-close the
        discarded transport locally instead of growing tasks or waiting.
        """
        if not pool:
            return
        sockets = tuple(pool.values())
        if len(self.retiring) >= MAX_RETIRING or self.stopping:
            for ws in sockets:
                self._abort(ws)
            pool.clear()
            logger.info("API TTS pool provider=%s action=close reason=%s", provider, reason)
            return

        async def cleanup():
            try:
                async with asyncio.timeout(RETIRE_TIMEOUT):
                    await self._close(pool, provider, reason, meta)
            except TimeoutError:
                logger.warning("API TTS pool provider=%s action=close reason=retire_timeout", provider)
            finally:
                for ws in sockets:
                    self._abort(ws)
                pool.clear()
                self.retiring.pop(asyncio.current_task(), None)

        task = asyncio.create_task(cleanup())
        self.retiring[task] = (session, sockets, pool)
        def done(task):
            # If cancelled before the coroutine starts, its finally never
            # ran. Ensure detached transports are still released.
            entry = self.retiring.pop(task, None)
            if entry is not None:
                _, _, pool = entry
                for ws in tuple(pool.values()):
                    self._abort(ws)
                pool.clear()
            if not task.cancelled():
                task.exception()
        task.add_done_callback(done)

    def retire_socket(self, session, provider, ws, reason, meta):
        self.retire(session, {provider: ws}, provider, reason, dict(meta))

    def _cancel_preparing(self, session):
        pending = self.preparing.get(session)
        if pending is not None:
            self.invalid_preparing.add(pending)
            if not pending.cancelling():
                pending.cancel()
        return pending

    def _forget_closed(self):
        now = self.now()
        for session, deadline in list(self.closed.items()):
            if deadline <= now:
                self.closed.pop(session, None)

    def begin(self, session):
        self._forget_closed()
        if self.stopping or session in self.closed:
            raise ValueError("API TTS session has closed")
        # A newer request can overlap a prior one, but never share its socket
        # or accept a subsequent return of the older socket.
        active = self.active.setdefault(session, set())
        for previous in active:
            previous.valid = False
        lease = Lease(session, born=self.now())
        active.add(lease)
        # Foreground performs its own authoritative check. Irrevocably fence
        # the speculative task before cancellation; it cannot publish even
        # if cancellation is suppressed or the foreground finishes quickly.
        # Keep the task counted in preparing until cleanup completes.
        self._cancel_preparing(session)
        return lease

    def _expired(self, entry):
        now = self.now()
        if now - entry.born >= MAX_AGE_S:
            return "age"
        if entry.meta.get("preconnected") is True:
            transport_only = entry.meta.get("preconnected_mode") == "transport"
            ttl = PRECONNECTED_TRANSPORT_S if transport_only else PRECONNECTED_IDLE_S
            since = entry.born if transport_only else entry.meta.get("preconnected_at", entry.stored)
        else:
            ttl, since = IDLE_S.get(entry.provider, 0), entry.stored
        if now - since >= ttl:
            return "idle"
        if not all(ws.state is State.OPEN for ws in entry.pool.values()):
            return "remote_closed"
        return None

    async def take(self, lease, provider, scope, *, speculative_scope=None):
        lease.provider, lease.scope = provider, scope
        # Pop synchronously before any await to avoid lending the same socket.
        entry = self.idle.pop(lease.session, None) if lease.valid else None
        if entry:
            expected = speculative_scope if entry.meta.get("preconnected_mode") == "transport" else scope
            reason = self._expired(entry) or ("scope_changed" if entry.scope != expected else None)
            if reason:
                self.retire(lease.session, entry.pool, entry.provider, reason, entry.meta)
            else:
                lease.pool, lease.meta, lease.born = entry.pool, entry.meta, entry.born
                logger.info("API TTS pool provider=%s action=%s", provider,
                            "preconnected" if entry.meta.get("preconnected") is True else "reuse")
        if not lease.pool:
            lease.born = self.now()
            if provider in IDLE_S:
                logger.info("API TTS pool provider=%s action=miss", provider)

    async def finish(self, lease, success):
        try:
            await self._finish(lease, success)
        finally:
            lease.finished.set()

    async def _finish(self, lease, success):
        active = self.active.get(lease.session)
        if active is not None:
            active.discard(lease)
            if not active:
                self.active.pop(lease.session, None)
        if (not self.stopping and lease.valid and success and lease.provider in IDLE_S
                and lease.pool and lease.scope is not None
                and lease.session not in self.closed and lease.session not in self.idle):
            entry = Idle(lease.pool, lease.meta, lease.born, self.now(), lease.provider, lease.scope)
            if not self._expired(entry):
                self.idle[lease.session] = entry
                lease.pool = {}
                while len(self.idle) > self.max_idle:
                    _, oldest = self.idle.popitem(last=False)
                    await self._close(oldest.pool, oldest.provider, "capacity", oldest.meta)
                return
        await self._close(lease.pool, lease.provider, "failed_or_retired", lease.meta)
        # If authorization failed before checkout, don't retain a previous
        # route on this session. Older concurrent requests cannot evict newer.
        if lease.valid and not success and lease.session in self.idle:
            entry = self.idle.pop(lease.session)
            await self._close(entry.pool, entry.provider, "request_failed", entry.meta)

    async def preconnect(self, session, prepare, *, limit=MAX_PRECONNECT):
        """Reserve only spare speculative slots; never evict a real connection."""
        self._forget_closed()
        count = len(self.preparing) + sum(e.meta.get("preconnected") is True for e in self.idle.values())
        if (self.stopping or session in self.closed or session in self.active
                or session in self.idle or session in self.preparing
                or count >= MAX_PRECONNECT or count + sum(map(len,self.active.values())) >= limit
                or len(self.idle) >= self.max_idle):
            return "skipped"
        task = asyncio.current_task()
        self.preparing[session] = task
        entry = None
        try:
            entry = await prepare()
            if entry is None:
                return "unsupported"
            if (self.stopping or task in self.invalid_preparing or session in self.closed or session in self.active
                    or session in self.idle or len(self.idle) >= self.max_idle or self._expired(entry)):
                return "stale"
            self.idle[session] = entry
            entry = None
            return "ready"
        finally:
            try:
                if entry is not None:
                    await self._close(entry.pool, entry.provider, "preconnect_stale", entry.meta)
            finally:
                self.invalid_preparing.discard(task)
                if self.preparing.get(session) is task:
                    self.preparing.pop(session, None)

    async def cancel_preconnect(self, session):
        pending = self._cancel_preparing(session)
        if pending is not None:
            await asyncio.gather(pending, return_exceptions=True)
        entry = self.idle.get(session)
        if entry is not None and entry.meta.get("preconnected") is True:
            self.idle.pop(session)
            await self._close(entry.pool, entry.provider, "preconnect_cancelled", entry.meta)

    async def sweep(self):
        self._forget_closed()
        expired = []
        for session, entry in list(self.idle.items()):
            if reason := self._expired(entry):
                del self.idle[session]
                expired.append((entry, reason))
        await asyncio.gather(*(self._close(e.pool, e.provider, reason, e.meta)
                               for e, reason in expired))

    async def close_session(self, session):
        self._forget_closed()
        self.closed[session] = self.now() + CLOSED_TTL_S
        self.closed.move_to_end(session)
        while len(self.closed) > MAX_CLOSED:
            self.closed.popitem(last=False)
        await self.cancel_preconnect(session)
        entry = self.idle.pop(session, None)
        waiters = []
        for lease in list(self.active.get(session, ())):
            lease.valid = False
            lease.session_closed = True
            lease.closing.set()
            waiters.append(lease.finished.wait())
        if entry:
            await self._close(entry.pool, entry.provider, "session_closed", entry.meta)
        # Wait for worker-owned resource cleanup, not the outer ASGI task.
        if waiters:
            try:
                async with asyncio.timeout(1.5):
                    await asyncio.gather(*waiters)
            except TimeoutError:
                logger.warning("API TTS pool action=close reason=cleanup_timeout")
        # Session shutdown may wait for detached close, foreground checkout
        # must not. Retired tasks are bounded and abort in their finally.
        retired = [task for task, (owner, _, _) in self.retiring.items() if owner == session]
        if retired:
            await asyncio.gather(*retired, return_exceptions=True)

    async def shutdown(self):
        self.stopping = True
        for session in list(set(self.active) | set(self.idle) | set(self.preparing)):
            await self.close_session(session)
        retired = list(self.retiring)
        if retired:
            await asyncio.gather(*retired, return_exceptions=True)
