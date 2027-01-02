"""Render the actual Compose services and resolve Native CLI profiles before model loading.

Run from the repository root with a locally built Native image. Uses the
tracked examples and synthetic keys, never the host's production settings.
"""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from unittest.mock import patch


def render():
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "scripts"))
    import cluster
    folder = root / "deploy/native/cluster-example"
    profiles = []
    # Compose gives the process environment precedence over the template.
    # Only carry through settings needed by the local Docker CLI.
    env = {k: v for k, v in os.environ.items()
           if k in ("PATH", "HOME", "DOCKER_CONFIG", "DOCKER_CONTEXT", "DOCKER_HOST", "XDG_RUNTIME_DIR")}
    for mode, api in (("cascade", False), ("cascade", True), ("minicpm-o", False)):
        inventory = cluster.cfg.read(folder / "cluster.json")
        inventory["pipelines"][mode]["api"] = api
        prefix = "OMNI_CLUSTER_" + ("CASCADE" if mode == "cascade" else "E2E")
        with patch.dict(os.environ, env, clear=True):
            cluster.check_daemon()
            os.environ.update({prefix + "_KEY": "x"*48, prefix + "_ADMIN_KEY": "y"*48,
                               "OMNI_LLM_API_ROUTE_SECRET": "z"*48})
            for i, kind in enumerate(("ASR", "LLM", "TTS")):
                os.environ[f"OMNI_{kind}_API_RESOLVE_URL"] = "https://fixture.invalid/resolve"
                os.environ[f"OMNI_{kind}_API_RESOLVE_TOKEN"] = str(i)*48
            services = []
            for node in inventory["nodes"]:
                project = cluster.Project(inventory, mode, node, folder, env_file=root / ".env.pipeline.example")
                config = json.loads(project.run("config", "--format", "json", capture=True))["services"]
                cluster.validate_env(config, mode, api)
                for name, row in config.items():
                    if name not in cluster.API_SERVICES:
                        assert row["entrypoint"] == ["python", "-m", "omniduplex_native.cluster_start"]
                        services.append([row["command"], row["environment"]])
            profiles.append([inventory, mode, services])
    return profiles


def check():
    from vllm_omni.config.resolver import resolve_omni_config
    from vllm_omni.config.stage_config import load_deploy_config
    from vllm_omni.engine.stage_engine_startup import _serialize_stage_config
    from vllm_omni.entrypoints.cli import main
    from omniduplex_native.cluster_config import INVENTORY, NAMES
    from omniduplex_native.cluster_registry import signature

    INVENTORY.parent.mkdir(exist_ok=True)
    for inventory, mode, services in json.load(sys.stdin):
        INVENTORY.write_text(json.dumps(inventory))
        spec = inventory["pipelines"][mode]
        profiles = []
        for command, environment in services:
            pipeline, node, slot, stage, gpu = command
            assert pipeline == mode
            env = {k: str(v) for k, v in environment.items() if v is not None}

            def inspect_cli():
                args = sys.argv
                assert args[args.index("--omni-master-address") + 1] == inventory["nodes"][spec["head"]]["address"]
                if stage == "none":
                    assert args[args.index("--host") + 1] == "127.0.0.1"
                else:
                    assert args[args.index("--omni-replica-address") + 1] == inventory["nodes"][node]["address"]
                    assert not any(k.endswith(("_KEY", "_SECRET", "_TOKEN")) for k in env)
                    assert int(os.environ["_OD_CLUSTER_LIMIT"]) == spec["limits"][NAMES[mode][int(stage)]]
                path = args[args.index("--deploy-config") + 1]
                loaded = load_deploy_config(path)
                assert len(loaded.stages) == len(NAMES[mode]) + int(spec["api"])
                assert loaded.stages[0].mm_processor_cache_gb == 0
                resolved = resolve_omni_config(args[2], trust_remote_code=True, deploy_config_path=path,
                                               cli_overrides={}, stage_overrides={}, strategy_config_path=None)
                profiles.append((os.environ["_OD_CLUSTER_PROFILE"],
                                 [signature(_serialize_stage_config(s)) for s in resolved.stage_configs]))

            with patch.dict(os.environ, env), patch.object(sys, "argv", ["cluster", *command]), \
                    patch.object(main, "main", inspect_cli):
                runpy.run_module("omniduplex_native.cluster_start", run_name="__main__")
        assert len(profiles) == len(services) == len(NAMES[mode]) + 1
        assert all(profile == profiles[0] for profile in profiles)
        print(f"PASS {mode} api={spec['api']} Native CLI entries={len(profiles)}", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["--inside"] and Path(__file__) == Path("/profiles.py"):
        check()
    elif len(sys.argv) == 2:
        native = Path(__file__).resolve().parents[1] / "deploy/native"
        image = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", sys.argv[1]],
                                        text=True).strip()
        mounts = ["-v", f"{Path(__file__).resolve()}:/profiles.py:ro"]
        for filename in ("cascade_judge_9b.yaml", "minicpmo.yaml"):
            mounts += ["-v", f"{native / filename}:/config/{filename}:ro"]
        subprocess.run(["docker", "run", "--rm", "-i", "--network", "none", "--entrypoint", "python",
                        "-e", "HF_HUB_OFFLINE=1", "-e", "TRANSFORMERS_OFFLINE=1", *mounts,
                        image, "/profiles.py", "--inside"], check=True, text=True, input=json.dumps(render()))
    else:
        sys.exit("Usage: python3 tests/cluster_profiles.py NATIVE_IMAGE")
