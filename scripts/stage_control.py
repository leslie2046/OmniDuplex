"""Stage restart primitive: fixed operation, explicit target, no shell.

A restart is not a model readiness guarantee. Head and external-runtime
workers are deliberately excluded until their lifecycle is supported.
"""
import json
import re
import subprocess

PROFILES = {
    "aura": ("asr", "llm", "talker", "code2wav"),
    "cascade_judge_9b": ("asr", "judge", "llm", "talker", "code2wav"),
    "cascade_judge_api": ("asr", "judge", "talker", "code2wav"),
}
DOCKER = ["docker", "--host", "unix:///var/run/docker.sock"]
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
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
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


def restart(project, profile, service, replica, started_at, runner=run):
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
    from datetime import datetime
    try:
        observed = datetime.fromisoformat(target["started"].replace("Z", "+00:00"))
        expected = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    except ValueError:
        raise Rejected("invalid_generation") from None
    if expected.tzinfo is None or not target["id"].startswith(replica) or expected != observed:
        raise Rejected("stale_target")
    # Full immutable ID, not a service name or a mutable container alias.
    # Docker restart does not recreate dependencies or apply new config.
    runner(["restart", "--time", "30", target["id"]], timeout=120)
    return {"state": "restart_returned", "service": service, "replica": replica,
            "readiness_verified": False}
