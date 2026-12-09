"""ASR to ordinary Qwen3 text prompt. Reuse upstream history / ChatML bridge."""
from vllm_omni.model_executor.stage_input_processors.aura_omni import asr2aura

def asr2llm(source_outputs, prompt=None, requires_multimodal_data=False):
    inputs = asr2aura(source_outputs, prompt, requires_multimodal_data=False)
    for item in inputs:
        # Qwen3 non-thinking mode via its ChatML template convention.
        item["prompt"] += "<think>\n\n</think>\n\n"
    return inputs

from vllm_omni.engine.duplex.response_judge import after_judge
judge2llm = after_judge(asr2llm)
