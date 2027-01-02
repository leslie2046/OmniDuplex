"""Single-frontend native placement and admission fences.

The database owns the capacity lease. The Head owns physical attachment,
draining, one-shot WebSocket admission and the final execution fence. Keep
a reservation here until Native confirms session cleanup, even on a broken
Gateway connection. No browser-supplied id, model or replica is trusted.
"""
import asyncio
import base64
from collections import Counter, OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass, field
import logging
import os
import re
import secrets
import time
from types import SimpleNamespace

from . import cluster_config as cfg, cluster_routes as routes
from .cluster_registry import registry
from .cluster_routes import Rejected

log = logging.getLogger("vllm_omni.omniduplex.cluster_admission")
current_ticket = ContextVar("native_admission", default=None)
LEASE_TTL = 20  # Shorter than the PostgreSQL lease. Gateway renews every five seconds.
# A previous Head response always precedes the next committed DB lease. Bound
# the deadline against that earlier instant too, in case a POST is delayed.
MAX_FROM_PREVIOUS = 25
TICKET_HEADER = "X-OmniDuplex-Admission"
PROBE_HEADER = "X-OmniDuplex-Probe"
API_ADDRESS = "inproc://omniduplex-llm-api"


@dataclass
class Reservation:
    ref: str
    allocation: dict
    deadline: float
    acknowledged: float
    probe_ref: str | None = None
    connected: bool = False
    session: str | None = None
    reserved: bool = False
    actual: dict = field(default_factory=dict)
    audio: set = field(default_factory=set)
    completed: set = field(default_factory=set)
    failed: bool = False
    fault: str | None = None

    @property
    def replicas(self):
        return routes.replicas(self.allocation)


