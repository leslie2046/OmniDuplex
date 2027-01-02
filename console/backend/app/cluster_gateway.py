"""Private native cluster admission. No outbound network I/O under lock_access."""
import asyncio
from dataclasses import dataclass, field
import json
import re
import secrets
import ssl
from time import monotonic
from urllib.parse import urlsplit, urlunsplit

import httpx
from anyio import CancelScope
from sqlalchemy import func, select

from .api_binding import is_local
from .models import RealtimeSession
from .protocol import NATIVE_MODEL, NATIVE_TTS_MODEL, E2E_MODEL
from omniduplex_native import cluster_routes as routes
from omniduplex_native.cluster_routes import Rejected

PROBE_HEADER = "X-OmniDuplex-Probe"
TICKET_HEADER = "X-OmniDuplex-Admission"


class OfferRequired(Exception):
    """Roll back the authentication transaction before sampling the Head."""
    def __init__(self, pipeline):
        super().__init__(pipeline)
        self.pipeline = pipeline


def key(cfg, pipeline):
    secret = getattr(cfg, "cluster_e2e_key" if pipeline == E2E_MODEL else "cluster_cascade_key", None)
    return secret.get_secret_value() if secret else ""


def path(grant):
    if grant.model == E2E_MODEL:
        return routes.path(grant.model)
    api = []
    if grant.binding and not is_local(grant.binding):
        api.append("llm")
    if grant.asr_binding:
        api.append("asr")
    if grant.tts_binding:
        api.append("tts")
    # A negotiated voice session can change output modes between turns.
    # Omit speech only for a server-locked text-only output policy.
    speech = not (grant.defaults.get("allow_override") is False and grant.defaults.get("output_audio") is False)
    return routes.path(grant.model, api, speech=speech)


