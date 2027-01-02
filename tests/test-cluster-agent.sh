#!/bin/sh
# Run the real host agent in isolation. Deliberately no Docker socket,
# host PID namespace or GPU access. Only temporary, in-container tokens.
set -eu
cd "$(dirname "$0")/.."
image=$(docker image inspect --format '{{.Id}}' "${1:?Pass a built Node Agent image}")
id=$(docker run -d --network none --cap-drop ALL --security-opt no-new-privileges \
    --read-only --tmpfs /state:mode=0700 \
    -v "$PWD/deploy/native/node-agent-cluster.example.yaml:/etc/omniduplex/node-agent.yaml:ro" "$image")
trap 'docker rm -f -v "$id" >/dev/null' EXIT
trap 'exit 1' HUP INT TERM
docker exec -i "$id" python - <<'PY'
import json
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import node_agent

cascade, mini = "od-voice-cascade", "od-voice-minicpm-o"
snapshot, health = "monitor/snapshot", "control/health"


def call(project, path, credential, expected=200, data=None):
    req = Request(f"http://127.0.0.1:8187/projects/{project}/v1/{path}", data=data,
                  headers={"Authorization": "Bearer " + credential, "Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=2) as response:
            assert response.status == expected
            return json.load(response)
    except HTTPError as exc:
        if exc.code != expected:
            raise


for _ in range(60):
    try:
        rows = []
        for project in (cascade, mini):
            monitor = node_agent.credential(node_agent.ROOT, project, "monitor")
            rows.append(call(project, snapshot, monitor))
        break
    except OSError:
        time.sleep(.2)
else:
    raise TimeoutError("Agent did not serve both projects")

assert [r["pipeline"] for r in rows] == ["cascade", "minicpm-o"]
assert rows[0]["host_ref"] and rows[0]["host_ref"] == rows[1]["host_ref"]
for row in rows:
    assert row["docker_status"] == "unknown" and row["gpu_status"] == "unavailable"
    assert row["placements"] == [] and row["node"] == "b"

read = node_agent.credential(node_agent.ROOT, cascade, "monitor")
control = node_agent.credential(node_agent.ROOT, cascade, "control")
call(mini, snapshot, read, 401)
call(cascade, health, read, 401)
call(cascade, snapshot, control, 401)
assert call(cascade, health, control)["cluster_stop"]
call(cascade, "control/cluster/stop", control, 409,
     json.dumps({"slot": "ear", "target": "0"*64, "generation": "1"*32}).encode())
print("PASS two projects, one host, scoped credentials, unknown state, stop refused")
PY
docker exec "$id" python /srv/control/node_agent.py health
