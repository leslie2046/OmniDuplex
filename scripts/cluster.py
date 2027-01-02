#!/usr/bin/env python3
"""Render and operate only the portion of one native pipeline assigned to this host."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "plugins"))
from omniduplex_native import cluster_config as cfg
from omniduplex_native.cluster_config import require

API_SERVICES = ("asr-api", "llm-api", "tts-api")
HEAD_ACTIONS = ("status", "probe", "drain", "resume", "seal")
ACTIONS = ("config", "pull", "start", "stop", "logs", "ps", "verify", *HEAD_ACTIONS)
PREFIX = "io.omniduplex.cluster."
IMAGE = "${OMNI_IMAGE:-testdify.njueai.cn:6000/leslie2046/omniduplex:0.36.0-native}"


def check_daemon():
    context = subprocess.check_output(["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
                                      text=True).strip()
    require(context.startswith("unix://") and os.environ.get("DOCKER_HOST", "unix://").startswith("unix://"),
            "Run the launcher on each host with its local Docker daemon")


def check_network(data, mode, node):
    check_daemon()
    local = data["nodes"][node]["address"]
    head = data["pipelines"][mode]["head"]
    peers = set(data["nodes"]) - {node} if node == head else {head}
    for peer in sorted(peers):
        address = data["nodes"][peer]["address"]
        route, = json.loads(subprocess.check_output(["ip", "-j", "route", "get", address]))
        link, = json.loads(subprocess.check_output(["ip", "-j", "-d", "link", "show", "dev", route["dev"]]))
        require(route.get("prefsrc") == local and link.get("linkinfo", {}).get("info_kind") == "wireguard"
                and "UP" in link.get("flags", []), "Expected an active WireGuard route with the declared source IP")
    if not peers:
        interfaces = json.loads(subprocess.check_output(["ip", "-j", "-d", "address", "show"]))
        require(any(info.get("local") == local and "UP" in link.get("flags", [])
                    and link.get("linkinfo", {}).get("info_kind") == "wireguard"
                    for link in interfaces for info in link.get("addr_info", [])), "Invalid WireGuard address")


def render(data, mode, node, folder):
    spec = data["pipelines"][mode]
    require(node in data["nodes"], "Unknown node")
    labels = {PREFIX + "name": data["cluster"], PREFIX + "node": node, PREFIX + "pipeline": mode,
              PREFIX + "domain": cfg.domain(data, mode)}
    services = {}

    def native(name, slot, stage, gpu):
        head = slot == "head"
        env = {
            "OMNI_LOCAL_ASR_MODEL": "${OMNI_LOCAL_ASR_MODEL-Qwen/Qwen3-ASR-0.6B}",
            "OMNI_LOCAL_TTS_MODEL": "${OMNI_LOCAL_TTS_MODEL-Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice}",
            "OD_ASR_DEFAULTS": None, "OD_JUDGE_DEFAULTS": None,
            "HF_HOME": "/root/.cache/huggingface", "HF_HUB_OFFLINE": "${HF_HUB_OFFLINE:-1}",
            "HF_ENDPOINT": "${HF_ENDPOINT:-https://huggingface.co}", "VLLM_CACHE_ROOT": "/root/.cache/vllm/" + name,
            "VLLM_WORKER_MULTIPROC_METHOD": "spawn", "OMNI_INCREMENTAL_TTS": "${OMNI_INCREMENTAL_TTS:-1}",
            "OMNI_TOOL_PARSER": "${OMNI_TOOL_PARSER:-}", "OMNI_OTEL_ENABLED": "${OMNI_OTEL_ENABLED:-0}",
            "OMNI_OTEL_CONTENT_LOGS_ENABLED": "${OMNI_OTEL_CONTENT_LOGS_ENABLED:-0}",
            "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
            "OTEL_EXPORTER_OTLP_ENDPOINT": "${OTEL_EXPORTER_OTLP_ENDPOINT:-http://127.0.0.1:4318}",
            "OTEL_EXPORTER_OTLP_HEADERS": "${OTEL_EXPORTER_OTLP_HEADERS:-}",
            "OTEL_EXPORTER_OTLP_LOGS_HEADERS": "${OTEL_EXPORTER_OTLP_LOGS_HEADERS:-}",
        }
        volumes = ["${HF_CACHE:-./cache/huggingface}:/root/.cache/huggingface",
                   "vllm-cache:/root/.cache/vllm", "./deploy/native:/config:ro", "stage-tmp:/tmp",
                   {"type": "bind", "source": str(folder), "target": "/etc/omniduplex", "read_only": True,
                    "bind": {"create_host_path": False}}]
        if head:
            prefix = "OMNI_CLUSTER_" + ("CASCADE" if mode == "cascade" else "E2E")
            env.update(OMNI_CLUSTER_KEY="${" + prefix + "_KEY:-}", OMNI_CLUSTER_ADMIN_KEY="${" + prefix + "_ADMIN_KEY:-}",
                       OMNI_PORT=str(spec["http_port"]), OMNI_AUDIO_IDLE_TIMEOUT_S="${OMNI_AUDIO_IDLE_TIMEOUT_S:-60}")
            if mode == "cascade":
                # Local ASR overrides and Stage IO are signed even when no
                # external provider workers are deployed.
                env.update(OMNI_LLM_API_ROUTE_SECRET="${OMNI_LLM_API_ROUTE_SECRET:-}",
                           OMNI_SERVER_MCP_SERVERS="${OMNI_SERVER_MCP_SERVERS:-{}}",
                           OMNI_MCP_JUHE_TOKEN="${OMNI_MCP_JUHE_TOKEN:-}")
            if spec["api"]:
                env.update(OMNI_TTS_PRECONNECT="${OMNI_TTS_PRECONNECT-1}",
                           OMNI_TTS_SEED3_PRECONNECT="${OMNI_TTS_SEED3_PRECONNECT-1}",
                           OMNI_ASR_PRECONNECT="${OMNI_ASR_PRECONNECT-1}")
                volumes.append("api-stage-socket:/run/omniduplex-api:ro")
        services[name] = {
            "image": IMAGE, "network_mode": "host", "ipc": "host", "init": True,
            "stop_grace_period": "120s", "restart": "no", "volumes": volumes, "environment": env,
            "labels": {**labels, PREFIX + "slot": slot, PREFIX + "stage": stage, PREFIX + "gpu": gpu},
            "entrypoint": ["python", "-m", "omniduplex_native.cluster_start"],
            "command": [mode, node, slot, stage, gpu],
            "deploy": {"resources": {"reservations": {"devices": [
                {"driver": "nvidia", "device_ids": [gpu], "capabilities": ["gpu"]}]}}},
        }

    if spec["head"] == node:
        native("head", "head", "none", min(data["nodes"][node]["gpus"], key=int))
        if spec["api"]:
            for name in API_SERVICES:
                services[name] = {"extends": {"file": "docker-compose.stages.yml", "service": name},
                                  "labels": {**labels, PREFIX+"slot": name, PREFIX+"stage": "api"},
                                  "environment": {"OMNI_CAPACITY_PROJECT": "", "OMNI_CAPACITY_PROFILE": ""}}
    for slot, placement in cfg.placements(data, mode).items():
        if placement["node"] == node:
            for sid, gpu in zip(placement["stages"], placement["gpus"]):
                native(f"worker-{slot}-{sid}", slot, str(sid), gpu)
    require(services, "This pipeline has no placement on the selected node")
    return {"name": f'od-{data["cluster"]}-{mode}', "services": services,
            "volumes": {v: {} for v in ("stage-tmp", "api-stage-socket", "vllm-cache")}}


def validate_env(services, mode, api):
    if "head" not in services:
        return
    env = services["head"]["environment"]
    keys = [env[k] for k in ("OMNI_CLUSTER_KEY", "OMNI_CLUSTER_ADMIN_KEY")]
    signing = env.get("OMNI_LLM_API_ROUTE_SECRET")
    if mode == "cascade" and api:
        require(signing, "Missing route signing key")
        for worker in API_SERVICES:
            section = services[worker]["environment"]
            name = "OMNI_" + worker.split("-")[0].upper() + "_API_RESOLVE"
            require(section.get(name + "_URL"), "Missing API resolver URL")
            keys.append(section.get(name + "_TOKEN"))
    require(all(k and re.fullmatch(r"[a-zA-Z0-9_-]{32,256}", k) for k in keys)
            and len(set(keys)) == len(keys) and (not signing or len(signing.encode()) >= 32 and signing not in keys),
            "Configure distinct private Head, signing and resolver keys")


class Project:
    def __init__(self, data, mode, node, folder, *, env_file):
        self.data, self.mode, self.node = data, mode, node
        self.spec = data["pipelines"][mode]
        self.compose = render(data, mode, node, folder)
        self.services = self.compose["services"]
        self.env_file = env_file

    def run(self, *args, capture=False):
        command = ["docker", "compose", "--env-file", str(self.env_file), "--project-directory", str(ROOT),
                   "-p", self.compose["name"], "--profile", "*", "-f", "-", *args]
        env = dict(os.environ, OMNI_STAGE_PROFILE="cascade_judge_9b" if self.mode == "cascade" else "minicpmo",
                   OMNIDUPLEX_SHARED_LLM=str(int(self.spec["api"])), OMNI_LLM_STAGE_ID="2",
                   OMNI_TALKER_STAGE_ID="3", OMNI_CODEC_STAGE_ID="4", COMPOSE_PROFILES="")
        return subprocess.run(command, check=True, env=env, input=json.dumps(self.compose), text=True,
                              stdout=subprocess.PIPE if capture else None).stdout

    def execute(self, service, op, slot, *args):
        require(service in self.services, "Run this command on the assigned node")
        raw = self.run("exec", "-T", service, "python", "-m", "omniduplex_native.cluster_ops",
                       self.mode, op, slot, *args, capture=True)
        return json.loads(raw)

    def local(self, slot):
        names = [name for name, spec in self.services.items()
                 if slot == "all" or spec["labels"][PREFIX+"slot"] == slot]
        require(names, "No such local placement")
        return names

    def verify_context(self):
        check_daemon()
        ids = subprocess.check_output(["docker", "ps", "-aq", "--no-trunc", "--filter",
                                       "label=com.docker.compose.project=" + self.compose["name"]], text=True).split()
        if not ids:
            return {}
        require(len(ids) <= 520 and all(re.fullmatch("[a-f0-9]{64}", i) for i in ids), "Invalid local inventory")
        states = {}
        command = ["docker", "inspect", "--format", "{{.State.Status}} {{json .Config.Labels}}", *ids]
        for row in subprocess.check_output(command, text=True).splitlines():
            state, raw = row.split(" ", 1)
            labels = json.loads(raw)
            name = labels.get("com.docker.compose.service")
            require(name not in states and name in self.services and all(labels.get(k) == v for k, v in self.services[name]["labels"].items()),
                    "Existing project differs from the inventory. Drain and remove old placements first")
            states[name] = state
        require(len(states) == len(ids), "Local inventory changed")
        return states

    def action(self, action, slot):
        if action == "config":
            self.run("config", "--quiet")
            return {"project": self.compose["name"], "node": self.node, "services": list(self.services),
                    "head": self.spec["head"], "pipeline": self.mode}
        if action in HEAD_ACTIONS:
            self.verify_context()
            require(action != "probe", "Use the authenticated generation probe")
            require(slot == "all" or slot in self.spec["workers"], "Unknown worker")
            require(action != "status" or slot == "all", "Status covers the entire pipeline")
            return self.execute("head", action, slot)
        names = self.local(slot)
        if action in ("logs", "ps", "pull"):
            check_daemon()
        if action == "logs":
            self.run("logs", "--tail", "100", *names)
        elif action == "ps":
            self.run("ps", "--all", *names)
        elif action == "pull":
            self.run("pull", *names)
        elif action == "start":
            check_network(self.data, self.mode, self.node)
            states = self.verify_context()
            if "head" in self.services:
                require(states.get("head") == "running" or not states and "head" in names,
                        "Start the Head with a clean project. A lost Head requires full generation recovery")
            services = json.loads(self.run("config", "--format", "json", capture=True))["services"]
            validate_env(services, self.mode, self.spec["api"])
            # No automatic recreation, dependency start, takeover or orphan removal.
            self.run("up", "-d", "--no-build", "--no-recreate", "--no-deps", *names)
        else:
            require(action in ("verify", "stop"), "Unsupported action")
            states = self.verify_context()
            workers = [name for name in names if name.startswith("worker-")]
            stopping = action == "stop"
            require(slot == "all" or workers, "Stop or verify Head and API services with the whole node")
            results = []
            if stopping:
                # A retry after an earlier successful group stop must still
                # be able to wait for the last remote detach and stop the Head.
                names = [n for n in names if n in states]
                require(all(states[n] in ("created", "running", "exited", "dead") for n in names),
                        "Ambiguous local container state")
                workers = [n for n in workers if n in states]
                if "head" in names:
                    status = self.execute("head", "status", "all")
                    require(status.get("shutdown") and status.get("paused") and status.get("leases") == [],
                            "Drain and seal the whole pipeline before stopping the Head node")
            running = [n for n in workers if states.get(n) == "running"]
            if not stopping:
                require(len(running) == len(workers), "Local worker missing or not running")
            for name in running:
                labels = self.services[name]["labels"]
                results.append(self.execute(name, "can-stop" if stopping else "worker",
                                            labels[PREFIX+"slot"], labels[PREFIX+"stage"]))
            if stopping and workers:
                if running:
                    self.run("stop", *running)
                self.run("rm", "-f", *workers)
            if "head" in names:
                results.append(self.execute("head", "stop-head" if stopping else "verify", "all"))
                if stopping:
                    remaining = [n for n in names if n not in workers]
                    self.run("stop", *remaining)
                    self.run("rm", "-f", *remaining)
            return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("cascade", "e2e"))
    parser.add_argument("node")
    parser.add_argument("action", choices=ACTIONS)
    parser.add_argument("slot", nargs="?", default="all")
    parser.add_argument("--wav", nargs=2, metavar=("WARMUP", "QUESTION"))
    parser.add_argument("--inventory", type=Path, default=ROOT / "deploy/cluster/cluster.json")
    args = parser.parse_args(argv)
    path = args.inventory.resolve(strict=True)
    require(path.name == "cluster.json" and "$" not in str(path) and set(path.parent.iterdir()) == {path},
            "Put cluster.json in a dedicated directory with no other files")
    mode = "minicpm-o" if args.mode == "e2e" else args.mode
    env = ROOT / ".env.pipeline"
    if not env.exists() and args.action == "config":
        env = ROOT / ".env.pipeline.example"
    project = Project(cfg.read(path), mode, args.node, path.parent, env_file=env)
    require(bool(args.wav) == (args.action == "probe"), "Use --wav WARMUP.wav QUESTION.wav for probe only")
    if args.action == "probe":
        import cluster_probe
        project.verify_context()
        print(json.dumps(cluster_probe.run(project, args.slot, args.wav), sort_keys=True))
        return
    if args.action in ("config", "ps", "logs", "status"):
        result = project.action(args.action, args.slot)
    else:
        path = os.environ.get("OMNI_STAGE_LOCK_FILE") or ROOT / ".omniduplex-stage.lock"
        fd = os.open(path, os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDWR, 0o644)
        with os.fdopen(fd, "r+") as lock:
            require(stat.S_ISREG(os.fstat(fd).st_mode), "Invalid maintenance lock")
            fcntl.flock(lock, fcntl.LOCK_NB | fcntl.LOCK_EX)
            result = project.action(args.action, args.slot)
    if result is not None:
        print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        raise SystemExit("Cluster operation failed. " + (str(exc) if type(exc) is ValueError else type(exc).__name__)) from None
