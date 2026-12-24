#!/usr/bin/env python3
"""Private, read-only inference host sampler; Python standard library only.

HTTP requests never execute commands. A background sampler publishes bounded,
sanitized snapshots of one explicitly selected local Compose project.
"""
import argparse
import csv
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import hashlib
import math
from pathlib import Path
import re
import secrets
import subprocess
import threading
import time

PROFILES = {
    "e2e": ("omni",),
    "cascade_judge_9b": ("head", "asr", "judge", "llm", "talker", "code2wav"),
    "aura": ("head", "asr", "llm", "talker", "code2wav"),
}
API_WORKER_FIELDS = {"llm-api": "api_llm_worker", "asr-api": "api_asr_worker", "tts-api": "api_tts_worker"}
STATES = {"created", "running", "paused", "restarting", "removing", "exited", "dead"}
HEALTH = {"healthy", "unhealthy", "starting"}
ENDPOINT = "/v1/monitor/snapshot"
# Console rejects larger snapshots before JSON validation.
MAX_COMPAT_SNAPSHOT_BYTES = 64 * 1024
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
# Docker's inspect formatter uses strict map lookup: containers without a
# healthcheck omit State.Health entirely. Use index for optional fields.
INSPECT = ('{"id":{{json .Id}},"project":{{json (index .Config.Labels "com.docker.compose.project")}},'
           '"service":{{json (index .Config.Labels "com.docker.compose.service")}},'
           '"profile":{{json (index .Config.Labels "io.omniduplex.stage-profile")}},'
           '"state":{{json .State.Status}},"health":{{with index .State "Health"}}{{json (index . "Status")}}{{else}}null{{end}},'
           '"restarts":{{json .RestartCount}},"started_at":{{json .State.StartedAt}}}')
GPU_QUERY = "index,uuid,name,memory.total,memory.used,utilization.gpu,temperature.gpu,power.draw"


def run(args):
    result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            check=True, timeout=4)
    if len(result.stdout) > 128 * 1024:
        raise ValueError("Oversized monitor sample")
    return result.stdout


def sample_stages(project, profile, runner=run):
    expected = PROFILES[profile]
    grouped = {stage: [] for stage in expected}
    if profile == "cascade_judge_9b":
        grouped.update({worker: [] for worker in API_WORKER_FIELDS})
    try:
        ids = runner([*DOCKER, "ps", "-aq", "--no-trunc", "--filter",
                      "label=com.docker.compose.project=" + project]).split()
        if len(ids) > 64 or len(set(ids)) != len(ids) or any(not re.fullmatch(r"[0-9a-f]{64}", i) for i in ids):
            raise ValueError("Invalid container list")
        if ids:
            rows = [json.loads(line) for line in runner([*DOCKER, "inspect", "--format", INSPECT, *ids]).splitlines()]
            if len(rows) != len(ids) or {r["id"] for r in rows} != set(ids):
                raise ValueError("Container inventory changed")
            for row in rows:
                if row["project"] != project or row["profile"] != profile:
                    return "profile_mismatch", []
                if row["service"] not in grouped:
                    continue
                if (row["state"] not in STATES or row["health"] not in HEALTH | {None}
                        or type(row["restarts"]) is not int or not 0 <= row["restarts"] <= 2147483647):
                    raise ValueError("Invalid Docker state")
                started = None
                if not row["started_at"].startswith("0001-"):
                    started = datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))
                    if started.tzinfo is None:
                        raise ValueError("Invalid start time")
                    started = started.astimezone(timezone.utc).isoformat()
                grouped[row["service"]].append({"id":row["id"][:12], "state":row["state"],
                    "health":row["health"], "restarts":row["restarts"], "started_at":started})
        names = (*expected, *(name for name in API_WORKER_FIELDS if grouped.get(name)))
        return "ok", [{"service":name, "replicas":sorted(grouped[name], key=lambda r:r["id"])} for name in names]
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        return "unavailable", []