class Admissions:
    # DuplexOmniEngine uses this for frontend ownership at bootstrap. One
    # frontend owns all pools. Placement and warmup are per selected worker.
    live_group_count = 1

    def __init__(self, membership, *, clock=time.monotonic):
        self.membership = membership
        self.lock = membership.lock
        self.clock = clock
        self.tickets = {}
        self.sessions = {}
        self.recent = OrderedDict()
        self.probes = {}
        self.confirmed = {}
        self.sealed = membership.sealed
        self._next_check = 0

    def _expire(self):
        now = self.clock()
        for token, hold in list(self.tickets.items()):
            if now >= hold.deadline:
                if not hold.reserved:
                    self._forget(token)
                elif hold.deadline:
                    hold.failed = True
                    hold.fault = hold.fault or "lease_expired"
        while self.recent and next(iter(self.recent.values()))[0] <= now:
            self.recent.popitem(last=False)
        for token, (_, until) in list(self.probes.items()):
            if now >= until:
                del self.probes[token]

    def _forget(self, token):
        hold = self.tickets.pop(token)
        if hold.session is not None:
            self.sessions.pop(hold.session, None)
        self._remember(token, self._receipt(hold))

    def _remember(self, token, receipt):
        self.recent[cfg.digest(token)] = (self.clock() + 60, receipt)
        if len(self.recent) > 4096:
            self.recent.popitem(last=False)

    @staticmethod
    def _receipt(hold):
        return {"ref": hold.ref, "actual": {str(k): v for k, v in hold.actual.items()}, "fault": hold.fault}

    def receipt(self, token):
        with self.lock:
            if token in self.tickets:
                return self._receipt(self.tickets[token])
            item = self.recent.get(cfg.digest(token))
            return item[1] if item and item[0] > self.clock() else None

    def check_heartbeats(self):
        # The Coordinator normally detaches lost peers. Also bound a stalled
        # Hub cache: old UP reports cannot keep a session alive indefinitely.
        with self.lock:
            if self.clock() < self._next_check:
                return
            self._next_check = self.clock() + 1
            live = self.membership.live()
            for pair, worker in self.membership.members.items():
                if pair not in live:
                    self.membership.probed.discard(worker.slot)
            for hold in self.tickets.values():
                if any((int(sid), rid) not in live for row in hold.allocation["workers"].values()
                       for sid, rid in row["replicas"].items()):
                    hold.failed = True
                    hold.fault = "heartbeat_lost"

    def _snapshot(self, api):
        m = self.membership
        gpus = {f"{node}/{gpu}": limit for node, spec in m.data["nodes"].items()
                for gpu, limit in spec["gpus"].items()}
        workers = m.workers()
        for name in self.sealed:
            if name in workers:
                workers[name]["state"] = "sealed"
        return {"version": 1, "cluster": m.data["cluster"], "pipeline": m.mode, "head": m.spec["head"],
                "generation": m.generation, "profile": m.profile, "hardware": cfg.digest(m.data["nodes"]),
                "max_sessions": m.spec["max_sessions"], "paused": m.paused, "gpus": gpus,
                "api": api, "workers": workers}

    def offer(self, api, probe=None):
        with self.lock:
            self._expire()
            result = self._snapshot(api)
            result["sampled"] = self.clock()
            if probe is not None:
                if probe not in self.probes:
                    raise Rejected()
                result["probe_pin"] = self.probes[probe][0]
            return result

    def prepare(self, ref, allocation, api, probe=None, *, token, sampled):
        """Revalidate against live pools *after* the DB reservation, under the drain lock."""
        with self.lock:
            cfg.require(re.fullmatch("[a-f0-9]{32}", ref), "Invalid lease reference")
            snapshot = self.offer(api, probe)
            now = self.clock()
            if (not isinstance(token, str) or not re.fullmatch("[a-f0-9]{64}", token)
                    or type(sampled) not in (int, float) or not 0 <= now - sampled < 10
                    or token in self.tickets or cfg.digest(token) in self.recent
                    or any(t.ref == ref for t in self.tickets.values())):
                raise Rejected()
            if probe is not None:
                if (allocation["path"] != routes.path(self.membership.mode)
                        or not snapshot["probe_pin"].items() <= routes.pin(allocation).items()):
                    raise Rejected()
            selected = routes.select(snapshot, allocation["path"], (t.allocation for t in self.tickets.values()),
                                     pin=routes.pin(allocation), probe=probe is not None)
            if selected != allocation:
                raise Rejected()
            if probe is not None:
                del self.probes[probe]
            deadline = min(now + LEASE_TTL, sampled + MAX_FROM_PREVIOUS)
            self.tickets[token] = Reservation(ref, allocation, deadline, now,
                                             routes.reference(probe) if probe is not None else None)
            return token

    def claim(self, token):
        with self.lock:
            self._expire()
            self.check_heartbeats()
            hold = self.tickets.get(token)
            if not hold or hold.connected or hold.failed:
                raise Rejected()
            hold.connected = True

    def bind(self, token, session_id):
        with self.lock:
            self._expire()
            hold = self.tickets.get(token)
            if not hold or not hold.connected or hold.session or session_id in self.sessions or hold.failed:
                raise Rejected()
            hold.session = session_id
            self.sessions[session_id] = token

    def renew(self, token):
        with self.lock:
            self.check_heartbeats()
            if not self.valid(token):
                raise Rejected()
            hold = self.tickets[token]
            now = self.clock()
            hold.deadline = min(now + LEASE_TTL, hold.acknowledged + MAX_FROM_PREVIOUS)
            hold.acknowledged = now

    def valid(self, token):
        with self.lock:
            hold = self.tickets.get(token)
            return hold is not None and self.clock() < hold.deadline and not hold.failed

    def cancel(self, token):
        with self.lock:
            self._expire()
            hold = self.tickets.get(token)
            if hold is not None:
                hold.deadline = 0
                if not hold.reserved:
                    self._forget(token)
            elif cfg.digest(token) not in self.recent:
                # Cancel can overtake a timed-out prepare on another connection.
                self._remember(token, None)
            return token not in self.tickets

    def _session(self, session_id):
        token = self.sessions.get(session_id)
        if not self.valid(token):
            self._reject()
        return self.tickets[token]

    @staticmethod
    def _reject():
        from vllm_omni.engine.duplex.messages import DuplexSessionError
        raise DuplexSessionError("Native assignment unavailable", code="replica_unavailable", retryable=True)

    # Native DuplexReplicaPlacement interface. Called by the Orchestrator thread.
    def reserve(self, session_id):
        with self.lock:
            hold = self._session(session_id)
            live = self.membership.live()
            if hold.reserved or not all((int(sid), rid) in live for w in hold.allocation["workers"].values()
                                        for sid, rid in w["replicas"].items()):
                self._reject()
            hold.reserved = True
            log.info("native_lease event=bound pipeline=%s generation=%s ref=%s replicas=%s",
                     self.membership.mode, self.membership.generation, hold.ref, hold.replicas)
            return SimpleNamespace(group_id=hold.ref, replicas=hold.replicas)

    def check_session_availability(self, session_id):
        with self.lock:
            self._session(session_id)

    def route(self, session_id, stage_id):
        with self.lock:
            hold = self._session(session_id)
            rid = hold.replicas.get(stage_id)
            if not hold.reserved or rid is None:
                self._reject()
            if stage_id in self.membership.signatures and not (
                    stage_id == 2 and "llm" in hold.allocation["path"]["api"]):
                if (stage_id, rid) not in self.membership.members:
                    self._reject()
            return rid

    def observe(self, session_id, stage_id, replica_id, request_id):
        """Reject an old or foreign frame *before* the plugin sees it."""
        with self.lock:
            token = self.sessions.get(session_id)
            if not self.valid(token):
                return False
            hold = self.tickets[token]
            if not hold.reserved or hold.replicas.get(stage_id) != replica_id:
                return False
            if stage_id not in hold.actual:
                hold.actual[stage_id] = replica_id
                log.info("native_execution pipeline=%s generation=%s ref=%s request=%s stage=%d replica=%d",
                         self.membership.mode, self.membership.generation, hold.ref, routes.reference(request_id),
                         stage_id, replica_id)
            return True

    def observe_delivery(self, session_id, payload):
        with self.lock:
            hold = self.tickets.get(self.sessions.get(session_id))
            if not hold or not hold.probe_ref or hold.failed or self.clock() >= hold.deadline:
                return
            kind = payload.get("type")
            if kind == "response.output_audio.delta":
                rid = payload.get("response_id")
                try:
                    pcm = base64.b64decode(payload.get("delta"), validate=True)
                except (ValueError, TypeError):
                    pcm = b""
                if not pcm or len(pcm) % 2 or not isinstance(rid, str) or not rid:
                    hold.failed = True
                    hold.fault = "probe_error"
                elif any(pcm):
                    # Silence between chunks is legal. A wholly silent turn
                    # does not count as a successful generation probe.
                    hold.audio.add(rid)
            elif kind == "response.done":
                response = payload.get("response") or {}
                if response.get("status") == "completed" and response.get("id") in hold.audio:
                    hold.completed.add(response["id"])
            elif kind == "error":
                hold.failed = True
                hold.fault = "probe_error"

    def release(self, session_id):
        with self.lock:
            self._expire()
            token = self.sessions.get(session_id)
            if token is None:
                return
            hold = self.tickets[token]
            self._forget(token)
            # Both warmup and a second completed, audible generation must run on
            # the exact assigned workers. Never promote on registration or a GET.
            if hold.probe_ref and not hold.failed and len(hold.completed) >= 2 and hold.actual == hold.replicas:
                live = self.membership.live()
                if all(pair in live for pair in hold.actual.items()):
                    self.membership.probed.update(hold.allocation["workers"])
                    self.confirmed.update(dict.fromkeys(hold.allocation["workers"], hold.probe_ref))
            log.info("native_lease event=released pipeline=%s generation=%s ref=%s actual=%s",
                     self.membership.mode, self.membership.generation, hold.ref, hold.actual)

    def mark_unavailable(self, stage_id, replica_id):
        with self.lock:
            self.membership.retire(stage_id, replica_id)
            affected = []
            for hold in self.tickets.values():
                if hold.replicas.get(stage_id) == replica_id:
                    hold.failed = True
                    hold.fault = "worker_detached"
                    if hold.session:
                        affected.append(hold.session)
            return affected

    def snapshot(self):
        with self.lock:
            reserved = Counter((sid, rid) for h in self.tickets.values() for sid, rid in h.replicas.items())
            for pair in self.membership.members:
                reserved.setdefault(pair, 0)
            return {"reserved": reserved}

    def status(self, api):
        with self.lock:
            result = self.offer(api)
            result["leases"] = [{"ref": h.ref, "workers": list(h.allocation["workers"]),
                                 "actual": h.actual.copy(), "api": h.allocation["path"]["api"],
                                 "state": "closing" if not self.valid(t) else "bound" if h.reserved else "pending",
                                 "probe": bool(h.probe_ref)} for t, h in self.tickets.items()]
            for slot, worker in result["workers"].items():
                if slot in self.membership.probed:
                    worker["last_probe"] = self.confirmed.get(slot)
            result["draining"] = sorted(self.membership.draining)
            result["shutdown"] = self.membership.shutdown
            return result

    def control(self, op, slot, api):
        with self.lock:
            self._expire()
            m = self.membership
            workers = m.workers()
            cfg.require(slot == "all" or slot in workers, "Unknown worker")
            if op == "probe":
                cfg.require(not m.shutdown, "Generation already sealed")
                cfg.require(len(self.probes) < 32, "Too many unused probes")
                pin = {} if slot == "all" else {workers[slot]["unit"]: slot}
                code = secrets.token_hex(32)
                self.probes[code] = (pin, self.clock() + 120)
                return {"probe": code, "ref": routes.reference(code)}
            names = set(workers) if slot == "all" else {slot}
            if op == "drain":
                if slot == "all":
                    m.paused = True
                else:
                    m.draining.add(slot)
            elif op == "resume":
                if m.shutdown or names & self.sealed:
                    raise Rejected("stop_pending")
                if slot == "all":
                    m.paused = False
                else:
                    m.draining.discard(slot)
            elif op == "seal":
                if (not (m.paused if slot == "all" else slot in m.draining)
                        or any(names.intersection(h.allocation["workers"]) for h in self.tickets.values())
                        or (slot == "all" and m.spec["api"] and (set(api) != {"asr", "llm", "tts"}
                            or any(not item["ready"] or item["active"] for item in api.values())))):
                    raise Rejected("not_drained")
                for member in m.members.values():
                    if member.slot in names:
                        pool = m.pools[member.stage]
                        addr = pool._replica_id_to_addr.get(member.replica)
                        if not addr or addr in tuple(pool._affinity.values()):
                            raise Rejected("not_drained")
                if slot == "all":
                    m.shutdown = True
                    self.probes.clear()
                self.sealed.update(names & {row.slot for row in m.members.values()})
            else:
                raise ValueError("Unknown maintenance action")
            return self.status(api)


