"""Bounded Head HTTP startup gate for Native CLI verification (read only)."""
import argparse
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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project")
    parser.add_argument("generation")
    args = parser.parse_args()
    try:
        wait_head(args.project, args.generation)
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")
    print("Native Head HTTP endpoint ready.")
