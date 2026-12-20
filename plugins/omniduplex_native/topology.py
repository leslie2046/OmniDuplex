# SPDX-License-Identifier: Apache-2.0
"""Independent native ASR / Judge / LLM / TTS topology."""
from vllm_omni.config.stage_config import (
    PipelineConfig,
    StageExecutionType,
    StagePipelineConfig,
)
from omniduplex_native.api_tts_profile import STAGE_ID as API_TTS_STAGE_ID, enabled as api_tts_enabled

_BRIDGE = "omniduplex_native.bridge"
_TTS = "vllm_omni.model_executor.stage_input_processors.qwen3_tts"
_TTS_INPUT = f"{_BRIDGE}.llm2tts"


def build_pipeline(*, api_tts=None):
    if api_tts is None:
        api_tts = api_tts_enabled()
    stages = (
        StagePipelineConfig(
            stage_id=0, model_stage="asr",
            execution_type=StageExecutionType.LLM_AR,
            input_sources=(), owns_tokenizer=True,
            requires_multimodal_data=True, engine_output_type="text",
            model_arch="Qwen3ASRForConditionalGeneration",
            supports_native_mrv2_data_plane=True,
            sampling_constraints={"detokenize": True},
        ),
        StagePipelineConfig(
            stage_id=1, model_stage="response_judge",
            execution_type=StageExecutionType.LLM_AR,
            input_sources=(0,), owns_tokenizer=True, engine_output_type="text",
            model_arch="Qwen3_5ForConditionalGeneration",
            custom_process_input_func=f"{_BRIDGE}.asr2judge_with_context",
            sampling_constraints={"detokenize": True},
        ),
        StagePipelineConfig(
            stage_id=2, model_stage="llm",
            execution_type=StageExecutionType.LLM_AR,
            input_sources=(1,), final_output=True, final_output_type="text",
            owns_tokenizer=True, requires_multimodal_data=False,
            engine_output_type="text", model_arch="Qwen3ForCausalLM",
            custom_process_input_func=f"{_BRIDGE}.judge2llm",
            supports_native_mrv2_data_plane=True, supports_duplex_mrv2=True,
            sampling_constraints={"detokenize": True},
        ),
        StagePipelineConfig(
            stage_id=3, model_stage="qwen3_tts",
            execution_type=StageExecutionType.LLM_AR,
            input_sources=(2,), owns_tokenizer=True, engine_output_type="latent",
            model_arch="Qwen3TTSTalkerForConditionalGeneration",
            custom_process_input_func=_TTS_INPUT,
            custom_process_next_stage_input_func=f"{_TTS}.talker2code2wav_full_payload",
            async_chunk_process_next_stage_input_func=f"{_TTS}.talker2code2wav_async_chunk",
            supports_native_mrv2_data_plane=True, supports_duplex_mrv2=True,
            recompute_preemption="fail",
            sampling_constraints={"detokenize": False, "stop_token_ids": [2150]},
        ),
        StagePipelineConfig(
            stage_id=4, model_stage="code2wav",
            execution_type=StageExecutionType.LLM_GENERATION,
            input_sources=(3,), final_output=True, final_output_type="audio",
            engine_output_type="audio", model_arch="Qwen3TTSCode2Wav",
            sync_process_input_func=f"{_TTS}.talker2code2wav_token_only",
            supports_native_mrv2_data_plane=True, supports_duplex_mrv2=True,
            sampling_constraints={"detokenize": True},
            extras={"tts_args": {"max_instructions_length": 500}},
            requires_full_payload_input=True,
        ),
    )
    if api_tts:
        stages = (*stages, StagePipelineConfig(
            stage_id=API_TTS_STAGE_ID, model_stage="api_tts",
            execution_type=StageExecutionType.LLM_AR, input_sources=(2,),
            final_output=True, final_output_type="audio", engine_output_type="audio",
            model_arch="Qwen3ASRForConditionalGeneration",
            custom_process_input_func="omniduplex_native.tts_stream.api_prompt",
            supports_native_mrv2_data_plane=True, supports_duplex_mrv2=True,
            sampling_constraints={"detokenize": False},
        ))
    return PipelineConfig(
        model_type="omniduplex_cascade_judged",
        default_deploy_config_name=None,
        model_arch="Qwen3ASRForConditionalGeneration",
        duplex_plugin="omniduplex_native.cascade.CascadeDuplexPlugin",
        stages=stages,
    )
