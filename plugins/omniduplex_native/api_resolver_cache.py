"""Process-local, version-checked private resolver cache. Never a permission cache."""
import asyncio
from collections import OrderedDict
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import logging
import re
from time import monotonic

from omniduplex_native.api_resolver_cache_policy import cache_ttl_from_env, authority_ttl

CACHE_HEADER = "X-OD-Resolver-Cache"
PROOF_HEADER = "X-OD-Resolver-Proof"
VALIDATED_HEADER = "X-OD-Resolver-Validated"
MAX_ENTRIES = 256
_PROOF = re.compile(r"[A-Za-z0-9_-]{1,2048}\.[0-9a-f]{64}")
logger = logging.getLogger("uvicorn.error")
PREWARM_LOOKUP = ContextVar("resolver_prewarm_lookup", default=False)


@dataclass(frozen=True, repr=False)
class _Entry:
    body: bytes
    proof: str
    digest: bytes
    expires: float


@dataclass(repr=False)
class _Slot:
    route: str
    created: float
    entry: _Entry | None = None
    filling: asyncio.Event | None = None
    legacy: bool = False
    warm_marker: object | None = None


@dataclass(repr=False)
class Ticket:
    cache: object
    key: tuple
    slot: _Slot
    entry: _Entry | None
    started: float
    leader: bool = False

    def release(self):
        if self.leader and self.slot.filling is not None:
            event, self.slot.filling = self.slot.filling, None
            event.set()

    def headers(self):
        headers = {CACHE_HEADER: "1"}
        if self.entry is not None:
            headers[PROOF_HEADER] = self.entry.proof
        return headers

    def check_current(self):
        if self.cache.slots.get(self.key) is not self.slot:
            raise ValueError("Resolver validation superseded")

    def invalidate(self):
        # A late failure from an already invalidated generation must not
        # destroy fresh entries admitted since that generation retired.
        if self.cache.slots.get(self.key) is self.slot:
            self.cache.invalidate_route(self.slot.route)

    def hit(self, response, body):
        self.check_current()
        if (self.entry is None or self.entry.expires <= self.cache.now() or body
                or response.headers.get_list(VALIDATED_HEADER) != ["1"]
                or self.slot.entry is not self.entry):
            raise ValueError("Resolver validation unavailable")
        return self.entry.body

    def commit(self, body, config, proof, ttl_headers=()):
        self.check_current()
        # A legacy Console returned a full result without supporting caching.
        # Do not use or store the previous proof in that case.
        ttl = min(self.cache.ttl, authority_ttl(ttl_headers))
        expires = self.started + ttl
        if not isinstance(proof, str) or not _PROOF.fullmatch(proof) or not ttl or expires <= self.cache.now():
            if self.entry is not None:
                self.cache.invalidate_route(self.slot.route)
            else:
                self.slot.legacy = True
            return
        digest = hashlib.sha256(json.dumps(config, ensure_ascii=True, sort_keys=True,
                                           separators=(",", ":"), allow_nan=False).encode()).digest()
        current = self.slot.entry
        if current is not None and current.digest != digest:
            # Concurrent full replies that disagree for the same signed route
            # cannot safely refill an old slot. Fail closed; next request full.
            self.cache.invalidate_route(self.slot.route)
            raise ValueError("Resolver configuration changed")
        if current is None or (self.entry is current and current.proof != proof):
            self.slot.entry = _Entry(bytes(body), proof, digest, expires)
        # A full re-resolution can renew expiry/proof (e.g. issuer PEM file
        # changed but decrypted config is identical). A late concurrent miss
        # cannot replace another task's proof. A 204 never extends TTL.


