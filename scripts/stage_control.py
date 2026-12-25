"""Stage restart primitive: fixed operation, explicit target, no shell.

A restart is not a model readiness guarantee. Head and external-runtime
workers without a supported lifecycle are deliberately excluded. The optional
API ASR CPU worker is verified through its actual Head-side Unix socket.
"""
import json
import re
import subprocess
import time
import math
from datetime import datetime, timezone

PROFILES = {
    "aura": ("asr", "llm", "talker", "code2wav"),
    "cascade_judge_9b": ("asr", "judge", "llm", "talker", "code2wav", "asr-api", "llm-api", "tts-api"),
}
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
API_WORKERS = {"asr-api": ("api-asr", "api_asr_worker"),
               "llm-api": ("api-worker", "api_worker"),
               "tts-api": ("api-tts", "api_tts_worker")}
ID = re.compile(r"[0-9a-f]{64}")
FORMAT = ('{"id":{{json .Id}},"project":{{json (index .Config.Labels "com.docker.compose.project")}},'
          '"profile":{{json (index .Config.Labels "io.omniduplex.stage-profile")}},'
          '"service":{{json (index .Config.Labels "com.docker.compose.service")}},'
          '"external":{{json (index .Config.Labels "io.omniduplex.external-runtime")}},'
          '"running":{{json .State.Running}},"started":{{json .State.StartedAt}}}')


class Rejected(Exception):
    """Operation was rejected before a restart was sent."""


def run(args, timeout=5):
    result = subprocess.run([*DOCKER, *args], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT if args[0]=="logs" else subprocess.DEVNULL,
                            timeout=timeout, check=True, text=True)
    if len(result.stdout) > 65536:
        raise Rejected("inventory_too_large")
    return result.stdout


def inventory(project, profile, runner):
    ids = runner(["ps", "-aq", "--no-trunc", "--filter",
                  "label=com.docker.compose.project=" + project]).split()
    if not ids or len(ids) > 64 or len(set(ids)) != len(ids) or any(not ID.fullmatch(i) for i in ids):
        raise Rejected("invalid_inventory")
    rows = [json.loads(line) for line in runner(["inspect", "--format", FORMAT, *ids]).splitlines()]
    if len(rows) != len(ids) or {r["id"] for r in rows} != set(ids):
        raise Rejected("inventory_changed")
    if any(r["project"] != project or r["profile"] != profile for r in rows):
        raise Rejected("profile_mismatch")
    return rows


def restart(project, profile, service, replica, started_at, runner=run, *, wait_seconds=1200, clock=time.monotonic, sleep=time.sleep, on_dispatch=None):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", project):
        raise Rejected("invalid_project")
    if service not in PROFILES.get(profile, ()):
        raise Rejected("unsupported_stage")
    if not re.fullmatch(r"[0-9a-f]{12}", replica) or not isinstance(started_at, str) or not 1 <= len(started_at) <= 64:
        raise Rejected("invalid_target")
    rows = inventory(project, profile, runner)
    heads = [r for r in rows if r["service"] == "head" and r["running"] is True]
    targets = [r for r in rows if r["service"] == service]
    if len(heads) != 1:
        raise Rejected("head_unavailable")
    if len(targets) != 1:
        raise Rejected("ambiguous_replica")
    target = targets[0]
    if target["external"] == "1" or not target["running"]:
        raise Rejected("unsupported_runtime")
    try:
        observed = datetime.fromisoformat(target["started"].replace("Z", "+00:00"))
        expected = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    except ValueError:
        raise Rejected("invalid_generation") from None
    if expected.tzinfo is None or not target["id"].startswith(replica) or expected != observed:
        raise Rejected("stale_target")
    head = heads[0]
    if service in API_WORKERS:
        if not api_worker_ready(service, head["id"], target["id"], runner):
            raise Rejected("baseline_readiness_unavailable")
    else:
        before = readiness(head["id"], profile, service, runner)
        if before is None or before["routable"] != 1 or before["attached"] != 1:
            raise Rejected("baseline_readiness_unavailable")
    # Full immutable ID, not a service name or a mutable container alias.
    # Docker restart does not recreate dependencies or apply new config.
    if on_dispatch is not None:
        on_dispatch(head, target)
    runner(["restart", "--time", "30", target["id"]], timeout=120)
    return verify_restart(project, profile, service, head, target, runner,
                          wait_seconds, clock, sleep)


