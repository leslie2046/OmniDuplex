"""Remote Cascade ASR and LLM Workers. WireGuard authenticates the two hosts.

Native Master, coordinator and engine sockets stay on the Head. Only the
registration socket has the placement checks below, so an isolated tunnel
and firewall are required even when the registration checks pass.
"""
import hashlib
from ipaddress import IPv4Address, IPv4Network
import json
import os
from pathlib import Path
import subprocess
import sys


PRIVATE = tuple(map(IPv4Network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")))
REPORT = Path("/run/omniduplex-remote-stage.json")


def addresses():
    head, worker = (os.environ[key] for key in ("OMNI_NATIVE_HEAD_IP", "OMNI_NATIVE_WORKER_IP"))
    for value in (head, worker):
        address = IPv4Address(value)
        if not any(address in network for network in PRIVATE):
            raise ValueError("Remote stage placement requires private IPv4 addresses")
    if head == worker or os.environ["OMNI_NATIVE_ROLE"] not in ("head", "worker"):
        raise ValueError("Remote stage placement requires two distinct hosts")
    return head, worker


def check_network():
    head, worker = addresses()
    local, peer = (head, worker) if os.environ["OMNI_NATIVE_ROLE"] == "head" else (worker, head)
    route, = json.loads(subprocess.check_output(["ip", "-j", "route", "get", peer]))
    link, = json.loads(subprocess.check_output(["ip", "-j", "-d", "link", "show", "dev", route["dev"]]))
    if (route.get("prefsrc") != local or link.get("linkinfo", {}).get("info_kind") != "wireguard"
            or "UP" not in link.get("flags", [])):
        raise ValueError("Remote stage placement requires a WireGuard route from the configured local IP to its peer")


STAGE_IDS = {"asr": 0, "llm": 2}


def placement():
    selected = os.environ["OMNI_REMOTE_STAGES"]
    if selected not in ("asr", "llm", "asr,llm"):
        raise ValueError("OMNI_REMOTE_STAGES must be asr, llm or asr,llm")
    return {name: STAGE_IDS[name] for name in selected.split(",")}


def configure(argv):
    head, worker = addresses()
    stage = argv[argv.index("--stage-id") + 1]
    remote = os.environ["OMNI_NATIVE_ROLE"] == "worker"
    selected = {str(sid) for sid in placement().values()}
    if (stage in selected) != remote or ("--headless" in argv) != (stage != "none"):
        raise ValueError("Native Stage assigned to the other host")
    argv[argv.index("--omni-master-address") + 1] = head
    if remote:
        argv[argv.index("--omni-replica-address") + 1] = worker


def prepare_stages(config):
    if os.getenv("_OD_CLUSTER_PIPELINE"):
        from omniduplex_native import cluster_registry
        return cluster_registry.prepare(config)
    if os.getenv("OMNI_NATIVE_ROLE") not in ("head", "worker"):
        return False
    profiles = {}
    for name, sid in placement().items():
        stage, = (item for item in config["stages"] if item["stage_id"] == sid)
        if stage.get("input_connectors") or stage.get("output_connectors") or stage.get("backend") == "api":
            raise ValueError("Remote placement requires an independent Native Stage")
        if name == "asr":
            # Never send a reference into the Head's multimodal processor cache.
            stage["mm_processor_cache_gb"] = 0
        # Each headless process applies only its own capacity overrides. Check
        # its effective model, sampling and scheduler settings independently.
        raw = json.dumps(stage, sort_keys=True, separators=(",", ":")).encode()
        profiles[name] = hashlib.sha256(raw).hexdigest()
    os.environ["_OD_REMOTE_PROFILES"] = json.dumps(profiles)
    return True


def identity(name):
    head, worker = addresses()
    return [head, worker, os.environ["OMNI_CAPACITY_PROJECT"], os.environ["OMNI_CAPACITY_PROFILE"],
            os.environ["OMNI_LOCAL_ASR_MODEL"], os.environ["OMNI_REMOTE_STAGES"], name,
            json.loads(os.environ["_OD_REMOTE_PROFILES"])[name]]


def advertise(response):
    if os.getenv("_OD_CLUSTER_PIPELINE"):
        from omniduplex_native.cluster_registry import registry
        response["cluster_profile"] = os.environ["_OD_CLUSTER_PROFILE"]
        return registry().advertise(response)
    if os.getenv("OMNI_NATIVE_ROLE") == "head":
        response["remote_stages"] = {name: identity(name) for name in placement()}
    return response


def check_master(response):
    if os.getenv("_OD_CLUSTER_PIPELINE"):
        from omniduplex_native import cluster_registry
        return cluster_registry.check_master(response)
    if os.getenv("OMNI_NATIVE_ROLE") == "worker":
        name = os.environ["OMNI_CAPACITY_SERVICE"]
        if name not in placement() or response.get("remote_stages", {}).get(name) != identity(name):
            raise ValueError("Remote Stage Head, project, placement or profile mismatch")
        os.environ["_OD_REMOTE_GENERATION"] = response["deployment_id"]


def stamp(payload):
    if os.getenv("_OD_CLUSTER_PIPELINE"):
        from omniduplex_native import cluster_registry
        return cluster_registry.stamp(payload)
    if os.getenv("OMNI_NATIVE_ROLE") == "worker":
        name = os.environ["OMNI_CAPACITY_SERVICE"]
        if placement()[name] != payload["stage_id"]:
            raise ValueError("Unexpected native Stage identity")
        payload["remote_stage"] = identity(name)
        payload["deployment_id"] = os.environ["_OD_REMOTE_GENERATION"]


def receive(sock):
    if not os.getenv("_OD_CLUSTER_PIPELINE") and os.getenv("OMNI_NATIVE_ROLE") != "head":
        return sock.recv_multipart(), None
    frames = sock.recv_multipart(copy=False)
    try:
        peer = frames[-1].get("Peer-Address")
    except Exception:
        peer = None  # Missing transport metadata cannot authorize registration.
    return [frame.bytes for frame in frames], peer


def permit(master, msg, peer):
    if os.getenv("_OD_CLUSTER_PIPELINE"):
        from omniduplex_native import cluster_registry
        return cluster_registry.registry().permit(msg, peer)
    if "cluster_worker" in msg:
        return False
    if os.getenv("OMNI_NATIVE_ROLE") != "head":
        return "remote_stage" not in msg and "remote_asr" not in msg
    head, worker = addresses()
    sid = msg.get("stage_id")
    if type(sid) is not int:
        return False
    name = next((key for key, value in placement().items() if value == sid), None)
    if name is None:
        return peer == head and "remote_stage" not in msg
    # The Master handles registrations serially. Claim each remote Stage
    # independently, at most once per deployment generation.
    claimed = getattr(master, "_od_remote_claimed", set())
    if (peer != worker or msg.get("replica_bind_address") != worker or msg.get("replica_id") != -1
            or msg.get("remote_stage") != identity(name) or msg.get("deployment_id") != master.deployment_id
            or sid in claimed):
        return False
    master._od_remote_claimed = claimed | {sid}
    return True


def scheduler_loaded():
    from omniduplex_native.inference_capacity import process_start
    name = os.environ["OMNI_CAPACITY_SERVICE"]
    pid = os.getpid()
    REPORT.write_text(json.dumps([pid, process_start(pid), name, os.environ["_OD_REMOTE_GENERATION"],
                                  json.loads(os.environ["_OD_REMOTE_PROFILES"])[name]]))


def verify_worker(expected):
    from omniduplex_native.inference_capacity import process_start
    from vllm_omni.engine.stage_engine_startup import fetch_deployment_id
    pid, start, name, generation, profile = json.loads(REPORT.read_text())
    if name != expected or name not in placement():
        raise ValueError("Wrong Worker for this Stage")
    os.environ["OMNI_CAPACITY_SERVICE"] = name
    os.environ["_OD_REMOTE_PROFILES"] = json.dumps({name: profile})
    current = fetch_deployment_id(omni_master_address=addresses()[0],
                                  omni_master_port=int(os.environ["OMNI_MASTER_PORT"]), stage_init_timeout=5)
    if current != generation or process_start(pid) != start:
        raise ValueError("Remote scheduler stopped or Head generation changed")
    print(f"{name} scheduler loaded for the current Head. Verify routing on the Head.")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["validate"]:
            addresses()
            placement()
            port = os.environ["OMNI_MASTER_PORT"]
            if not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
                raise ValueError("Invalid OMNI_MASTER_PORT")
        elif sys.argv[1:] == ["network"]:
            check_network()
        elif len(sys.argv) == 3 and sys.argv[1] == "verify":
            verify_worker(sys.argv[2])
        else:
            configure(sys.argv)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Remote stage placement check failed: {exc}") from None
    if sys.argv[1:2] == ["serve"]:
        from omniduplex_native.launch import main
        main()
