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
    stages = build_pipeline().stages
    assert [s.model_stage for s in stages] == ["asr", "response_judge", "llm", "qwen3_tts", "code2wav"]
    assert [s.stage_id for s in stages] == list(range(len(stages)))
    assert [s.input_sources for s in stages] == [()] + [(i,) for i in range(len(stages)-1)]
    assert stages[1].model_arch == "Qwen3_5ForConditionalGeneration"
    assert stages[2].model_arch == "Qwen3ForCausalLM"
    assert all("aura" not in str(s).lower() for s in stages)
    api_tts = build_pipeline(api_tts=True)
    assert not api_tts.get_validation_errors()
    assert [s.model_stage for s in api_tts.stages] == [*(s.model_stage for s in stages), "api_tts"]
    assert api_tts.stages[-1].final_output_type == "audio" and api_tts.stages[-1].input_sources == (2,)
    from omniduplex_native.api_tts_stage import TTSOutputProcessor
    from omniduplex_native.api_tts_transport import PCMOutput
    from omniduplex_native.api_stage_client import StageEvent
    pcm = TTSOutputProcessor.materialize("check", StageEvent("check", PCMOutput(b"\x00\x40")))
    assert pcm.multimodal_output["audio"].tolist() == [0.5]
    register()
    for key in ("minicpmo_4_5", "aura_omni", "omniduplex_cascade_judged"):
        p = resolve_pipeline_config(key)
        assert p is not None and p.duplex_plugin, key
        assert not p.get_validation_errors(), key
        print(key, [(s.stage_id, s.model_stage, s.model_arch) for s in p.stages])
    from vllm_omni.model_executor.models.aura_omni.duplex.plugin import AuraDuplexPlugin
    from vllm_omni.model_executor.models.aura_omni.two_token_logits import AuraTwoTokenLogitsProcessor
    aura = resolve_pipeline_config("aura_omni")
    assert [s.model_stage for s in aura.stages] == ["asr", "aura", "qwen3_tts", "code2wav"]
    assert not AuraDuplexPlugin.__abstractmethods__
    assert callable(AuraTwoTokenLogitsProcessor)
    from omniduplex_native.cascade import CascadeDuplexPlugin
    assert not CascadeDuplexPlugin.__abstractmethods__, CascadeDuplexPlugin.__abstractmethods__
    from vllm.tool_parsers import ToolParserManager
    for name in ("qwen3_json", "qwen3_xml"):
        assert callable(ToolParserManager.get_tool_parser(name)), name
    from vllm_omni.engine.duplex.turn_detection import validate_realtime_turn_detection, normalize_turn_detection_session_payload
    for mode, interrupt in (("listen_only", False), ("barge_in_on_speech", True)):
        for detector in ("semantic_vad", "server_vad"):
            payload = {"overlap_policy": mode, "turn_detection": {"type": detector, "interrupt_response": interrupt}}
            assert validate_realtime_turn_detection(payload) is None, payload
            configured, config = normalize_turn_detection_session_payload(payload)
            assert configured and config.overlap_policy == mode and payload["overlap_policy"] == mode
            assert config.interrupt_response is interrupt
    assert validate_realtime_turn_detection({"overlap_policy": "barge_in_on_speech",
        "turn_detection": {"type": "semantic_vad", "interrupt_response": False}}) is not None
    from omniduplex_native.verify_listen_only import verify
    verify()
    print("Native pipeline / Judge / function-call / listen_only checks passed")
if __name__ == "__main__":
    main()