def install_placement(orchestrator, frontend_count):
    if not cfg.enabled():
        return
    cfg.require(frontend_count == 1 and orchestrator.replica_placement is None,
                "Use one Native frontend with cluster-owned routing")
    m = registry()
    m.pools = orchestrator.stage_pools
    cfg.require(orchestrator.duplex_session_config.max_sessions == m.spec["max_sessions"],
                "Head session limit mismatch")
    m.defaults = orchestrator.sampling_defaults()
    if m.spec["api"]:
        pool = m.pools[2]
        api = pool.clients[0].cluster_api
        cfg.require(api is not None and pool.num_replicas == 1, "Unexpected bootstrap LLM inventory")
        pool.add_client(API_ADDRESS, api, replica_id=1)
        pool._od_api_address = API_ADDRESS
    m.admissions = Admissions(m)
    orchestrator.replica_placement = m.admissions


def bind_session(session_id):
    if cfg.enabled():
        registry().admissions.bind(current_ticket.get(), session_id)


def filter_frames(orchestrator, stage_id, replica_id, raw):
    """Fence frames before first audio, KV notifications and output processing.

    Some connector senders finish with only a raw terminal. Include these in
    execution evidence as well as the downstream processed outputs.
    """
    placement = getattr(orchestrator, "replica_placement", None)
    if not isinstance(placement, Admissions):
        return
    accepted = []
    for item in raw.outputs:
        rid = getattr(item, "request_id", None)
        state = orchestrator.request_states.get(rid)
        session_id = getattr(state, "session_id", None)
        if session_id and placement.observe(session_id, stage_id, replica_id, rid):
            accepted.append(item)
    raw.outputs = accepted


