"""Local, fixed operations run inside a Native container (no model traffic)."""
import json
import os
from pathlib import Path
import sys
import urllib.request

from . import cluster_config as cfg

REPORT = Path("/run/omniduplex-native-cluster.json")


def scheduler_loaded(value):
    from .inference_capacity import process_start
    cfg.require(type(value) is int and str(value) == os.environ["_OD_CLUSTER_LIMIT"],
                "Loaded scheduler disagrees with the placement budget")
    pid = os.getpid()
    REPORT.write_text(json.dumps({
        "pid": pid, "start": process_start(pid), "profile": os.environ["_OD_CLUSTER_PROFILE"],
        "generation": os.environ["_OD_CLUSTER_GENERATION"], "boot": os.environ["_OD_CLUSTER_BOOT"],
        "slot": os.environ["_OD_CLUSTER_SLOT"], "stage": int(os.environ["_OD_CLUSTER_STAGE"]),
        "replica": int(os.environ["_OD_CLUSTER_REPLICA"]),
        "node": os.environ["_OD_CLUSTER_NODE"], "pipeline": os.environ["_OD_CLUSTER_PIPELINE"], "limit": value,
    }))


def query(address, port):
    import msgspec
    import zmq
    with zmq.Context() as ctx, ctx.socket(zmq.DEALER) as sock:
        sock.linger = 0
        sock.connect(f"tcp://{address}:{port}")
        sock.send(msgspec.msgpack.encode({"query": "deployment_id"}))
        cfg.require(sock.poll(4000), "Cannot confirm current Master")
        return msgspec.msgpack.decode(sock.recv())


def worker(mode, slot, stage, *, stopping=False):
    from .inference_capacity import process_start
    data = cfg.read()
    spec = data["pipelines"][mode]
    marker = json.loads(REPORT.read_text())
    cfg.require(marker["slot"] == slot and marker["stage"] == int(stage) and marker["pipeline"] == mode
                and marker["node"] == spec["workers"][slot]["node"]
                and process_start(marker["pid"]) == marker["start"], "No matching live scheduler")
    current = query(data["nodes"][spec["head"]]["address"], spec["master_port"])
    fingerprint = cfg.digest(marker["boot"])
    cfg.require(current["deployment_id"] == marker["generation"]
                and current["cluster_profile"] == marker["profile"]
                and fingerprint in current["cluster_members"], "Worker no longer attached to current generation")
    if stopping:
        cfg.require(fingerprint in current["cluster_sealed"], "Drain and seal this worker on the Head first")
    return {k: marker[k] for k in ("pipeline", "generation", "node", "slot", "stage", "replica", "limit")}


def head(mode, action, slot):
    from .cluster_http import ENDPOINT
    port = int(os.environ["OMNI_PORT"])
    req = urllib.request.Request(f"http://127.0.0.1:{port}{ENDPOINT}/{action}",
                                 data=json.dumps({"pipeline": mode, "slot": slot}).encode(),
                                 headers={"Authorization": "Bearer " + os.environ["OMNI_CLUSTER_ADMIN_KEY"],
                                          "Content-Type": "application/json"})
    class Direct(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None
    client = urllib.request.build_opener(urllib.request.ProxyHandler({}), Direct)
    with client.open(req, timeout=5) as response:
        return json.loads(response.read(1024 * 1024))


def main(argv):
    mode, op, slot, *args = argv
    cfg.require(mode in cfg.UNITS, "Unknown pipeline")
    if op in ("worker", "can-stop"):
        stage, = args
        return worker(mode, slot, stage, stopping=op == "can-stop")
    cfg.require(not args and op in ("status", "verify", "probe", "drain", "resume", "seal", "stop-head"),
                "Unknown cluster operation")
    result = head(mode, "status" if op in ("verify", "stop-head") else op, slot)
    if op == "verify":
        cfg.require(not result["paused"] and all(w["state"] == "ready" for w in result["workers"].values())
                    and all(row["ready"] for row in result["api"].values()),
                    "Workers are not ready, check status and run authenticated probes")
    if op == "stop-head":
        cfg.require(result["paused"] and result["shutdown"] and not result["leases"]
                    and all(not w["replicas"] for w in result["workers"].values())
                    and all(row["ready"] and row["active"] == 0 for row in result["api"].values()),
                    "Wait for all sealed workers to disconnect and API tasks to finish")
    return result


if __name__ == "__main__":
    try:
        print(json.dumps(main(sys.argv[1:]), sort_keys=True))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError) as error:
        raise SystemExit("Native cluster operation refused. Check the current generation, workers and drain state"
                         + (f" ({error})" if type(error) is ValueError else "")) from None