def number(text, low, high, *, integer=True):
    text = text.strip()
    if text in {"N/A", "[N/A]", "[Not Supported]", "Not Supported", ""}:
        return None
    value = int(text) if integer else float(text)
    if not math.isfinite(value) or not low <= value <= high:
        raise ValueError("Invalid GPU value")
    return value


def sample_gpus(runner=run):
    try:
        raw = runner(["nvidia-smi", "--query-gpu=" + GPU_QUERY, "--format=csv,noheader,nounits"])
        rows = []
        for fields in csv.reader(raw.splitlines(), skipinitialspace=True):
            if len(fields) != 8:
                raise ValueError("Invalid GPU row")
            index, uuid, name, total, used, util, temp, power = fields
            uuid = uuid.strip().lower()
            device_ref = (hashlib.sha256(('omniduplex-gpu-v1:' + uuid).encode()).hexdigest()
                          if re.fullmatch(r'gpu-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', uuid) else None)
            index = number(index, 0, 255)
            if index is None or not name.strip().isprintable() or not 1 <= len(name.strip()) <= 120:
                raise ValueError("Invalid GPU identity")
            rows.append({"index":index, "name":name.strip(), "device_ref":device_ref,
                "memory_total_mib":number(total, 1, 16777216), "memory_used_mib":number(used, 0, 16777216),
                "utilization_percent":number(util, 0, 100), "temperature_c":number(temp, -40, 200),
                "power_w":number(power, 0, 10000, integer=False)})
        refs = [row["device_ref"] for row in rows if row["device_ref"] is not None]
        if len(rows) > 64 or len({row["index"] for row in rows}) != len(rows) or len(set(refs)) != len(refs):
            raise ValueError("Invalid GPU inventory")
        return "ok", sorted(rows, key=lambda row:row["index"])
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, OverflowError):
        return "unavailable", []


HEAD_READINESS_CODE = """import http.client, os
port = int(os.environ.get("OMNI_PORT", "8090"))
conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
try:
    conn.request("GET", "/internal/omniduplex/stage-readiness?local_models=1")
    response = conn.getresponse()
    if response.status != 200:
        raise SystemExit(1)
    data = response.read(8193)
    if len(data) > 8192:
        raise SystemExit(1)
    print(data.decode("utf-8"))
finally:
    conn.close()
"""


def sample_readiness(profile, stages, runner=run):
    # Use the actual selected Head container (not an arbitrary host port).
    # No shell, user-supplied command or Docker environment is returned.
    heads = next((s["replicas"] for s in stages if s["service"] == "head"), [])
    if len(heads) != 1 or heads[0]["state"] != "running":
        return None
    head = heads[0]["id"]
    if not re.fullmatch(r"[0-9a-f]{12}", head):
        return None
    try:
        raw = runner([*DOCKER, "exec", head, "python", "-c", HEAD_READINESS_CODE])
        if len(raw) > 8192:
            return None
        data = json.loads(raw)
        if set(data) - {"local_models"} != {"version", "sampled_at", "warmup_pending", "stages"}:
            return None
        stamp = data["sampled_at"]
        if (type(data["version"]) is not int or data["version"] != 1
                or type(stamp) not in (int, float) or not math.isfinite(stamp)
                or not -5 <= datetime.now(timezone.utc).timestamp() - stamp <= 15
                or type(data["warmup_pending"]) is not bool):
            return None
        names = data.get("local_models")
        if (not isinstance(names, dict) or set(names) - {"asr","judge","llm","tts","codec"}
                or any(not isinstance(n,str) or len(n)>120
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*(?:/[A-Za-z0-9][A-Za-z0-9_.-]*)?",n)
                    or any(p.lower().startswith(("od_sk_","sk-")) for p in n.split("/")) for n in names.values())):
            data.pop("local_models", None)
        stages = data["stages"]
        count = len(PROFILES[profile]) - 1
        lengths = (count, count + 1) if profile == "cascade_judge_9b" else (count,)
        if not isinstance(stages, list) or len(stages) not in lengths:
            return None
        for sid, row in enumerate(stages):
            mode = "coordinator" if sid < count else "local"
            if (set(row) != {"stage_id", "mode", "attached", "routable"}
                    or type(row["stage_id"]) is not int or row["stage_id"] != sid
                    or row["mode"] != mode
                    or type(row["attached"]) is not int or type(row["routable"]) is not int
                    or not 0 <= row["routable"] <= row["attached"] <= 64):
                return None
        # Cascade's optional tail is the Head-side API TTS adapter. Keep the
        # GPU stage snapshot aligned with the Docker and memory inventory.
        return {**data, "stages": stages[:count]}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, OverflowError):
        return None