@dataclass
class Channel:
    pipeline: str
    endpoint: str = field(repr=False)
    key: str = field(repr=False)
    probe: str | None = field(default=None, repr=False)
    token: str | None = field(default=None, repr=False)
    offer: dict | None = field(default=None, repr=False)
    sampled: float = 0
    ref: str | None = None
    expected: dict = field(default_factory=dict)
    receipt: dict = field(default_factory=dict)
    _tls: ssl.SSLContext | None = field(default=None, init=False, repr=False)

    async def _tls_context(self):
        # HTTPS admission and WSS must trust the same Head, including a
        # private CA installed on the Gateway. Keep ambient proxies disabled.
        if self._tls is None:
            self._tls = await asyncio.to_thread(ssl.create_default_context)
        return self._tls

    async def command(self, op, **data):
        target = urlsplit(self.endpoint)
        url = urlunsplit(("https" if target.scheme == "wss" else "http", target.netloc,
                          "/internal/omniduplex/cluster/" + op, "", ""))
        try:
            async with asyncio.timeout(3), httpx.AsyncClient(
                trust_env=False, timeout=2.5, verify=await self._tls_context() if target.scheme == "wss" else True
            ) as client:
                async with client.stream("POST", url, headers={"Authorization": "Bearer " + self.key},
                                         json={"pipeline": self.pipeline, **data}) as response:
                    buf = bytearray()
                    async for part in response.aiter_bytes():
                        buf.extend(part)
                        if len(buf) > 512 * 1024:
                            raise Rejected()
                    payload = json.loads(buf)
                    if not isinstance(payload, dict):
                        raise Rejected()
                    if response.status_code == 409 and payload.get("error") in (
                            "capacity_exhausted", "service_maintenance"):
                        raise Rejected(payload["error"])
                    if response.status_code != 200:
                        raise Rejected()
                    return payload
        except (ValueError, httpx.HTTPError, TimeoutError, OSError, RecursionError):
            raise Rejected() from None

    async def sample(self):
        self.sampled = monotonic()
        self.offer = await self.command("offer", probe=self.probe)

    def allocate(self, db, cfg, grant):
        """Called inside the ticket/key, app-version and global admission transaction."""
        offer = self.offer
        try:
            if (monotonic() - self.sampled > 5 or self.endpoint != grant.upstream or self.pipeline != grant.model
                    or offer["version"] != 1 or offer["pipeline"] != grant.model):
                raise Rejected()
            requested = path(grant)
            if grant.model == "cascade":
                if bool(offer["api"]) != cfg.shared_cascade:
                    raise Rejected()
                models = offer["models"]
                if (("asr" in requested["units"] and models["asr"] != NATIVE_MODEL)
                        or ("speech" in requested["units"] and models["tts"] != NATIVE_TTS_MODEL)):
                    raise Rejected()
            if (self.probe is not None and
                    ("probe_pin" not in offer or requested != routes.path(grant.model))):
                raise Rejected()
            # Physical capacity is shared even when apps use different keys,
            # endpoint aliases or issuers backed by the same database.
            stamp = db.scalar(select(func.clock_timestamp()))
            active = db.scalars(select(RealtimeSession.native_allocation).where(
                RealtimeSession.native_allocation.is_not(None), RealtimeSession.ended_at.is_(None),
                RealtimeSession.lease_until > stamp))
            return routes.select(offer, requested, active, pin=offer.get("probe_pin"), probe=self.probe is not None)
        except (TypeError, AttributeError, ValueError, KeyError, IndexError, ZeroDivisionError):
            raise Rejected() from None

    async def prepare(self, grant):
        # Generate before contacting Native so a lost prepare reply still
        # permits exact cancellation. Never persist or expose this token.
        self.ref = routes.reference(grant.id)
        self.expected = {str(k): v for k, v in routes.replicas(grant.native_allocation).items()}
        self.token = secrets.token_hex(32)
        reply = await self.command("prepare", ref=self.ref, allocation=grant.native_allocation, probe=self.probe,
                                   token=self.token, sampled=self.offer.get("sampled"))
        if reply.get("prepared") is not True:
            raise Rejected()
        options = {"additional_headers": {TICKET_HEADER: self.token}}
        if self._tls is not None:
            options["ssl"] = self._tls
        return options

    def observe(self, result):
        row = result.get("receipt")
        if not isinstance(row, dict) or row.get("ref") != self.ref:
            return
        actual, fault = row.get("actual"), row.get("fault")
        if (isinstance(actual, dict) and all(type(v) is int and self.expected.get(k) == v for k, v in actual.items())
                and fault in (None, "heartbeat_lost", "worker_detached", "probe_error", "lease_expired")):
            self.receipt = {"actual": actual, "fault": fault}

    async def renew(self):
        try:
            result = await self.command("renew", token=self.token)
            self.observe(result)
            return result.get("renewed") is True
        except Rejected:
            return False

    async def close(self):
        if not self.token:
            return True
        try:
            async with asyncio.timeout(3):
                while True:
                    result = await self.command("cancel", token=self.token)
                    self.observe(result)
                    if result.get("released") is True:
                        return True
                    await asyncio.sleep(.1)
        except (TimeoutError, Rejected):
            # Fail closed. If cleanup is unconfirmed, keep the shared GPU
            # charged until the database lease naturally expires.
            return False


async def authenticate(authorize, engine, cfg, socket):
    try:
        return await asyncio.to_thread(authorize, engine, cfg, socket)
    except OfferRequired as request:
        pipeline = request.pipeline
    probes = socket.headers.getlist(PROBE_HEADER)
    if probes and (len(probes) != 1 or not re.fullmatch("[0-9a-f]{64}", probes[0])):
        raise Rejected()
    channel = Channel(pipeline, cfg.upstream_for(pipeline), key(cfg, pipeline), probes[0] if probes else None)
    await channel.sample()
    # Re-read every authorization fact. This is the only transaction
    # which consumes a browser ticket or commits a session.
    # A thread already inside the SQL transaction cannot be cancelled. Hand
    # the committed grant back to the WebSocket handler's cleanup scope even
    # if ASGI disconnects while the transaction owns the final slot.
    with CancelScope(shield=True):
        return await asyncio.to_thread(authorize, engine, cfg, socket, channel=channel)


def audit(grant):
    """Durable route identity and confirmed outputs. Never persist a ticket or transport address."""
    if grant.native_allocation is None:
        return None
    return {**grant.native_allocation, "ref": routes.reference(grant.id), **grant.cluster_channel.receipt}
