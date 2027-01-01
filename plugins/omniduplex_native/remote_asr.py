"""One remote Cascade Stage 0. WireGuard authenticates the two hosts.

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
REPORT = Path("/run/omniduplex-remote-asr.json")


def addresses():
    head, worker = (os.environ[key] for key in ("OMNI_ASR_HEAD_IP", "OMNI_ASR_WORKER_IP"))
    for value in (head, worker):
        address = IPv4Address(value)
        if not any(address in network for network in PRIVATE):
            raise ValueError("Remote ASR requires private IPv4 addresses")
    if head == worker or os.environ["OMNI_ASR_ROLE"] not in ("head", "worker"):
        raise ValueError("Remote ASR requires two distinct hosts")
    return head, worker


def check_network():
    head, worker = addresses()
    local, peer = (head, worker) if os.environ["OMNI_ASR_ROLE"] == "head" else (worker, head)
    route, = json.loads(subprocess.check_output(["ip", "-j", "route", "get", peer]))
    link, = json.loads(subprocess.check_output(["ip", "-j", "-d", "link", "show", "dev", route["dev"]]))
    if (route.get("prefsrc") != local or link.get("linkinfo", {}).get("info_kind") != "wireguard"
            or "UP" not in link.get("flags", [])):
        raise ValueError("Remote ASR requires a WireGuard route from the configured local IP to its peer")


def configure(argv):
    head, worker = addresses()
    stage = argv[argv.index("--stage-id") + 1]
    remote = os.environ["OMNI_ASR_ROLE"] == "worker"
    if (stage == "0") != remote or ("--headless" in argv) != (stage != "none"):
        raise ValueError("Invalid remote ASR role for native Stage")
    argv[argv.index("--omni-master-address") + 1] = head
    if remote:
        argv[argv.index("--omni-replica-address") + 1] = worker


def prepare_stage(config):
    if os.getenv("OMNI_ASR_ROLE") not in ("head", "worker"):
        return False
    stage, = (stage for stage in config["stages"] if stage["stage_id"] == 0)
    if stage.get("input_connectors") or stage.get("output_connectors"):
        raise ValueError("Remote ASR requires a standalone Stage 0")
    # Never send a reference into the Head's multimodal processor cache.
    stage["mm_processor_cache_gb"] = 0
    # Compare the effective Stage (including model and scheduler capacity)
    # without trusting an incoming worker to replace the Head's configuration.
    raw = json.dumps(stage, sort_keys=True, separators=(",", ":")).encode()
    os.environ["_OD_ASR_PROFILE"] = hashlib.sha256(raw).hexdigest()
    return True


def identity():
    head, worker = addresses()
    return [head, worker, os.environ["OMNI_CAPACITY_PROJECT"], os.environ["OMNI_CAPACITY_PROFILE"],
            os.environ["OMNI_LOCAL_ASR_MODEL"], os.environ["_OD_ASR_PROFILE"]]


def advertise(response):
    if os.getenv("OMNI_ASR_ROLE") == "head":
        response["remote_asr"] = identity()
    return response


def check_master(response):
    if os.getenv("OMNI_ASR_ROLE") == "worker":
        if response.get("remote_asr") != identity():
            raise ValueError("Remote ASR Head, project, profile or model mismatch")
        # Inherited by the engine process which reports scheduler construction.
        os.environ["_OD_ASR_GENERATION"] = response["deployment_id"]


def stamp(payload):
    if os.getenv("OMNI_ASR_ROLE") == "worker":
        payload["remote_asr"] = identity()
        payload["deployment_id"] = os.environ["_OD_ASR_GENERATION"]


def receive(sock):
    if os.getenv("OMNI_ASR_ROLE") != "head":
        return sock.recv_multipart(), None
    frames = sock.recv_multipart(copy=False)
    try:
        peer = frames[-1].get("Peer-Address")
    except Exception:
        peer = None  # Missing transport metadata cannot authorize registration.
    return [frame.bytes for frame in frames], peer


def permit(master, msg, peer):
    if os.getenv("OMNI_ASR_ROLE") != "head":
        return "remote_asr" not in msg
    head, worker = addresses()
    if msg.get("stage_id") != 0:
        return peer == head and "remote_asr" not in msg
    # The master handles registrations serially. This first placement supports
    # a single ASR per generation, including after a Worker failure.
    if (peer != worker or msg.get("replica_bind_address") != worker or msg.get("replica_id") != -1
            or msg.get("remote_asr") != identity() or msg.get("deployment_id") != master.deployment_id
            or getattr(master, "_od_asr_claimed", False)):
        return False
    master._od_asr_claimed = True
    return True


def scheduler_loaded():
    if os.getenv("OMNI_ASR_ROLE") == "worker":
        from omniduplex_native.inference_capacity import process_start
        pid = os.getpid()
        REPORT.write_text(json.dumps([pid, process_start(pid), os.environ["_OD_ASR_GENERATION"],
                                     os.environ["_OD_ASR_PROFILE"]]))


def verify_worker():
    from omniduplex_native.inference_capacity import process_start
    from vllm_omni.engine.stage_engine_startup import fetch_deployment_id
    pid, start, generation, profile = json.loads(REPORT.read_text())
    os.environ["_OD_ASR_PROFILE"] = profile
    current = fetch_deployment_id(omni_master_address=addresses()[0],
                                  omni_master_port=int(os.environ["OMNI_MASTER_PORT"]), stage_init_timeout=5)
    if current != generation or process_start(pid) != start:
        raise ValueError("Remote ASR scheduler stopped or Head generation changed")
    print("ASR scheduler loaded for the current Head. Verify routing on the Head.")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["validate"]:
            addresses()
            port = os.environ["OMNI_MASTER_PORT"]
            if not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
                raise ValueError("Invalid OMNI_MASTER_PORT")
        elif sys.argv[1:] == ["network"]:
            check_network()
        elif sys.argv[1:] == ["verify"]:
            verify_worker()
        else:
            configure(sys.argv)
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"Remote ASR check failed: {exc}") from None
    if sys.argv[1:2] == ["serve"]:
        from omniduplex_native.launch import main
        main()
