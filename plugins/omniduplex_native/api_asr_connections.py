"""Bounded provider sockets, owned by one private Realtime ASR scope.

The Head generates a fresh scope on invalidation; a tombstone never affects a
different scope. Idle sockets have an exclusive receiver. Checkout cancels and
joins it before making the socket available again (WebSocket recv is cancel-safe).
"""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass, field
import hashlib
import json
import logging
from time import monotonic

from websockets.protocol import State

LOGGER = logging.getLogger("uvicorn.error")
IDLE_SECONDS = 30
MAX_AGE_SECONDS = 300
CLOSED_SECONDS = 120
MAX_CLOSED = 512
MAX_RETIRED_ITEMS = 128
MAX_PRECONNECT = 16
PRECONNECT_IDLE_SECONDS = 5


def session_scope(route, config):
    # Only in memory; never emit the digest, key, or user/session identifiers.
    from .api_asr_protocol import validate_parameters
    fields = [route, config.provider, config.base_url, config.model, config.api_key,
              validate_parameters(config.parameters, config.model)]
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(",", ":")).encode()).digest()


def valid_session(value):
    return isinstance(value, str) and 1 <= len(value) <= 256


@dataclass(eq=False)
class ProviderSocket:
    context: object
    ws: object
    born: float = field(default_factory=monotonic)
    last_item: str | None = None
    close_session: bool = True
    preconnected: bool = False
    retired: set = field(default_factory=set)
    doomed: bool = False
    close_task: asyncio.Task | None = None
    observation: object | None = field(default=None, repr=False)

    @property
    def usable(self):
        return (not self.doomed and self.close_task is None and self.ws.state is State.OPEN
                and len(self.retired) < MAX_RETIRED_ITEMS)

    async def close(self, *, graceful=False):
        self.doomed = True
        if self.close_task is None:
            async def dispose():
                try:
                    if graceful and self.close_session and self.ws.state is State.OPEN:
                        from omniduplex_native.volcengine_asr import send, CLOSE, read_event
                        try:
                            async with asyncio.timeout(.5):
                                await send(self.ws, CLOSE)
                                while read_event(await self.ws.recv())["type"] not in ("session.closed", "session.failed"):
                                    pass
                        except Exception:
                            pass
                finally:
                    try:
                        await self.context.__aexit__(None, None, None)
                        if self.observation is not None:
                            self.observation.emit("provider.connection.closed", phase="disconnect")
                    except Exception as exc:
                        if self.observation is not None:
                            self.observation.error(phase="close", code=type(exc).__name__, message="socket_close_failed")
            self.close_task = asyncio.create_task(dispose())
        await asyncio.shield(self.close_task)


@dataclass(eq=False)
class Lease:
    session: str
    scope: bytes
    valid: bool = True
    reusable: bool = False
    connection: ProviderSocket | None = None
    closing: asyncio.Event = field(default_factory=asyncio.Event)
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    pending_preconnect: asyncio.Task | None = None


@dataclass(eq=False)
class Idle:
    connection: ProviderSocket
    scope: bytes
    stored: float
    watcher: asyncio.Task | None = None