READINESS_CODE = """import http.client, os
c=http.client.HTTPConnection("127.0.0.1",int(os.environ.get("OMNI_PORT","8090")),timeout=2)
try:
    c.request("GET","/internal/omniduplex/stage-readiness")
    r=c.getresponse()
    if r.status!=200: raise SystemExit(1)
    raw=r.read(8193)
    if len(raw)>8192: raise SystemExit(1)
    print(raw.decode("utf-8"))
finally:
    c.close()
"""

STAGES = {
    "aura": ("asr","llm","talker","code2wav"),
    "cascade_judge_9b": ("asr","judge","llm","talker","code2wav"),
}


def readiness(head, profile, service, runner):
    try:
        # Cascade can include a Head-local API TTS bridge (stage 5). The
        # immutable Head container's deployment labels, not the response length,
        # define the expected topology. It is never a standalone restart target.
        if service not in STAGES[profile]:
            return None
        expected_modes = ["coordinator"] * len(STAGES[profile])
        if profile == "cascade_judge_9b":
            api_tts = runner(["inspect", "--format",
                '{{index .Config.Labels "io.omniduplex.api-tts"}}', head]).strip()
            if api_tts == "1":
                topology = runner(["inspect", "--format",
                    '{{index .Config.Labels "io.omniduplex.api-tts-topology"}}', head]).strip()
                if topology != "shared":
                    return None
                expected_modes.append("local")
            elif api_tts not in ("0", "", "<no value>"):
                return None
        data=json.loads(runner(["exec",head,"python","-c",READINESS_CODE]))
        age=datetime.now(timezone.utc).timestamp()-data["sampled_at"]
        if (data["version"]!=1 or not math.isfinite(age) or not -5<=age<=15
                or data["warmup_pending"] is not False):
            return None
        stages=data["stages"]
        if len(stages)!=len(expected_modes):
            return None
        for i,row in enumerate(stages):
            if (type(row["stage_id"]) is not int or row["stage_id"]!=i or row["mode"] != expected_modes[i]
                    or type(row["attached"]) is not int or type(row["routable"]) is not int
                    or not 0<=row["routable"]<=row["attached"]<=64):
                return None
        return stages[STAGES[profile].index(service)]
    except (OSError,subprocess.SubprocessError,ValueError,TypeError,KeyError,IndexError,Rejected):
        return None


def api_worker_ready(service, head, worker, runner):
    # Each CPU worker is independent of the Head-local Stage bridges.
    # Use only its actual deployment label, container health and its Head-side
    # socket/HTTP probe (no provider credentials or external vendor requests).
    try:
        label, module = API_WORKERS[service]
        enabled = runner(["inspect", "--format",
            '{{index .Config.Labels "io.omniduplex.' + label + '"}}', head]).strip()
        health = runner(["inspect", "--format", "{{.State.Health.Status}}", worker]).strip()
        if enabled != "1" or health != "healthy":
            return False
        if service == "tts-api":
            topology = runner(["inspect", "--format",
                '{{index .Config.Labels "io.omniduplex.api-tts-topology"}}', head]).strip()
            if topology != "shared":
                return False
        runner(["exec", head, "python", "-m", "omniduplex_native." + module, "--check"])
        return True
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, Rejected):
        return False


