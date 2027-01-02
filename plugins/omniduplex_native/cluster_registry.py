"""Generation-fenced membership shared by the Master and Orchestrator threads.

WireGuard /32 peer identity is the transport trust boundary. Registrations
carry no credentials. A native replica number is never recycled in a Head
generation, including after a worker reuses its logical placement name.
"""
from contextlib import nullcontext
from dataclasses import dataclass
import logging
import math
import os
import re
import secrets
import threading
import time

from . import cluster_config as cfg
from .stage_readiness import MAX_AGE_SECONDS

log = logging.getLogger("vllm_omni.omniduplex.cluster_registry")
_current = None


def registry():
    if _current is None:
        raise RuntimeError("Cluster Master is not initialized in this process")
    return _current


def registration_guard():
    # The single ROUTER thread enters this after poll signals a message.
    # Do not let a maintenance seal split permit() from registered().
    return registry().lock if cfg.enabled() else nullcontext()


def prepare(config):
    data = cfg.read()
    mode = os.environ["_OD_CLUSTER_PIPELINE"]
    os.environ["_OD_CLUSTER_PROFILE"] = cfg.apply_profile(config, data, mode)
    os.environ["_OD_CLUSTER_DOMAIN"] = cfg.domain(data, mode)
    if os.environ["_OD_CLUSTER_SLOT"] != "head":
        sid = int(os.environ["_OD_CLUSTER_STAGE"])
        os.environ["_OD_CLUSTER_LIMIT"] = str(data["pipelines"][mode]["limits"][cfg.NAMES[mode][sid]])
    return True


def start_master(master, plans):
    global _current
    from vllm_omni.engine.stage_engine_startup import _serialize_stage_config

    mode = os.environ["_OD_CLUSTER_PIPELINE"]
    data = cfg.read()
    cfg.require(cfg.domain(data, mode) == os.environ["_OD_CLUSTER_DOMAIN"], "Cluster changed during startup")
    expected = {}
    for plan in plans:
        if plan.stage_id < len(cfg.NAMES[mode]):
            replica, = plan.replicas
            expected[plan.stage_id] = signature(_serialize_stage_config(replica.stage_cfg))
    cfg.require(set(expected) == set(range(len(cfg.NAMES[mode]))), "Incomplete native deployment")
    _current = Registry(data, mode, master.deployment_id, os.environ["_OD_CLUSTER_PROFILE"], expected)


def signature(wire):
    """Check the actual typed registration as well as the effective deployment YAML."""
    model = wire["model_config"]
    topology = wire["stage_pipeline_config"]
    load = wire.get("load_config", {})
    return cfg.digest([topology["stage_id"], topology.get("model_stage"), model.get("model"),
                       model.get("revision"), model.get("code_revision"), model.get("model_arch"),
                       load.get("tokenizer"), model.get("tokenizer_revision"), model.get("duplex_max_sessions"),
                       wire["scheduler_config"]["max_num_seqs"]])


def worker_identity(sid, rid, generation):
    if cfg.enabled():
        cfg.require(sid == int(os.environ["_OD_CLUSTER_STAGE"]) and type(rid) is int and rid >= 0
                    and generation == os.environ["_OD_CLUSTER_GENERATION"], "Invalid Master response")
        os.environ["_OD_CLUSTER_REPLICA"] = str(rid)


def check_master(response):
    if (not isinstance(response.get("deployment_id"), str) or not response["deployment_id"]
            or response.get("cluster_profile") != os.environ["_OD_CLUSTER_PROFILE"]):
        raise ValueError("Mismatched Head, model or cluster profile")
    os.environ["_OD_CLUSTER_GENERATION"] = response["deployment_id"]


def stamp(payload):
    sid = int(os.environ["_OD_CLUSTER_STAGE"])
    cfg.require(sid == payload["stage_id"], "Unexpected worker Stage")
    payload["deployment_id"] = os.environ["_OD_CLUSTER_GENERATION"]
    os.environ["_OD_CLUSTER_BOOT"] = secrets.token_hex(16)
    payload["cluster_worker"] = {
        "slot": os.environ["_OD_CLUSTER_SLOT"], "profile": os.environ["_OD_CLUSTER_PROFILE"],
        "boot": os.environ["_OD_CLUSTER_BOOT"], "placement": os.environ["_OD_CLUSTER_PLACEMENT"],
    }


@dataclass(frozen=True)
class Member:
    slot: str
    stage: int
    replica: int
    boot: str
    placement: dict


