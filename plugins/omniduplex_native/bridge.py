"""Audio-only cascade adapters; preserve upstream judge and history ownership."""
from vllm_omni.engine.duplex.response_judge import after_judge, judge_input
from vllm_omni.model_executor.stage_input_processors.aura_omni import asr2aura, _judge_transcript
from omniduplex_native.judge_context import contextual_transcript, ensure_non_thinking_prefix


def asr2llm(source_outputs, prompt=None, requires_multimodal_data=False):
    inputs = asr2aura(source_outputs, prompt, requires_multimodal_data=False)
    for item in inputs:
        item["prompt"] = ensure_non_thinking_prefix(item["prompt"])
    return inputs


def _contextual_judge_transcript(source_output, src_prompt):
    transcript = _judge_transcript(source_output, src_prompt)
    if not transcript.strip():
        # Preserve upstream empty-transcript fail-open, including tool followups.
        return transcript
    info = src_prompt.get("additional_information") or {}
    session_id = info.get("session_id") or info.get("aura_session_id")
    messages = ()
    if info.get("aura_duplex") and isinstance(session_id, str) and session_id:
        from vllm_omni.model_executor.models.aura_omni.duplex.history import get_or_create_session_history
        messages = tuple(get_or_create_session_history(session_id).messages)
    return contextual_transcript(transcript, messages)


asr2judge_with_context = judge_input(_contextual_judge_transcript)
judge2llm = after_judge(asr2llm)