def process_identity(pid):
    # /proc starttime (kernel ticks) protects against PID reuse between samples.
    raw = Path(f"/proc/{pid}/stat").read_text()
    return int(raw[raw.rindex(")") + 2:].split()[19])


def sample_stage_memory(stages, gpus, runner=run, identity=process_identity):
    """Attribute only observed NVIDIA compute allocations, never infer residuals.

    Double-check process identity and Docker membership across the GPU query.
    Any ambiguous or inaccessible membership invalidates the optional sample.
    """
    started = time.monotonic()
    stamp = datetime.now(timezone.utc).timestamp()
    devices = {g["device_ref"]: g["index"] for g in gpus if g.get("device_ref")}
    if not devices or len(devices) != len(gpus):
        return None
    containers = [(s["service"], r["id"]) for s in stages for r in s["replicas"]
                  if r["state"] == "running"]
    if len(containers) > 16:
        return None

    def inventory():
        owners = {}
        for service, cid in containers:
            if time.monotonic() - started > 10 or not re.fullmatch(r"[0-9a-f]{12}", cid):
                raise ValueError("Invalid or slow container inventory")
            lines = runner([*DOCKER, "top", cid, "-eo", "pid"]).splitlines()
            if not lines or lines[0].strip() != "PID" or len(lines) > 4097:
                raise ValueError("Invalid PID inventory")
            for line in lines[1:]:
                pid = int(line.strip())
                if pid <= 0 or pid in owners:
                    raise ValueError("Ambiguous process membership")
                owners[pid] = (service, cid, identity(pid))
        return owners

    try:
        before = inventory()
        raw = runner(["nvidia-smi", "--query-compute-apps=gpu_uuid,pid,used_gpu_memory",
                      "--format=csv,noheader,nounits"])
        observed = {}
        for fields in csv.reader(raw.splitlines(), skipinitialspace=True):
            if len(fields) != 3 or len(observed) >= 4096:
                raise ValueError("Invalid compute inventory")
            uuid, pid, used = fields
            uuid = uuid.strip().lower()
            ref = hashlib.sha256(("omniduplex-gpu-v1:" + uuid).encode()).hexdigest()
            pid = int(pid)
            if ref not in devices or pid <= 0 or (ref, pid) in observed:
                raise ValueError("Unknown GPU or duplicate process")
            observed[ref, pid] = number(used, 0, 16777216)
        after = inventory()
        if time.monotonic() - started > 15:
            return None
        totals = {}
        unattributed = {}
        for (ref, pid), used in observed.items():
            owner = before.get(pid)
            # A changed process or membership must not be assigned to a Stage.
            if owner is None or owner != after.get(pid):
                key = ref
                group = unattributed
            else:
                key = (owner[0], ref)
                group = totals
            item = group.setdefault(key, [0, 0, 0])
            item[0] += 1
            if used is None:
                item[2] += 1
            else:
                item[1] += used
        def row(ref, values):
            count, known, unknown = values
            return {"gpu_index": devices[ref], "processes": count,
                    "known_memory_mib": known, "unknown_processes": unknown}
        if len(totals) > 256:
            return None
        return {"sampled_at": stamp,
                "stages": [{"service": service, **row(ref, values)}
                           for (service, ref), values in sorted(totals.items())],
                "unattributed": [row(ref, values) for ref, values in sorted(unattributed.items())]}
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, IndexError, OverflowError):
        return None


