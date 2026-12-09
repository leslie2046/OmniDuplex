"""Run inside the built image before GPU smoke tests."""
def main():
    from vllm_omni.config.pipeline_registry import resolve_pipeline_config
    from omniduplex_native.cascade import register
    register()
    for key in ("minicpmo_4_5", "omniduplex_cascade", "omniduplex_cascade_judged"):
        p = resolve_pipeline_config(key)
        assert p is not None and p.duplex_plugin, key
        assert not p.get_validation_errors(), key
        print(key, [(s.stage_id, s.model_stage, s.model_arch) for s in p.stages])
    from omniduplex_native.cascade import CascadeDuplexPlugin
    assert not CascadeDuplexPlugin.__abstractmethods__, CascadeDuplexPlugin.__abstractmethods__
if __name__ == "__main__":
    main()

