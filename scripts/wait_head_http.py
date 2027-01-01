"""Bounded Head HTTP startup gate for Native CLI verification (read only)."""
import argparse
import json
import sys
import subprocess
import time

HEALTH_CODE = """import http.client, os
c = http.client.HTTPConnection("127.0.0.1", int(os.environ["OMNI_PORT"]), timeout=2)
try:
    c.request("GET", "/health")
    status = c.getresponse().status
except (ConnectionRefusedError, ConnectionResetError, TimeoutError):
    raise SystemExit(75)
finally:
    c.close()
raise SystemExit(0 if status == 200 else 75 if status == 503 else 1)
"""
STAGE_CODE = """import http.client, os, sys
c = http.client.HTTPConnection("127.0.0.1", int(os.environ["OMNI_PORT"]), timeout=3)
try:
    c.request("GET", "/internal/omniduplex/stage-readiness")
    response = c.getresponse()
    if response.status != 200:
        raise SystemExit(75 if response.status == 503 else 1)
    body = response.read(8193)
    if len(body) > 8192:
        raise SystemExit(1)
    sys.stdout.buffer.write(body)
except (ConnectionRefusedError, ConnectionResetError, TimeoutError):
    raise SystemExit(75)
finally:
    c.close()
"""
WAIT_SECONDS = 120