class Registry:
    def __init__(self, data, mode, generation, profile, signatures, *, reader=cfg.read):
        self.mode = mode
        self.data = data
        self.spec = data["pipelines"][mode]
        self.generation = generation
        self.profile = profile
        self.signatures = signatures
        self.domain = cfg.domain(data, mode)
        self.reader = reader
        self.lock = threading.RLock()
        self.members = {}
        self.boots = set()
        self.pools = None
        self.probed = set()
        self.draining = set()
        self.paused = False
        self.sealed = set()
        self.shutdown = False
        self.last_fault = {}

    def inventory(self):
        data = self.reader()
        cfg.require(cfg.domain(data, self.mode) == self.domain, "Drain and rebuild for a change of trust domain")
        return cfg.placements(data, self.mode)

    def permit(self, msg, peer):
        try:
            claim = msg["cluster_worker"]
            cfg.fields(claim, ("slot", "profile", "boot", "placement"))
            sid = msg["stage_id"]
            slot = claim["slot"]
            placement = self.inventory()[slot]
            addr = self.data["nodes"][placement["node"]]["address"]
            if (type(sid) is not int or sid not in placement["stages"]
                    or msg["replica_id"] != -1 or msg["replica_bind_address"] != addr or peer != addr
                    or msg["deployment_id"] != self.generation or claim["profile"] != self.profile
                    or claim["placement"] != cfg.digest(placement) or not re.fullmatch("[a-f0-9]{32}", claim["boot"])
                    or signature(msg["stage_config"]) != self.signatures[sid]):
                return False
            with self.lock:
                if self.shutdown or slot in self.sealed or claim["boot"] in self.boots or any(
                        m.slot == slot and (m.stage == sid or m.placement != placement) for m in self.members.values()):
                    return False
                # The Master's single ROUTER thread consumes the validated
                # placement before processing a subsequent registration.
                msg["_accepted_placement"] = placement
                return True
        except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError, RecursionError):
            return False

    def registered(self, msg, rid):
        claim = msg["cluster_worker"]
        member = Member(claim["slot"], msg["stage_id"], rid, claim["boot"], msg["_accepted_placement"])
        with self.lock:
            self.boots.add(member.boot)
            self.members[member.stage, rid] = member
            self.probed.discard(member.slot)
            self.last_fault.pop(member.slot, None)
        self.record("registered", member)

    def retire(self, sid, rid, reason="detached"):
        with self.lock:
            member = self.members.pop((sid, rid), None)
            if member:
                self.probed.discard(member.slot)
                if not any(row.slot == member.slot for row in self.members.values()):
                    self.sealed.discard(member.slot)
                self.last_fault[member.slot] = reason
                self.record(reason, member)

    def advertise(self, result):
        with self.lock:
            result["cluster_members"] = [cfg.digest(m.boot) for m in self.members.values()]
            result["cluster_sealed"] = [cfg.digest(m.boot) for m in self.members.values() if m.slot in self.sealed]
        return result

    def record(self, event, member):
        log.info("native_membership event=%s pipeline=%s generation=%s node=%s slot=%s stage=%d replica=%d",
                 event, self.mode, self.generation, member.placement["node"], member.slot, member.stage, member.replica)

    def live(self):
        """Require a fresh inference heartbeat AND an attached, available client."""
        now = time.time()
        live = set()
        for sid in self.signatures:
            pool = self.pools[sid]
            for rep, rid in pool._collect_serviceable_replicas():
                if (pool.is_replica_available(rid) and math.isfinite(rep.last_heartbeat)
                        and -5 <= now - rep.last_heartbeat <= MAX_AGE_SECONDS):
                    live.add((sid, rid))
        return live

    def workers(self):
        """Caller holds lock. A connector pair must pass every check together."""
        inventory = self.inventory()
        live = self.live()
        members = {}
        for key, member in self.members.items():
            members.setdefault(member.slot, {})[member.stage] = member
        result = {}
        for slot in sorted(set(inventory) | set(members)):
            stages = members.get(slot, {})
            plan = next(iter(stages.values())).placement if stages else inventory[slot]
            replicas = {str(sid): member.replica for sid, member in stages.items()}
            if inventory.get(slot) != plan:
                state = "changed"
            elif len(stages) != len(plan["stages"]):
                state = self.last_fault.get(slot, "missing")
            elif not all((sid, m.replica) in live for sid, m in stages.items()):
                self.probed.discard(slot)
                state = "unavailable"
            elif slot in self.draining:
                state = "draining"
            elif slot not in self.probed:
                state = "probe_required"
            else:
                state = "ready"
            result[slot] = {**plan, "replicas": replicas, "state": state}
        return result


def register(msg, replica_id):
    if cfg.enabled():
        registry().registered(msg, replica_id)


def attach_failed(stage_id, replica_id):
    if cfg.enabled():
        registry().retire(stage_id, replica_id, "attach_failed")
