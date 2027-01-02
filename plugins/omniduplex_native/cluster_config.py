"""Strict, operator-owned inventory for native distributed pipelines.

The trust domain, hardware budgets and model profile are fixed for one
deployment. Only the set of worker placements can change without a restart.
Used by the launcher, workers and Head. Never load user/model parameters here.
"""
import hashlib
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import re

UNITS = {
    "cascade": {"asr": (0,), "judge": (1,), "llm": (2,), "speech": (3, 4)},
    "minicpm-o": {"thinker": (0,), "speech": (1, 2)},
}
PROFILES = {"cascade": "omniduplex_cascade_judged", "minicpm-o": "minicpmo_4_5"}
NAMES = {"cascade": ("asr", "judge", "llm", "talker", "code2wav"),
         "minicpm-o": ("thinker", "tts", "token2wav")}
PRIVATE = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
NAME = re.compile("[a-z][a-z0-9-]{0,30}")
MAX_SIZE = 256 * 1024
INVENTORY = Path("/etc/omniduplex/cluster.json")


def enabled():
    return bool(os.getenv("_OD_CLUSTER_PIPELINE"))


def connector_scope(generation):
    # Bind sender/receiver discovery to their placement. Another speech
    # replica on this host must never satisfy a missing peer's visibility test.
    if enabled() and os.environ["_OD_CLUSTER_SLOT"] != "head":
        return digest([generation, os.environ["_OD_CLUSTER_PIPELINE"], os.environ["_OD_CLUSTER_SLOT"]])
    return generation


def segment_name(scope, key):
    # All of a node's workers share host IPC. Upstream isolates wakeups by
    # scope but otherwise addresses the data segment by request key alone.
    if not enabled():
        return key
    require(isinstance(scope, str) and scope, "Missing cluster connector scope")
    return "od_" + digest([scope, key])


def digest(value):
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def positive(value, maximum=1024):
    return type(value) is int and 1 <= value <= maximum


def fields(obj, expected):
    require(isinstance(obj, dict) and set(obj) == set(expected), "Missing or unsupported cluster fields")


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate cluster field or identity")
        result[key] = value
    return result


def validate(data):
    fields(data, ("version", "cluster", "nodes", "pipelines"))
    require(type(data["version"]) is int and data["version"] == 1, "Unsupported cluster version")
    require(isinstance(data["cluster"], str) and NAME.fullmatch(data["cluster"]), "Invalid cluster ID")
    nodes = data["nodes"]
    require(isinstance(nodes, dict) and 1 <= len(nodes) <= 128, "Expected one or more nodes")
    addresses = set()
    for node, spec in nodes.items():
        fields(spec, ("address", "gpus"))
        require(NAME.fullmatch(node) and isinstance(spec["address"], str), "Invalid node identity")
        addr = IPv4Address(spec["address"])
        require(any(addr in net for net in PRIVATE) and addr not in addresses,
                "Each node needs a distinct private WireGuard IPv4 address")
        addresses.add(addr)
        gpus = spec["gpus"]
        require(isinstance(gpus, dict) and gpus and all(
            re.fullmatch("0|[1-9][0-9]?", k) and positive(v) for k, v in gpus.items()),
            "Declare each physical GPU index once with its shared session budget")
    pipes = data["pipelines"]
    require(isinstance(pipes, dict) and pipes and set(pipes) <= set(UNITS), "Unsupported pipeline")
    ports = set()
    for mode, spec in pipes.items():
        fields(spec, ("head", "master_port", "http_port", "max_sessions", "limits", "api", "workers"))
        head = spec["head"]
        require(isinstance(head, str) and head in nodes and positive(spec["max_sessions"]), "Invalid Head")
        for key in ("master_port", "http_port"):
            port = spec[key]
            require(positive(port, 65535) and port >= 1024 and (head, port) not in ports, "Invalid or conflicting port")
            ports.add((head, port))
        fields(spec["limits"], NAMES[mode])
        require(all(positive(limit) for limit in spec["limits"].values()), "Invalid scheduler limit")
        # MiniCPM-o's fixed CUDA graph and codec batch sizes are single-stream.
        if mode == "minicpm-o":
            require(all(v == 1 for v in spec["limits"].values()), "Scale MiniCPM-o with independent replicas")
        require(type(spec["api"]) is bool and (mode == "cascade" or not spec["api"]), "Unsupported API placement")
        workers = spec["workers"]
        require(isinstance(workers, dict) and 1 <= len(workers) <= 256, "Invalid worker inventory")
        units = set()
        for slot, worker in workers.items():
            fields(worker, ("unit", "node", "gpus"))
            unit, node, devices = worker["unit"], worker["node"], worker["gpus"]
            require(NAME.fullmatch(slot) and slot not in ("head", "asr-api", "llm-api", "tts-api", "all")
                    and isinstance(unit, str) and unit in UNITS[mode], "Unknown worker or split connector group")
            require(isinstance(node, str) and node in nodes and isinstance(devices, list)
                    and len(devices) == len(UNITS[mode][unit])
                    and all(isinstance(g, str) and g in nodes[node]["gpus"] for g in devices),
                    "Assign one GPU per Stage, keeping connector peers on the same node")
            units.add(unit)
        require(units == set(UNITS[mode]), "At least one configured worker per native unit is required for cold start")
    return data