def worker_request(request):
    if not cfg.enabled():
        return
    # The Orchestrator sees the internal EngineCore request_id on raw frames.
    log.info("native_worker pipeline=%s generation=%s node=%s slot=%s stage=%s replica=%s request=%s",
             os.getenv("_OD_CLUSTER_PIPELINE"), os.getenv("_OD_CLUSTER_GENERATION"), os.getenv("_OD_CLUSTER_NODE"),
             os.getenv("_OD_CLUSTER_SLOT"), os.getenv("_OD_CLUSTER_STAGE"), os.getenv("_OD_CLUSTER_REPLICA"),
             routes.reference(request.request_id))


async def serve(handler, websocket, native):
    """A private admission token is never forwarded into session JSON or model inputs."""
    if not cfg.enabled():
        return await native(websocket)
    from contextlib import suppress
    manager = registry().admissions
    token = websocket.headers.get(TICKET_HEADER)
    try:
        manager.claim(token)
    except Rejected:
        await websocket.close(code=1008)
        return
    scope = current_ticket.set(token)
    task = asyncio.create_task(native(websocket))
    try:
        while not task.done():
            await asyncio.wait({task}, timeout=1)
            manager.check_heartbeats()
            if not task.done() and not manager.valid(token):
                with suppress(Exception):
                    await websocket.close(code=1013, reason="native_lease_expired")
                break
        if task.done():
            return task.result()
    finally:
        current_ticket.reset(scope)
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        with manager.lock:
            hold = manager.tickets.get(token)
            session = hold.session if hold else None
            manager.cancel(token)
        if session is not None:
            handle = handler._omni.get_session(session)
            if handle and not handle.closed:
                with suppress(Exception):
                    await handle.close(reason="disconnect")
