"""Bounded local inventory and stop-only control for allowlisted native workers."""
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
import json
import re
import secrets
import subprocess
import threading
from types import SimpleNamespace

import stage_control as docker
from stage_control_agent import maintenance_lock, MAINTENANCE_LOCK
from pipeline_config import CLUSTERS
try:
    import cluster_config as cfg  # Node Agent image
except ImportError:
    from pathlib import Path
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))
    from omniduplex_native import cluster_config as cfg

LABELS = {"project": "com.docker.compose.project", "service": "com.docker.compose.service",
          **{k: "io.omniduplex.cluster." + k for k in ("node", "pipeline", "domain", "slot", "stage", "gpu")}}
FORMAT = ('{"id":{{json .Id}},"state":{{json .State.Status}},"start":{{json .State.StartedAt}}'
          + "".join(',"' + k + '":{{json (index .Config.Labels "' + v + '")}}' for k, v in LABELS.items()) + '}')
FAILURES = (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, docker.Rejected, RecursionError)


def inventory(project, target, runner):
    mode = CLUSTERS[target["profile"]]
    ids = runner(["ps", "-aq", "--no-trunc", "--filter", "label=com.docker.compose.project=" + project]).split()
    cfg.require(len(ids) <= 520 and len(ids) == len(set(ids)) and all(docker.ID.fullmatch(i) for i in ids),
                "Unknown inventory")
    groups = {}
    domain = None
    for offset in range(0, len(ids), 64):
        batch = ids[offset:offset+64]
        rows = [json.loads(line) for line in runner(["inspect", "--format", FORMAT, *batch]).splitlines()]
        cfg.require(len(rows) == len(batch) and {r["id"] for r in rows} == set(batch), "Inventory changed")
        for row in rows:
            slot, stage, service = row["slot"], row["stage"], row["service"]
            cfg.require(row["node"] == target["node"] and row["pipeline"] == mode and row["project"] == project
                        and cfg.NAME.fullmatch(slot) and docker.ID.fullmatch(row["domain"])
                        and domain in (None, row["domain"])
                        and row["state"] in {"created", "running", "paused", "exited", "dead", "restarting", "removing"},
                        "Invalid cluster labels")
            domain = row["domain"]
            if stage == "none":
                cfg.require(slot == service == "head", "Unknown Head")
            elif stage == "api":
                cfg.require(mode == "cascade" and slot == service and service in docker.API_WORKERS, "Unknown API")
            else:
                cfg.require(stage in {str(s) for s in range(len(cfg.NAMES[mode]))}
                            and service == f"worker-{slot}-{stage}" and re.fullmatch(r"0|[1-9][0-9]?", row["gpu"]),
                            "Unknown worker")
            members = groups.setdefault(slot, {})
            cfg.require(stage not in members, "Conflicting worker identities")
            members[stage] = row
    return groups


def stamp(group):
    return cfg.digest(sorted((row["id"], row["start"], row["state"], row["domain"]) for row in group.values()))


class Collector:
    def __init__(self, projects, host_ref, interval, gpu_sample, runner=docker.run):
        self.projects, self.host_ref, self.interval = projects, host_ref, interval
        self.gpu_sample, self.runner = gpu_sample, runner
        self.views = {name: SimpleNamespace(payload=None) for name in projects}
        self.stop = threading.Event()

    def sample(self):
        # GPU readings are sampled once for the entire machine. Consumers
        # group by host_ref and physical GPU, never sum per-project copies.
        gpu_status, gpus = self.gpu_sample()
        now = datetime.now(timezone.utc).isoformat()
        for project, target in self.projects.items():
            result = {"version": 1, "sampled_at": now, "host_ref": self.host_ref, "node": target["node"],
                      "profile": target["profile"], "pipeline": CLUSTERS[target["profile"]],
                      "gpu_status": gpu_status, "gpus": gpus, "docker_status": "unknown", "placements": []}
            try:
                groups = inventory(project, target, self.runner)
                result["placements"] = [
                    {"slot": slot, "target": stamp(group), "members": [
                        {k: row.get(k) for k in ("stage", "gpu", "state")} for row in group.values()]}
                    for slot, group in sorted(groups.items())]
                result["docker_status"] = "ok"
            except FAILURES:
                pass
            self.views[project].payload = json.dumps(result, allow_nan=False, separators=(",", ":")).encode()

    def loop(self):
        while not self.stop.is_set():
            self.sample()
            self.stop.wait(self.interval)


def stop(project, target, request, runner=docker.run):
    cfg.fields(request, ("slot", "target", "generation"))
    mode = CLUSTERS[target["profile"]]
    slot = request["slot"]
    group = inventory(project, target, runner)[slot]
    cfg.require(stamp(group) == request["target"] and re.fullmatch("[a-f0-9]{32}", request["generation"]),
                "Target changed")
    stages = tuple(sorted(int(s) for s in group))
    cfg.require(stages in cfg.UNITS[mode].values(), "Incomplete group")
    for stage, row in group.items():
        cfg.require(row["state"] == "running", "Worker not running")
        status = json.loads(runner(["exec", row["id"], "python", "-m", "omniduplex_native.cluster_ops",
                                    mode, "can-stop", slot, stage], timeout=8))
        cfg.require(status["generation"] == request["generation"] and status["node"] == target["node"]
                    and status["pipeline"] == mode and status["slot"] == slot and status["stage"] == int(stage),
                    "Unconfirmed target")
    cfg.require(inventory(project, target, runner)[slot] == group, "Worker changed")
    runner(["stop", "--time", "120", *(row["id"] for row in group.values())], timeout=135)
    return {"state": "stop_returned", "slot": slot, "target": request["target"]}


def handler(project, target, credential):
    class Control(BaseHTTPRequestHandler):
        def reply(self, status, data):
            raw = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def execute(self):
            headers = self.headers.get_all("Authorization") or []
            if len(headers) != 1 or not secrets.compare_digest(headers[0].encode(), ("Bearer " + credential).encode()):
                return self.reply(401, {"code": "unauthorized"})
            if self.command == "GET" and self.path == "/v1/control/health":
                return self.reply(200, {"version": 1, "profile": target["profile"], "cluster_stop": True})
            if self.command != "POST" or self.path != "/v1/control/cluster/stop":
                return self.reply(404, {"code": "not_found"})
            lengths = self.headers.get_all("Content-Length") or []
            if (len(lengths) != 1 or self.headers.get("Transfer-Encoding") or not re.fullmatch("[0-9]{1,4}", lengths[0])
                    or not 1 <= int(lengths[0]) <= 512 or self.headers.get_content_type() != "application/json"):
                return self.reply(400, {"code": "invalid_request"})
            try:
                request = json.loads(self.rfile.read(int(lengths[0])), object_pairs_hook=cfg.unique)
                with maintenance_lock(MAINTENANCE_LOCK):
                    result = stop(project, target, request)
            except FAILURES:
                # A lost Docker acknowledgement is uncertain. Re-read the
                # snapshot, never automatically retry a stale operation.
                return self.reply(409, {"code": "stop_unconfirmed"})
            self.reply(200, result)

        do_GET = execute
        do_POST = execute
    return Control
