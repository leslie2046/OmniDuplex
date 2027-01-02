"""Translate a validated local placement into one unmodified native CLI invocation."""
import os
import sys

from . import cluster_config as cfg


def configure(mode, node, slot, stage, gpu, *, data):
    spec = data["pipelines"][mode]
    head = slot == "head"
    address = data["nodes"][spec["head"]]["address"]
    if head:
        cfg.require(node == spec["head"] and stage == "none" and gpu in data["nodes"][node]["gpus"],
                    "Unexpected Head assignment")
        cfg.require(len(os.environ.get("OMNI_CLUSTER_KEY", "")) >= 32, "Set a private Head admission key")
        cfg.require(len(os.environ.get("OMNI_CLUSTER_ADMIN_KEY", "")) >= 32 and
                    os.environ["OMNI_CLUSTER_KEY"] != os.environ["OMNI_CLUSTER_ADMIN_KEY"],
                    "Set a distinct private maintenance key")
    else:
        placement = cfg.placements(data, mode)[slot]
        cfg.require(node == placement["node"] and int(stage) in placement["stages"]
                    and placement["gpus"][placement["stages"].index(int(stage))] == gpu,
                    "Unexpected worker assignment")
        os.environ["_OD_CLUSTER_PLACEMENT"] = cfg.digest(placement)
    # Keep cluster and legacy capacity authorities mutually exclusive.
    for key in ("OMNI_NATIVE_ROLE", "OMNI_CAPACITY_PROJECT", "OMNI_CAPACITY_PROFILE",
                "OMNI_CAPACITY_SERVICE", "OMNI_REMOTE_STAGES"):
        os.environ.pop(key, None)
    cascade = mode == "cascade"
    os.environ.update(
        _OD_CLUSTER_PIPELINE=mode, _OD_CLUSTER_NODE=node, _OD_CLUSTER_SLOT=slot, _OD_CLUSTER_STAGE=stage,
        OMNI_EXPERIMENTAL_CASCADE=str(int(cascade)), OMNI_TTS_API_ENABLED=str(int(spec["api"])),
        OMNI_ASR_API_ENABLED=str(int(head and spec["api"])), OMNIDUPLEX_SHARED_LLM=str(int(head and spec["api"])),
        OMNI_HEADLESS_PHASE_LOCK="1", OMNI_STAGE_READINESS_ENABLED=str(int(head)), OMNI_PORT=str(spec["http_port"]),
    )
    model = os.getenv("OMNI_LOCAL_ASR_MODEL", "Qwen/Qwen3-ASR-0.6B") if cascade else "openbmb/MiniCPM-o-4_5"
    profile = "cascade_judge_9b" if cascade else "minicpmo"
    args = ["serve", model, "--omni", "--deploy-config", f"/config/{profile}.yaml", "--trust-remote-code",
            "--stage-id", stage, "--worker-backend", "multi_process", "--omni-master-address", address,
            "--omni-master-port", str(spec["master_port"]), "--stage-init-timeout", "1200"]
    if head:
        args.extend(["--host", "127.0.0.1", "--port", str(spec["http_port"]), "--init-timeout", "1800"])
    else:
        args.extend(["--headless", "--omni-replica-address", data["nodes"][node]["address"]])
    return args


if __name__ == "__main__":
    from .launch import main
    sys.argv[1:] = configure(*sys.argv[1:], data=cfg.read())
    main()
