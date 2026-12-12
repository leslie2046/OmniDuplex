"""Register optional external pipelines, then invoke the upstream CLI."""
import os
import sys
from pathlib import Path

def main():
    import yaml
    if "--deploy-config" not in sys.argv:
        raise SystemExit("Pass --deploy-config explicitly")
    config_path = Path(sys.argv[sys.argv.index("--deploy-config") + 1])
    config = yaml.safe_load(config_path.read_text())
    pipeline = config.get("pipeline")
    from omniduplex_native.remote_llm import ApiConfig, enabled as api_llm_enabled
    if api_llm_enabled():
        if config_path.name != "cascade_judge_api.yaml" or "--headless" in sys.argv or "--stage-id" not in sys.argv or sys.argv[sys.argv.index("--stage-id") + 1] != "none":
            raise SystemExit("API LLM requires the frontend-only cascade_judge_api stages profile")
        ApiConfig.from_env()
    elif config_path.name == "cascade_judge_api.yaml" and "--headless" not in sys.argv:
        raise SystemExit("Set OMNI_LLM_BACKEND=api via scripts/stages.sh cascade_judge_api start")
    elif config_path.name == "cascade_judge_api.yaml" and "--headless" in sys.argv and "--stage-id" in sys.argv and sys.argv[sys.argv.index("--stage-id") + 1] == "2":
        raise SystemExit("API LLM profile has no GPU LLM worker")
    if pipeline in ("omniduplex_cascade", "omniduplex_cascade_judged"):
        if os.environ.get("OMNI_EXPERIMENTAL_CASCADE") != "1":
            raise SystemExit("Cascade is experimental; set OMNI_EXPERIMENTAL_CASCADE=1 for integration testing")
        from omniduplex_native.verify_listen_only import verify
        verify()
        from omniduplex_native.cascade import register
        register()
    elif pipeline != "minicpmo_4_5":
        raise SystemExit("Unsupported unified profile: " + str(pipeline))
    if "--headless" in sys.argv and os.environ.get("OMNI_HEADLESS_PHASE_LOCK") == "1":
        from omniduplex_native.patch_headless_init import verify as verify_headless_init
        verify_headless_init()
    from omniduplex_native.telemetry import configure
    configure(head=pipeline in ("omniduplex_cascade", "omniduplex_cascade_judged")
              and "--headless" not in sys.argv)
    from vllm_omni.entrypoints.cli.main import main as upstream_main
    upstream_main()

if __name__ == "__main__":
    main()