def collect(project, profile, runner=run, *, readiness=False, stage_memory=False):
    sampled_at = datetime.now(timezone.utc).isoformat()
    docker_status, stages = sample_stages(project, profile, runner)
    workers = {API_WORKER_FIELDS[s["service"]]: s["replicas"] for s in stages
               if s["service"] in API_WORKER_FIELDS}
    stages = [s for s in stages if s["service"] not in API_WORKER_FIELDS]
    gpu_status, gpus = sample_gpus(runner)
    result = {"version":1, "profile":profile, "sampled_at":sampled_at,
              "docker_status":docker_status, "gpu_status":gpu_status, "stages":stages, "gpus":gpus, **workers}
    if readiness and profile != "e2e" and docker_status == "ok":
        observed = sample_readiness(profile, stages, runner)
        if observed is not None:
            result["native_readiness"] = observed
    if stage_memory and docker_status == "ok" and gpu_status == "ok":
        memory = sample_stage_memory(stages, gpus, runner)
        if memory is not None:
            result["stage_memory"] = memory
    return result


class Sampler:
    def __init__(self, project, profile, interval, readiness=False, stage_memory=False):
        self.project, self.profile, self.interval = project, profile, interval
        self.readiness = readiness
        self.stage_memory = stage_memory
        self.payload = None
        self.stop = threading.Event()

    def loop(self):
        while not self.stop.is_set():
            self.payload = json.dumps(collect(self.project, self.profile, readiness=self.readiness, stage_memory=self.stage_memory),
                                      allow_nan=False, separators=(",", ":")).encode()
            self.stop.wait(self.interval)


def handler_for(sampler, token):
    expected = ("Bearer " + token).encode("ascii")

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(3)
            super().setup()

        def log_message(self, *_):
            # Never log paths, headers or authorization credentials.
            pass

        def do_GET(self):
            if self.path not in (ENDPOINT, ENDPOINT + "?local_models=1"):
                self.send_error(404)
                return
            headers = self.headers.get_all("Authorization") or []
            if len(headers) != 1 or not secrets.compare_digest(headers[0].encode("utf-8"), expected):
                self.send_error(401)
                return
            data = sampler.payload
            if data is None:
                self.send_error(503)
                return
            if self.path == ENDPOINT and len(data) <= MAX_COMPAT_SNAPSHOT_BYTES:
                # Old Console snapshots are strict; only new clients opt in.
                # Keep invalid payloads intact so the Console can report them
                # as invalid, rather than losing the HTTP response altogether.
                try:
                    snapshot = json.loads(data)
                except (ValueError, RecursionError):
                    snapshot = None
                native = snapshot.get("native_readiness") if isinstance(snapshot, dict) else None
                if isinstance(native, dict) and "local_models" in native:
                    native.pop("local_models")
                    data = json.dumps(snapshot, separators=(",", ":")).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=PROFILES, required=True)
    parser.add_argument("--project", default="omniduplex-stages")
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8187)
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--native-readiness", action="store_true", help="Read the selected Head internal membership endpoint")
    parser.add_argument("--stage-memory", action="store_true", help="Attribute NVIDIA compute memory to selected Stage containers")
    parser.add_argument("--once", action="store_true", help="Print a local snapshot and exit")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", args.project):
        parser.error("Invalid Compose project name")
    if not 5 <= args.interval <= 60 or not 1 <= args.port <= 65535:
        parser.error("Invalid interval or port")
    if args.once:
        print(json.dumps(collect(args.project, args.profile, readiness=args.native_readiness, stage_memory=args.stage_memory), indent=2, ensure_ascii=False))
        return
    if not args.token_file or args.token_file.stat().st_mode & 0o077:
        parser.error("A private --token-file (mode 0600 or 0400) is required")
    token = args.token_file.read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", token):
        parser.error("Use a random ASCII token of 32-128 characters")
    sampler = Sampler(args.project, args.profile, args.interval, args.native_readiness, args.stage_memory)
    with HTTPServer((args.bind, args.port), handler_for(sampler, token)) as server:
        thread = threading.Thread(target=sampler.loop, daemon=True)
        thread.start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            sampler.stop.set()
            thread.join(timeout=35)


if __name__ == "__main__":
    main()
