# SPDX-License-Identifier: Apache-2.0
"""Independent Cascade topology using the native vLLM-Omni stage contracts.

The execution layout is deliberately compatible with the current duplex
adapter. In particular the internal LLM role remains "aura" until the
adapter is migrated; no AURA model architecture or pipeline template is used.
"""
from vllm_omni.config.stage_config import (
    PipelineConfig,
    StageExecutionType,
    StagePipelineConfig,
)

_BRIDGE = "omniduplex_native.bridge"
_TTS = "vllm_omni.model_executor.stage_input_processors.qwen3_tts"
# Temporary compatibility boundary: replace with a generic text-to-TTS bridge
# together with the duplex data-plane migration.
_TTS_INPUT = "vllm_omni.model_executor.stage_input_processors.aura_omni.aura2tts"


def build_pipeline(judged=False):
    llm = 2 if judged else 1
    talker, code2wav = llm + 1, llm + 2
    stages = [
        StagePipelineConfig(
            stage_id=0, model_stage="asr",
            execution_type=StageExecutionType.LLM_AR,
            input_sources=(), owns_tokenizer=True,
            requires_multimodal_data=True, engine_output_type="text",
            model_arch="Qwen3ASRForConditionalGeneration",
            supports_native_mrv2_data_plane=True,
            sampling_constraints={"detokenize": True},
        )
    ]
    if judged:
        stages.append(StagePipelineConfig(
            stage_id=1, model_stage="response_judge",
            execution_type=StageExecutionType.LLM_AR,
            input_sources=(0,), owns_tokenizer=True, engine_output_type="text",
            model_arch="ResponseJudgeQwen3ForCausalLM",
            custom_process_input_func=f"{_BRIDGE}.asr2judge_with_context",
            sampling_constraints={"detokenize": True},
        ))
    stages.extend((
        StagePipelineConfig(
            stage_id=llm, model_stage="aura",  # legacy duplex adapter role only
            execution_type=StageExecutionType.LLM_AR,
            input_sources=(llm - 1,), final_output=True, final_output_type="text",
            owns_tokenizer=True, requires_multimodal_data=False,
            engine_output_type="text", model_arch="Qwen3ForCausalLM",
            custom_process_input_func=f"{_BRIDGE}.judge2llm" if judged else f"{_BRIDGE}.asr2llm",
            supports_native_mrv2_data_plane=True, supports_duplex_mrv2=True,
            sampling_constraints={"detokenize": True},
        ),
        StagePipelineConfig(
            stage_id=talker, model_stage="qwen3_tts",
            execution_type=StageExecutionType.LLM_AR,
            input_sources=(llm,), owns_tokenizer=True, engine_output_type="latent",
            model_arch="Qwen3TTSTalkerForConditionalGeneration",
            custom_process_input_func=_TTS_INPUT,
            custom_process_next_stage_input_func=f"{_TTS}.talker2code2wav_full_payload",
            async_chunk_process_next_stage_input_func=f"{_TTS}.talker2code2wav_async_chunk",
            supports_native_mrv2_data_plane=True, supports_duplex_mrv2=True,
            recompute_preemption="fail",
            sampling_constraints={"detokenize": False, "stop_token_ids": [2150]},
        ),
        StagePipelineConfig(
            stage_id=code2wav, model_stage="code2wav",
            execution_type=StageExecutionType.LLM_GENERATION,
            input_sources=(talker,), final_output=True, final_output_type="audio",
            engine_output_type="audio", model_arch="Qwen3TTSCode2Wav",
            sync_process_input_func=f"{_TTS}.talker2code2wav_token_only",
            supports_native_mrv2_data_plane=True, supports_duplex_mrv2=True,
            sampling_constraints={"detokenize": True},
            extras={"tts_args": {"max_instructions_length": 500}},
            requires_full_payload_input=True,
        ),
    ))
    return PipelineConfig(
        model_type="omniduplex_cascade_judged" if judged else "omniduplex_cascade",
        default_deploy_config_name=None,
        model_arch="Qwen3ASRForConditionalGeneration",
        duplex_plugin="omniduplex_native.cascade.CascadeDuplexPlugin",
        stages=tuple(stages),
    )