def verify_restart(project, profile, service, head, target, runner, wait_seconds, clock, sleep):
    deadline=clock()+wait_seconds
    generation=None
    event = None if service in API_WORKERS else re.compile(r"\[MembershipController\] attached remote replica stage="+str(STAGES[profile].index(service))+r" replica=[0-9]+ addr=")
    # Service-level observation, not an identity proof of a native replica.
    while clock()<deadline:
        try:
            rows=inventory(project,profile,runner)
            current_heads=[r for r in rows if r["service"]=="head"]
            targets=[r for r in rows if r["service"]==service]
            if (len(current_heads)!=1 or current_heads[0]["id"]!=head["id"]
                    or current_heads[0]["started"]!=head["started"] or not current_heads[0]["running"]):
                return {"state":"unknown","code":"head_generation_changed"}
            if len(targets)!=1 or targets[0]["id"]!=target["id"]:
                return {"state":"unknown","code":"target_generation_changed"}
            current=targets[0]
            if not current["running"]:
                return {"state":"unknown","code":"worker_not_running"}
            if current["started"]!=target["started"]:
                if generation is not None and generation!=current["started"]:
                    return {"state":"unknown","code":"target_generation_changed"}
                generation=current["started"]
                if service in API_WORKERS:
                    if api_worker_ready(service, head["id"], current["id"], runner):
                        return {"state":"service_routable","code":None,"readiness_verified":True}
                else:
                    logs=runner(["logs","--since",generation,"--tail","2000",head["id"]])
                    observed=readiness(head["id"],profile,service,runner)
                    if event.search(logs) and observed and observed["attached"]==observed["routable"]==1:
                        return {"state":"service_routable","code":None,"readiness_verified":True}
        except (OSError,subprocess.SubprocessError,ValueError,TypeError,KeyError,Rejected):
            pass
        sleep(2)
    return {"state":"unknown","code":"readiness_timeout","readiness_verified":False}


# No follow, no arbitrary flags, no shell, no environment inspection.
# Logs may contain user data or secrets. Suppress entire matching lines rather
# than promising comprehensive redaction. Only trusted admins may read them.
LOG_BYTES = 32768
SENSITIVE = re.compile(r"(?i)(authorization|bearer\\s|api[_-]?key|password|passwd|secret|token|credential|cookie|https?://|wss?://|transcript|prompt|conversation|session[._ ]update|tool[._ ]call|input[._ ]audio|output[._ ]audio)")
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def read_log_bytes(cid, lines):
    import selectors
    # Bound memory before decoding. A single Docker log line can be huge.
    with subprocess.Popen([*DOCKER,"logs","--timestamps","--tail",str(lines),cid],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        data=bytearray()
        deadline=time.monotonic()+4
        try:
            with selectors.DefaultSelector() as sel:
                sel.register(proc.stdout,selectors.EVENT_READ)
                while len(data)<=LOG_BYTES:
                    remaining=deadline-time.monotonic()
                    if remaining<=0 or not sel.select(remaining):
                        raise Rejected("logs_unavailable")
                    chunk=__import__("os").read(proc.stdout.fileno(),min(4096,LOG_BYTES+1-len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
            truncated=len(data)>LOG_BYTES
            if truncated:
                proc.kill()
                proc.wait(timeout=1)
                # Do not expose an incomplete line that bypasses redaction.
                data=data[:LOG_BYTES].rsplit(b"\n",1)[0] if b"\n" in data[:LOG_BYTES] else b""
            elif proc.wait(timeout=max(.1,deadline-time.monotonic()))!=0:
                raise Rejected("logs_unavailable")
            return data.decode("utf-8",errors="replace"),truncated
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def log_preview(project,profile,service,replica,lines=100,runner=run,reader=read_log_bytes):
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}",project):
        raise Rejected("invalid_project")
    if service not in ("head",*STAGES.get(profile,())) and not (profile == "cascade_judge_9b" and service == "asr-api"):
        raise Rejected("unsupported_stage")
    if not re.fullmatch(r"[0-9a-f]{12}",replica) or type(lines) is not int or lines not in (50,100,200):
        raise Rejected("invalid_target")
    rows=inventory(project,profile,runner)
    matches=[r for r in rows if r["service"]==service and r["id"].startswith(replica) and r["external"]!="1"]
    if len(matches)!=1:
        raise Rejected("stale_target")
    raw,truncated=reader(matches[0]["id"],lines)
    cleaned=[]
    for line in raw.splitlines():
        line=ANSI.sub("",line)
        line="".join(ch for ch in line if ch.isprintable() or ch=="\t")
        cleaned.append("[redacted sensitive line]" if SENSITIVE.search(line) else line[:2048])
        truncated=truncated or len(line)>2048
    return {"version":1,"service":service,"replica":replica,"lines":cleaned[-lines:],
            "truncated":truncated,"sampled_at":datetime.now(timezone.utc).isoformat()}
