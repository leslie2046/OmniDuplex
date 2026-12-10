"""Run inside the built image before GPU smoke tests."""
def main():
    from importlib.metadata import version
    from vllm_omni.engine.duplex.response_judge import after_judge
    from omniduplex_native.bridge import asr2llm, judge2llm, asr2judge_with_context, llm2tts
    print("vllm:", version("vllm"), "vllm-omni:", version("vllm-omni"))
    assert all(callable(x) for x in (after_judge, llm2tts, asr2llm, judge2llm, asr2judge_with_context))
    from vllm_omni.config.pipeline_registry import resolve_pipeline_config
    from omniduplex_native.cascade import register
    from omniduplex_native.topology import build_pipeline
    for judged in (False, True):
        stages = build_pipeline(judged).stages
        assert len(stages) == (5 if judged else 4)
        assert [s.stage_id for s in stages] == list(range(len(stages)))
        assert [s.input_sources for s in stages] == [()] + [(i,) for i in range(len(stages)-1)]
        assert stages[2 if judged else 1].model_arch == "Qwen3ForCausalLM"
        assert stages[2 if judged else 1].model_stage == "llm"
        assert all("aura" not in str(s).lower() for s in stages)
    register()
    for key in ("minicpmo_4_5", "omniduplex_cascade", "omniduplex_cascade_judged"):
        p = resolve_pipeline_config(key)
        assert p is not None and p.duplex_plugin, key
        assert not p.get_validation_errors(), key
        print(key, [(s.stage_id, s.model_stage, s.model_arch) for s in p.stages])
    from omniduplex_native.cascade import CascadeDuplexPlugin
    assert not CascadeDuplexPlugin.__abstractmethods__, CascadeDuplexPlugin.__abstractmethods__
    from vllm.tool_parsers import ToolParserManager
    for name in ("qwen3_json", "qwen3_xml"):
        assert callable(ToolParserManager.get_tool_parser(name)), name
    print("Native pipeline / Judge / function-call import checks passed")
if __name__ == "__main__":
    main()