class ResolverCache:
    def __init__(self, *, ttl=None, limit=MAX_ENTRIES, now=monotonic):
        self.ttl, self.limit, self.now = cache_ttl_from_env() if ttl is None else ttl, limit, now
        self.slots = OrderedDict()

    def sweep(self):
        now = self.now()
        for key, slot in list(self.slots.items()):
            # A cold fill has no stored secret yet. A short configured TTL
            # must not prematurely abort its otherwise bounded full request.
            if slot.entry is None and slot.filling is not None:
                continue
            if (slot.entry.expires if slot.entry is not None else slot.created + self.ttl) <= now:
                self._remove(key)

    def _remove(self, key):
        slot = self.slots.pop(key, None)
        if slot is not None and slot.filling is not None:
            slot.filling.set()

    def _key(self, route, variant):
        # Signed route embeds the issuer/provider/model versions; include all
        # authorized params and actual voice. Never use a caller-supplied alias
        # alone, and never cache the Gateway's app/session authorization.
        return (route["route"], json.dumps(route, sort_keys=True, ensure_ascii=True,
                                       separators=(",", ":")), variant)

    def needs_warmup(self, route, variant=None):
        self.sweep()
        slot = self.slots.get(self._key(route, variant))
        return bool(self.ttl and (slot is None or (slot.entry is None and not slot.legacy
                                                and slot.filling is None and slot.warm_marker is None)))

    def reserve_warmup(self, route, variant=None):
        # A speculative fill never becomes the foreground singleflight leader.
        # Foreground begins invalidate this marker (and never wait on it).
        if not self.needs_warmup(route, variant):
            return None
        key = self._key(route, variant)
        slot = self.slots.get(key)
        if slot is None:
            # Background work must not evict a real task or warm credential.
            if len(self.slots) >= self.limit:
                return None
            slot = _Slot(route["route"], self.now())
            self.slots[key] = slot
        marker = object()
        slot.warm_marker = marker
        return key, slot, marker

    def finish_warmup(self, reservation, entry):
        key, slot, marker = reservation
        if self.slots.get(key) is not slot or slot.warm_marker is not marker:
            return
        slot.warm_marker = None
        if entry is not None and entry.expires > self.now():
            slot.entry = entry
        elif slot.entry is None:
            self._remove(key)

    def peek_warmed(self, route, variant=None):
        self.sweep()
        slot = self.slots.get(self._key(route, variant))
        return slot.entry if slot is not None else None

    def begin(self, route, variant=None):
        self.sweep()
        key = self._key(route, variant)
        slot = self.slots.get(key)
        if slot is None:
            slot = _Slot(route["route"], self.now())
            self.slots[key] = slot
            while len(self.slots) > self.limit:
                self._remove(next(iter(self.slots)))
        slot.warm_marker = None
        self.slots.move_to_end(key)
        return Ticket(self, key, slot, slot.entry, self.now())

    async def acquire(self, route, variant=None):
        # Single-flight the initial *configuration fill*, not authorization.
        # Every waiter still sends its own authority POST after the fill
        # (or gets a fresh full response if the old server lacks proofs).
        ticket = self.begin(route, variant)
        while ticket.entry is None and not ticket.slot.legacy:
            if ticket.slot.filling is None:
                ticket.slot.filling = asyncio.Event()
                ticket.leader = True
                return ticket
            await ticket.slot.filling.wait()
            ticket.check_current()
            ticket.entry = ticket.slot.entry
        return ticket

    def invalidate_route(self, route):
        for key in list(self.slots):
            if key[0] == route:
                self._remove(key)

    def clear(self):
        for key in list(self.slots):
            self._remove(key)


@asynccontextmanager
async def cache_lifespan():
    cache = ResolverCache()
    if not cache.ttl:
        yield None
        return
    async def sweep():
        while True:
            await asyncio.sleep(2)
            cache.sweep()
    task = asyncio.create_task(sweep())
    try:
        yield cache
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        cache.clear()


def cache_event(kind, status):
    # Fixed fields only, never route IDs, proof, voice, credentials or body.
    prefix = "API resolver prewarm lookup" if PREWARM_LOOKUP.get() else "API resolver cache"
    logger.info("%s kind=%s action=%s", prefix, kind, status)