def wait_head(project, generation, *, runner=subprocess.run, clock=time.monotonic,
              sleep=time.sleep, wait_seconds=WAIT_SECONDS):
    """Do not retry an upgrade, model attach, or a deterministic verify error."""
    parts = generation.split()
    if len(parts) != 3 or parts[2] != "true":
        raise ValueError("Native Head is not running.")
    head = parts[0]
    deadline = clock() + wait_seconds

    def call(*args):
        remaining = deadline - clock()
        if remaining <= 0:
            raise TimeoutError
        return runner(["docker", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.DEVNULL, text=True, timeout=min(5, remaining), check=False)

    def check_generation():
        selected = call("ps", "-q", "--no-trunc",
                        "--filter", "label=com.docker.compose.project=" + project,
                        "--filter", "label=com.docker.compose.service=head")
        state = call("inspect", "--format", "{{.Id}} {{.State.StartedAt}} {{.State.Running}}", head)
        if (selected.returncode or state.returncode or selected.stdout.split() != [head]
                or state.stdout.strip() != generation):
            raise ValueError("Native Head generation changed or stopped during verification.")

    try:
        while clock() < deadline:
            check_generation()
            probe = call("exec", head, "python", "-c", HEALTH_CODE)
            check_generation()
            if probe.returncode == 0:
                return
            if probe.returncode != 75:
                raise ValueError("Native Head HTTP health probe failed (non-transient error).")
            sleep(min(2, max(0, deadline - clock())))
    except subprocess.TimeoutExpired:
        raise ValueError("Docker command timed out while waiting for Native Head HTTP readiness.") from None
    except TimeoutError:
        raise ValueError("Native Head HTTP readiness deadline exceeded.") from None
    raise ValueError("Native Head HTTP readiness deadline exceeded.")


def stage_state(raw, expected, *, now):
    """Return a bounded temporary-state reason or None; reject invalid topology."""
    try:
        if len(raw.encode("utf-8")) > 8192:
            raise ValueError
        d = json.loads(raw)
    except (ValueError, TypeError, UnicodeError):
        raise ValueError("Invalid Native Head Stage readiness JSON.") from None
    if (not isinstance(d, dict) or type(d.get("version")) is not int or d["version"] != 1
            or type(d.get("warmup_pending")) is not bool):
        raise ValueError("Invalid Native Head Stage readiness contract (expected version 1).")
    stages = d.get("stages")
    if not isinstance(stages, list) or len(stages) != expected:
        actual = str(len(stages)) if isinstance(stages, list) else "invalid"
        raise ValueError(f"Native Stage topology mismatch: expected {expected}, observed {actual}.")
    waiting = []
    # All checks must pass together on the same snapshot, not individually on
    # different instants. Never relax the stage ID, mode or count invariants.
    for i, stage in enumerate(stages):
        mode = "local" if i == 5 else "coordinator"
        if not isinstance(stage, dict) or type(stage.get("stage_id")) is not int or stage["stage_id"] != i:
            raise ValueError(f"Native Stage topology mismatch: expected Stage {i} at index {i}.")
        actual = stage.get("mode")
        if actual != mode:
            label = actual if actual in ("local", "coordinator") else "invalid"
            raise ValueError(f"Native Stage {i} mode mismatch: expected {mode}, observed {label}.")
        attached, routable = stage.get("attached"), stage.get("routable")
        if (type(attached) is not int or type(routable) is not int
                or not 0 <= routable <= attached <= 64):
            raise ValueError(f"Native Stage {i} invalid replica counts (expected 0 <= routable <= attached <= 64).")
        if routable == 0:
            waiting.append(f"Stage {i} ({mode}, attached={attached}, routable=0)")
    sampled = d.get("sampled_at")
    if type(sampled) not in (float, int) or not -1e12 <= sampled <= 1e12 or now-sampled < -5:
        raise ValueError("Native Head Stage readiness clock/sample is invalid.")
    if now-sampled > 15:
        waiting.insert(0, "stale readiness snapshot")
    if d["warmup_pending"]:
        waiting.insert(0, "warmup pending")
    return "; ".join(waiting) or None


def wait_stage_readiness(project, generation, expected, *, runner=subprocess.run,
                         clock=time.monotonic, wall=time.time, sleep=time.sleep,
                         wait_seconds=WAIT_SECONDS, report=lambda _: None):
    """Read-only, same Head generation; only transient readiness may be retried."""
    parts = generation.split()
    if len(parts) != 3 or parts[2] != "true":
        raise ValueError("Native Head is not running.")
    if expected not in (5, 6):
        raise ValueError("Unsupported Native Stage topology.")
    head = parts[0]
    deadline = clock() + wait_seconds
    last = None

    def call(*args):
        remaining = deadline - clock()
        if remaining <= 0:
            raise TimeoutError
        return runner(["docker", *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                      stderr=subprocess.DEVNULL, text=True, timeout=min(5, remaining), check=False)

    def check_generation():
        selected = call("ps", "-q", "--no-trunc",
                        "--filter", "label=com.docker.compose.project=" + project,
                        "--filter", "label=com.docker.compose.service=head")
        state = call("inspect", "--format", "{{.Id}} {{.State.StartedAt}} {{.State.Running}}", head)
        if (selected.returncode or state.returncode or selected.stdout.split() != [head]
                or state.stdout.strip() != generation):
            raise ValueError("Native Head generation changed or stopped during Stage readiness verification.")

    try:
        while clock() < deadline:
            check_generation()
            probe = call("exec", head, "python", "-c", STAGE_CODE)
            check_generation()
            if probe.returncode == 75:
                reason = "Stage readiness endpoint temporarily unavailable"
            elif probe.returncode == 0:
                reason = stage_state(probe.stdout, expected, now=wall())
            else:
                raise ValueError("Native Head Stage readiness probe failed (non-transient error).")
            if reason is None:
                return
            if reason != last:
                report("Waiting for Native Stage readiness: " + reason)
                last = reason
            sleep(min(2, max(0, deadline-clock())))
    except subprocess.TimeoutExpired:
        raise ValueError("Docker command timed out during Native Stage readiness verification.") from None
    except TimeoutError:
        pass
    raise ValueError("Native Stage readiness deadline exceeded: " + (last or "no complete snapshot.") + ".")



if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("generation")
    parser.add_argument("--stages", type=int, choices=(5, 6))
    parser.add_argument("--wait-seconds", type=int, default=WAIT_SECONDS)
    args = parser.parse_args()
    try:
        if args.stages:
            wait_stage_readiness(args.project, args.generation, args.stages, wait_seconds=args.wait_seconds,
                                 report=lambda msg: print(msg, file=sys.stderr))
        else:
            wait_head(args.project, args.generation)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print("Native Stage topology ready and all stages routable." if args.stages else "Native Head HTTP endpoint ready.")
