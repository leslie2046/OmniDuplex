"""Allocation contract shared by the PostgreSQL admission transaction and Native Head.

A hardware budget counts concurrent voice sessions using a GPU, even if
several dependent stages of the same session run on that GPU. Each worker
also has its own scheduling limit. API execution is charged per request at
the Unix-socket worker, never for the lifetime of a WebSocket.
"""
from collections import Counter

from .cluster_config import UNITS, digest, require


class Rejected(Exception):
    def __init__(self, code="no_healthy_instance"):
        super().__init__(code)
        self.code = code


def path(mode, api=(), *, speech=True):
    api = set(api)
    require(mode in UNITS and api <= {"llm", "tts", "asr"} and type(speech) is bool, "Unsupported path")
    require(mode == "cascade" or (not api and speech), "Invalid MiniCPM-o path")
    if not speech:
        api.discard("tts")
    excluded = {"speech" if name == "tts" else name for name in api}
    if not speech:
        excluded.add("speech")
    return {"api": sorted(api), "units": sorted(set(UNITS[mode]) - excluded)}


def hardware(allocation):
    return {f'{worker["node"]}/{gpu}' for worker in allocation["workers"].values() for gpu in worker["gpus"]}


def replicas(allocation):
    result = {int(sid): rid for worker in allocation["workers"].values()
              for sid, rid in worker["replicas"].items()}
    if "llm" in allocation["path"]["api"]:
        result[2] = 1
    if "tts" in allocation["path"]["api"]:
        result[5] = 0
    return result


def select(snapshot, requested, active, *, pin=None, probe=False):
    """Pure, all-or-nothing selection. Caller serializes reads and writes.

    pin is supplied only for Head revalidation or an operator generation
    probe. The Head must accept exactly the same physical assignment.
    """
    mode = snapshot["pipeline"]
    api = requested["api"]
    require(requested == path(mode, api, speech="speech" in requested["units"] or "tts" in api),
            "Invalid path")
    if snapshot["paused"] and not probe:
        raise Rejected("service_maintenance")
    if not all(snapshot["api"].get(name, {}).get("ready") for name in api):
        raise Rejected()
    occupancy = Counter()
    usage = Counter()
    count = 0
    for lease in active:
        if lease["cluster"] != snapshot["cluster"]:
            continue
        if lease["hardware"] != snapshot["hardware"]:
            raise Rejected("service_maintenance")
        usage.update(hardware(lease))
        if lease["pipeline"] == mode:
            if lease["generation"] != snapshot["generation"] or lease["profile"] != snapshot["profile"]:
                raise Rejected("service_maintenance")
            count += 1
            occupancy.update(lease["workers"].keys())
    if count >= snapshot["max_sessions"]:
        raise Rejected("capacity_exhausted")
    selected = {}
    for unit in requested["units"]:
        candidates = []
        compatible = False
        for slot, worker in snapshot["workers"].items():
            if (worker["unit"] != unit or pin is not None and unit in pin and pin[unit] != slot
                    or worker["state"] != "ready" and not (probe and worker["state"] == "probe_required")):
                continue
            require(set(worker["replicas"]) == {str(sid) for sid in UNITS[mode][unit]}
                    and all(type(rid) is int and rid >= 0 for rid in worker["replicas"].values()),
                    "Incomplete worker")
            compatible = True
            devices = {f'{worker["node"]}/{gpu}' for gpu in worker["gpus"]}
            if occupancy[slot] >= worker["capacity"] or any(usage[d] >= snapshot["gpus"][d] for d in devices):
                continue
            load = max(usage[d] / snapshot["gpus"][d] for d in devices)
            candidates.append((occupancy[slot] / worker["capacity"], load, slot))
        if not candidates:
            raise Rejected("capacity_exhausted" if compatible else "no_healthy_instance")
        _, _, chosen = min(candidates)
        row = snapshot["workers"][chosen]
        selected[chosen] = {k: row[k] for k in ("unit", "node", "gpus", "replicas")}
    return {**{k: snapshot[k] for k in ("cluster", "pipeline", "generation", "profile", "hardware")},
            "path": requested, "workers": selected}


def pin(allocation):
    return {row["unit"]: name for name, row in allocation["workers"].items()}


def reference(session_id):
    return digest(["native-session", session_id])[:32]
