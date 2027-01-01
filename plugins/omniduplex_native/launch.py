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
    from omniduplex_native.stage_otel import stage_process_logs, stage_for
    pipeline = config.get("pipeline") if isinstance(config, dict) else None
    # Internal identity inherited by Native engine core children. Explicitly
    # overwrite inherited values; no new operator-facing environment settings.
    os.environ["_OD_OTEL_LOG_PIPELINE"] = {"omniduplex_cascade_judged": "cascade"}.get(pipeline, "")
    os.environ["_OD_OTEL_LOG_STAGE"] = stage_for(pipeline, sys.argv) or ""
    with stage_process_logs(pipeline, sys.argv):
        run_config(config)


def run_config(config):
    from omniduplex_native.api_profile import prepare_profile, write_profile
    from omniduplex_native.inference_capacity import configure_native
    from omniduplex_native.local_models import configure, select_cascade_models
    from omniduplex_native.remote_asr import prepare_stage
    try:
        model_changed = select_cascade_models(config, os.environ)
        configure(config)  # Take actual selected local models before API placeholder injection.
        capacity_changed = configure_native(config, sys.argv)
        remote_changed = prepare_stage(config)
        profile_dir = prepare_profile(config, sys.argv)
        if (capacity_changed or model_changed or remote_changed) and profile_dir is None:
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
    elif pipeline != "minicpmo_4_5":
        raise SystemExit("Unsupported unified profile: " + str(pipeline))
    if "--headless" in sys.argv and os.environ.get("OMNI_HEADLESS_PHASE_LOCK") == "1":
        from omniduplex_native.patch_headless_init import verify as verify_headless_init
        verify_headless_init()
    from vllm_omni.entrypoints.cli.main import main as upstream_main
    from omniduplex_native import otel_logs
    component = {"omniduplex_cascade_judged": "cascade"}.get(pipeline)
    logs = bool(component and "--headless" not in sys.argv and otel_logs.configure(component))
    if logs:
        otel_logs.emit(component, "runtime.started")
    # Configure after upstream imports so upstream logging initialization
    # cannot silently remove the scoped observer.
    from omniduplex_native.stage_otel import OperationalScope, exception_details, stage_for
    stage_role = stage_for(pipeline, sys.argv)
    scope_component = "stage_" + stage_role if stage_role in otel_logs.STAGE_ROLES else component if logs else None
    scope = OperationalScope(scope_component) if otel_logs.enabled() else None
    try:
        upstream_main()
    except Exception as exc:
        if logs:
            error_type, message = exception_details(exc)
            otel_logs.emit_detail(component, "runtime.error", phase="process",
                                  error_code="head_uncaught_error", error_type=error_type,
                                  message=message or "Native Head raised an uncaught exception")
        raise
    finally:
        if scope:
            scope.finish()
        if logs:
            otel_logs.shutdown(component)
        if profile_dir is not None:
            profile_dir.cleanup()

if __name__ == "__main__":
    main()