class ASRSessionConnections:
    def __init__(self, *, max_idle, idle_seconds=IDLE_SECONDS, now=monotonic):
        self.max_idle = max_idle
        self.idle_seconds = idle_seconds
        self.now = now
        self.idle = OrderedDict()
        self.active = {}
        self.preparing = {}
        self.closed = OrderedDict()
        self.stopping = False

    def _forget_closed(self):
        now = self.now()
        for session, deadline in list(self.closed.items()):
            if deadline <= now:
                del self.closed[session]

    def begin(self, session, scope):
        self._forget_closed()
        if self.stopping or session in self.closed:
            raise ValueError("ASR session closed")
        active = self.active.setdefault(session, set())
        # Overlap never shares a socket. Older work cannot repark after newer admission.
        for old in active:
            old.valid = False
        lease = Lease(session, scope)
        active.add(lease)
        pending = self.preparing.get(session)
        if pending is not None:
            if not pending.done() and not pending.cancelling():
                pending.cancel()
            lease.pending_preconnect = pending
        return lease

    def _usable(self, entry):
        now = self.now()
        idle_limit = min(self.idle_seconds, PRECONNECT_IDLE_SECONDS) if entry.connection.preconnected else self.idle_seconds
        return (entry.connection.usable and now - entry.stored < idle_limit
                and now - entry.connection.born < MAX_AGE_SECONDS)

    async def _stop_watch(self, entry):
        task = entry.watcher
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _idle_watch(self, session, entry):
        try:
            try:
                idle_limit = min(self.idle_seconds, PRECONNECT_IDLE_SECONDS) if entry.connection.preconnected else self.idle_seconds
                async with asyncio.timeout(idle_limit):
                    await entry.connection.ws.recv()
            except TimeoutError:
                reason = "idle"
            except asyncio.CancelledError:
                raise
            except Exception:
                reason = "remote_closed"
            else:
                # No provider events are expected after a confirmed final.
                # A late frame (even an old item) makes this idle socket unsafe.
                reason = "idle_event"
            entry.connection.doomed = True
            if self.idle.get(session) is entry:
                del self.idle[session]
            LOGGER.info("stream_asr_pool action=close reason=%s", reason)
            await entry.connection.close(graceful=reason == "idle" and not entry.connection.preconnected)
        except asyncio.CancelledError:
            # Checkout exclusively owns a watcher cancelled before it saw any frame.
            raise

    async def take(self, lease):
        if lease.pending_preconnect is not None:
            # Cancel speculation, never wait for its successful handshake.
            await asyncio.gather(lease.pending_preconnect, return_exceptions=True)
            lease.pending_preconnect = None
        entry = self.idle.pop(lease.session, None) if lease.valid else None
        if entry is not None:
            try:
                await self._stop_watch(entry)
                if (lease.valid and not lease.closing.is_set() and self._usable(entry)
                        and entry.scope == lease.scope):
                    if entry.connection.preconnected:
                        # Check a frame racing cancellation of the idle watch.
                        # No audio has been sent; discard on any unsolicited
                        # provider event or close, then connect on demand.
                        try:
                            await asyncio.wait_for(entry.connection.ws.recv(),.001)
                        except TimeoutError:
                            pass
                        except Exception:
                            entry.connection.doomed = True
                        else:
                            entry.connection.doomed = True
                    if entry.connection.usable:
                        lease.connection = entry.connection
                        LOGGER.info("stream_asr_pool action=%s", "preconnected" if entry.connection.preconnected else "reuse")
                        return
                LOGGER.info("stream_asr_pool action=close reason=expired_or_scope_changed")
            finally:
                if lease.connection is not entry.connection:
                    await entry.connection.close(graceful=entry.connection.usable and not entry.connection.preconnected)
        LOGGER.info("stream_asr_pool action=miss")

    async def finish(self, lease, success):
        try:
            active = self.active.get(lease.session)
            if active is not None:
                active.discard(lease)
                if not active:
                    self.active.pop(lease.session, None)
            connection, lease.connection = lease.connection, None
            if connection is None:
                return
            if (success and lease.reusable and lease.valid and not self.stopping
                    and not lease.closing.is_set() and lease.session not in self.closed
                    and lease.session not in self.idle and connection.usable
                    and self.now() - connection.born < MAX_AGE_SECONDS):
                entry = Idle(connection, lease.scope, self.now())
                self.idle[lease.session] = entry
                entry.watcher = asyncio.create_task(self._idle_watch(lease.session, entry))
                while len(self.idle) > self.max_idle:
                    _, oldest = self.idle.popitem(last=False)
                    await self._stop_watch(oldest)
                    await oldest.connection.close(graceful=oldest.connection.usable and not oldest.connection.preconnected)
                    LOGGER.info("stream_asr_pool action=close reason=capacity")
            else:
                await connection.close(graceful=success and lease.reusable and connection.usable)
        finally:
            lease.finished.set()

    async def preconnect(self, session, prepare, *, limit, active_count):
        self._forget_closed()
        count = len(self.preparing) + sum(e.connection.preconnected for e in self.idle.values())
        if (self.stopping or session in self.closed or session in self.active or session in self.idle
                or session in self.preparing or count >= MAX_PRECONNECT
                or count + active_count() >= limit or len(self.idle) >= self.max_idle):
            return "skipped"
        task = asyncio.current_task()
        self.preparing[session] = task
        connection = None
        try:
            prepared = await prepare()
            if prepared is None:
                return "unsupported"
            connection, scope = prepared
            if (self.stopping or session in self.closed or session in self.active
                    or session in self.idle or len(self.idle) >= self.max_idle or not connection.usable):
                return "stale"
            entry = Idle(connection, scope, self.now())
            self.idle[session] = entry
            entry.watcher = asyncio.create_task(self._idle_watch(session, entry))
            connection = None
            return "ready"
        finally:
            try:
                if connection is not None:
                    await connection.close()
            finally:
                if self.preparing.get(session) is task:
                    self.preparing.pop(session,None)

    async def _cancel_preconnect(self, session):
        task = self.preparing.get(session)
        if task is not None:
            if not task.done() and not task.cancelling():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def retire_session(self, session):
        await self._cancel_preconnect(session)
        # Authorization failed before checkout. Do not park any older active
        # lease, and retire its idle socket without tombstoning the entire
        # Realtime session after a transient resolver failure.
        for lease in list(self.active.get(session, ())):
            lease.valid = False
        entry = self.idle.pop(session, None)
        if entry is not None:
            await self._stop_watch(entry)
            await entry.connection.close(graceful=entry.connection.usable and not entry.connection.preconnected)
            LOGGER.info("stream_asr_pool action=close reason=authorization_failed")

    async def close_session(self, session):
        self._forget_closed()
        self.closed[session] = self.now() + CLOSED_SECONDS
        self.closed.move_to_end(session)
        await self._cancel_preconnect(session)
        while len(self.closed) > MAX_CLOSED:
            self.closed.popitem(last=False)
        entry = self.idle.pop(session, None)
        active = list(self.active.get(session, ()))
        for lease in active:
            lease.valid = False
            lease.closing.set()
        if entry:
            await self._stop_watch(entry)
            await entry.connection.close(graceful=entry.connection.usable and not entry.connection.preconnected)
            LOGGER.info("stream_asr_pool action=close reason=session_end")
        if active:
            try:
                async with asyncio.timeout(1.5):
                    await asyncio.gather(*(lease.finished.wait() for lease in active))
            except TimeoutError:
                LOGGER.warning("stream_asr_pool action=close reason=cleanup_timeout")

    async def shutdown(self):
        self.stopping = True
        await asyncio.gather(*(self.close_session(s) for s in set(self.idle) | set(self.active) | set(self.preparing)))
