"""Experimental audio-only text cascade using upstream AURA turn-commit primitives.

No engine or wire changes. The upstream AURA text/TTS bridge is reused only
where compatible with Qwen3 ChatML. Never inject AURA-specific silent token IDs
into the ordinary text model.
"""
from dataclasses import replace

from vllm_omni.config.pipeline_registry import register_pipeline
from vllm_omni.model_executor.models.aura_omni.pipeline import AURA_OMNI_PIPELINE
from vllm_omni.model_executor.models.aura_omni.duplex.plugin import AuraDuplexPlugin

DEFAULT_PROMPT = "You are a helpful voice assistant. Answer the latest user question concisely and naturally."

def build_pipeline(judged=False):
    base = AURA_OMNI_PIPELINE
    if judged:
        from vllm_omni.model_executor.models.aura_omni.pipeline import AURA_OMNI_JUDGED_PIPELINE
        base = AURA_OMNI_JUDGED_PIPELINE
    stages = list(base.stages)
    if judged:
        stages[1] = replace(stages[1], custom_process_input_func="omniduplex_native.bridge.asr2judge_with_context")
    index = 2 if judged else 1
    stages[index] = replace(
        stages[index],
        # Preserve upstream role name for AuraStageLayout; weights are a text LLM.
        model_stage="aura",
        model_arch="Qwen3ForCausalLM",
        requires_multimodal_data=False,
        custom_process_input_func="omniduplex_native.bridge.judge2llm" if judged else "omniduplex_native.bridge.asr2llm",
    )
    return replace(base,
        model_type="omniduplex_cascade_judged" if judged else "omniduplex_cascade",
        default_deploy_config_name=None,
        duplex_plugin="omniduplex_native.cascade.CascadeDuplexPlugin",
        stages=tuple(stages))

def register():
    register_pipeline(build_pipeline())
    register_pipeline(build_pipeline(judged=True))

class CascadeDuplexPlugin(AuraDuplexPlugin):
    plugin_id = "omniduplex_cascade"

    def capabilities(self, *, max_sessions):
        return replace(super().capabilities(max_sessions=max_sessions),
                       required_input_modalities=frozenset({"audio"}),
                       optional_input_modalities=frozenset(),
                       supports_concurrent_turn_requests=False)

    def configure_sampling_params(self, *, runtime_config, defaults):
        # Keep native ASR/TTS sampling as configured in YAML; no AURA silent IDs.
        return tuple(defaults)

    def decide_output(self, **kwargs):
        # Delegate only the official judge decision, never AURA silent IDs.
        if self.stages.judge is not None and kwargs.get("stage_id") == self.stages.judge:
            return super().decide_output(**kwargs)
        return None

    async def prepare_runtime_config(self, config, *, model_config):
        runtime = await super().prepare_runtime_config(config, model_config=model_config)
        if not config.instructions and not (config.extra_body or {}).get("aura_system_prompt"):
            runtime["aura_system_prompt"] = runtime["instructions"] = DEFAULT_PROMPT
        return runtime

    def plan_append(self, **kwargs):
        payload = kwargs.get("payload")
        if isinstance(payload, dict) and payload.get("video_frames"):
            raise ValueError("Cascade supports audio only")
        return super().plan_append(**kwargs)

    def release_concurrent_turn_requests(self, **kwargs):
        return False

    def plan_partial_stage_output(self, orchestrator, stage_id, replica_id, output, req_state):
        # Tool turns must not leak partial action syntax to speech. The upstream
        # sentence bridge understands its own XML tool markup.
        return super().plan_partial_stage_output(orchestrator, stage_id, replica_id, output, req_state)