def read(path=INVENTORY):
    with Path(path).open("rb") as stream:
        raw = stream.read(MAX_SIZE + 1)
    require(len(raw) <= MAX_SIZE, "Cluster inventory too large")
    return validate(json.loads(raw, object_pairs_hook=unique))


def domain(data, mode):
    # Other pipelines share only the host/GPU accounting domain.
    spec = {k: v for k, v in data["pipelines"][mode].items() if k != "workers"}
    return digest([data["version"], data["cluster"], data["nodes"], mode, spec])


def placements(data, mode):
    result = {}
    spec = data["pipelines"][mode]
    for slot, worker in spec["workers"].items():
        unit = worker["unit"]
        stages = UNITS[mode][unit]
        result[slot] = {**worker, "stages": list(stages),
                        "capacity": min(spec["limits"][NAMES[mode][sid]] for sid in stages)}
    return result


def apply_profile(config, data, mode):
    """Use identical scheduler, connector and cache settings on Head and Workers."""
    spec = data["pipelines"][mode]
    names = NAMES[mode]
    require(config["pipeline"] == PROFILES[mode] and config.get("session_mode") == "duplex",
            "Unexpected native pipeline")
    require(not config.get("edges") and not config.get("runtime")
            and config["connectors"]["connector_of_shared_memory"]["name"] == "SharedMemoryConnector",
            "Use only the native in-group shared memory connector")
    # Upstream uses setdefault for the deployment scope. The fixed scope in
    # the standalone Cascade YAML would override the per-placement value.
    for profile in (config, *config.get("platforms", {}).values()):
        connector = profile.get("connectors", {}).get("connector_of_shared_memory", {})
        connector.get("extra", {}).pop("wakeup_scope", None)
    stages = config["stages"]
    require([s["stage_id"] for s in stages] == list(range(len(names))), "Unsupported native topology")
    config["duplex_session"]["max_sessions"] = spec["max_sessions"]
    sender, receiver = UNITS[mode]["speech"]
    for stage in stages:
        sid = stage["stage_id"]
        for kind, expected in (("input_connectors", {f"from_stage_{sender}": "connector_of_shared_memory"}
                                if sid == receiver else {}),
                               ("output_connectors", {f"to_stage_{receiver}": "connector_of_shared_memory"}
                                if sid == sender else {})):
            require(stage.get(kind, {}) == expected, "Unsupported cross-node connector topology")
        require(stage.get("backend") != "api" and stage.get("num_replicas", 1) == 1
                and not stage.get("engine_input_source"),
                "Use native workers and add replicas through the cluster inventory")
        stage["max_num_seqs"] = spec["limits"][names[sid]]
        if sid == 0:
            stage["mm_processor_cache_gb"] = 0
    for stage in config.get("platforms", {}).get("cuda", {}).get("stages", []):
        require(stage.get("num_replicas", 1) == 1 and not any(
            k in stage for k in ("input_connectors", "output_connectors")), "Conflicting CUDA topology")
        if "max_num_seqs" in stage:
            stage["max_num_seqs"] = spec["limits"][names[stage["stage_id"]]]
    return digest([domain(data, mode), config])
