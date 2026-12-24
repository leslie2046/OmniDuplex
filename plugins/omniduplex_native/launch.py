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
    from omniduplex_native.stage_otel import stage_process_logs
    pipeline = config.get("pipeline") if isinstance(config, dict) else None
    with stage_process_logs(pipeline, sys.argv):
        run_config(config)


def run_config(config):
    from omniduplex_native.api_profile import prepare_profile, write_profile
    from omniduplex_native.inference_capacity import configure_native
    from omniduplex_native.local_models import configure
    configure(config)  # Take actual declared local models before any API placeholder injection.
    try:
        capacity_changed = configure_native(config, sys.argv)
        profile_dir = prepare_profile(config, sys.argv)
        if capacity_changed and profile_dir is None:
            profile_dir = write_profile(config, sys.argv)
    except (ValueError, KeyError, IndexError):
        raise SystemExit("Invalid deployment profile or stage sampling defaults") from None
    pipeline = config.get("pipeline")
    if pipeline == "omniduplex_cascade_judged":
        if os.environ.get("OMNI_EXPERIMENTAL_CASCADE") != "1":
            raise SystemExit("Cascade is experimental; set OMNI_EXPERIMENTAL_CASCADE=1 for integration testing")
        from omniduplex_native.verify_listen_only import verify_startup
        verify_startup()
        from omniduplex_native.cascade import register
        register()
    elif pipeline not in ("minicpmo_4_5", "aura_omni"):
        raise SystemExit("Unsupported unified profile: " + str(pipeline))
    if "--headless" in sys.argv and os.environ.get("OMNI_HEADLESS_PHASE_LOCK") == "1":
        from omniduplex_native.patch_headless_init import verify as verify_headless_init
        verify_headless_init()
    from omniduplex_native.telemetry import configure
    configure(head=pipeline in ("omniduplex_cascade_judged", "aura_omni")
              and "--headless" not in sys.argv)
    from vllm_omni.entrypoints.cli.main import main as upstream_main
    from omniduplex_native import otel_logs
    component = {"omniduplex_cascade_judged": "cascade", "aura_omni": "aura"}.get(pipeline)
    logs = bool(component and "--headless" not in sys.argv and otel_logs.configure(component))
    if logs:
        otel_logs.emit(component, "runtime.started")
    try:
        upstream_main()
    finally:
        if logs:
            otel_logs.shutdown(component)
        if profile_dir is not None:
            profile_dir.cleanup()

if __name__ == "__main__":
    main()
