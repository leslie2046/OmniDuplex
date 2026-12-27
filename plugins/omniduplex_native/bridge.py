"""Native ASR/Judge/LLM/Talker bridges; no model-specific duplex inheritance."""
from vllm_omni.engine.duplex.response_judge import after_judge, judge_input, JudgeSpec, _chat_rejects
from vllm_omni.inputs.data import OmniTokensPrompt
from vllm_omni.model_executor.models.qwen3_tts.prompt_embeds_builder import Qwen3TTSPromptEmbedsBuilder
from vllm.tokenizers import cached_tokenizer_from_config
from omniduplex_native.text import qwen_asr_text, output_text, render_prompt, speech_prefix, DEFAULT_PROMPT
from omniduplex_native.judge_context import contextual_transcript
from omniduplex_native.prompt import native_prompt
from omniduplex_native.api_profile import enabled as api_stage_enabled, api_prompt, shared
from omniduplex_native.api_routes import ROUTE_INFO
from omniduplex_native.tts_stream import condition
from omniduplex_native.tts_text import spoken_text
from omniduplex_native.stage_io import ENABLED, PROMPT_FIELDS


def source_prompts(outputs, prompt):
    prompts = prompt if isinstance(prompt, list) else [prompt] * len(outputs)
    return zip(outputs, prompts)


def transcript(output, prompt):
    info = (prompt or {}).get("additional_information") or {}
    if info.get('streaming_asr_text'):
        return str(info['streaming_asr_text'])
    if info.get("is_speech") is False:
        return ""
    return qwen_asr_text(output_text(output))


def judge_transcript(output, prompt):
    return contextual_transcript(transcript(output, prompt),
                                 (prompt.get("additional_information") or {}).get("cascade_history", []))


def asr2llm(source_outputs, prompt=None, requires_multimodal_data=False, *, target_model_config):
    tokenizer = None
    result = []
    for output, source in source_prompts(source_outputs, prompt):
        info = dict((source or {}).get("additional_information") or {})
        history = list(info.get("cascade_history", []))
        text = transcript(output, source)
        if not text:
            continue
        history.append({"role": "user", "content": text})
        if api_stage_enabled() or (shared() and ROUTE_INFO in info):
            result.append(api_prompt(info, history))
        else:
            if tokenizer is None:
                tokenizer = cached_tokenizer_from_config(target_model_config)
            capture = [] if info.get(ENABLED) is True else None
            prompt_text = native_prompt(tokenizer, info.get("instructions", DEFAULT_PROMPT), history,
                                        info.get("cascade_tools", []), budget=int(info["cascade_prompt_budget"]),
                                        history_turns=info.get("cascade_history_turns"), capture=capture)
            result.append({"prompt": prompt_text, "additional_information": info,
                           **({PROMPT_FIELDS: capture} if capture else {})})
    return result


asr2judge_with_context = judge_input(judge_transcript)
_batch_judge2llm = after_judge(asr2llm)


def judge2llm(source_outputs, prompt=None, requires_multimodal_data=False, streaming_context=None, *, target_model_config):
    result = []
    for output, source in source_prompts(source_outputs, prompt):
        info = (source or {}).get('additional_information') or {}
        if info.get('streaming_asr_text'):
            spec = JudgeSpec('chat_yes_no', {'reject_label': info.get('streaming_asr_reject_label', 'NO')})
            if not _chat_rejects(spec, output):
                result.extend(asr2llm([output], source, requires_multimodal_data, target_model_config=target_model_config))
        else:
            result.extend(_batch_judge2llm([output], source, requires_multimodal_data, streaming_context, target_model_config=target_model_config))
    return result


def llm2tts(source_outputs, prompt=None, requires_multimodal_data=False, *, target_model_config):
    result = []
    for output, source in source_prompts(source_outputs, prompt):
        info = (source or {}).get("additional_information") or {}
        text = speech_prefix(output_text(output)).rstrip()
        if not getattr(output, "omniduplex_input_ids", None):
            text = spoken_text(text)
        if not text:
            continue
        result.append(talker_prompt(text, info, target_model_config, output))
    return result


def talker_prompt(text, info, target_model_config, output=None):
    tokenizer = cached_tokenizer_from_config(target_model_config)
    config = target_model_config.hf_config.talker_config
    speaker = str(info.get("tts_speaker", "Vivian")).strip().lower()
    if speaker not in {str(key).lower() for key in (getattr(config, "spk_id", {}) or {})}:
        raise ValueError("Unsupported Qwen3-TTS speaker: " + speaker)
    tts = {"task_type": ["CustomVoice"], "language": [info.get("tts_language", "Chinese")],
           "speaker": [speaker], "instruct": [info.get("tts_instruct", "")], "text": [text]}
    condition(tts, output)
    length = Qwen3TTSPromptEmbedsBuilder.estimate_prompt_len_from_additional_information(
        additional_information=tts, task_type="CustomVoice",
        tokenize_prompt=lambda text: tokenizer.encode(text, add_special_tokens=True),
        codec_language_id=getattr(config, "codec_language_id", None),
        spk_is_dialect=getattr(config, "spk_is_dialect", None))
    return OmniTokensPrompt(prompt_token_ids=[0] * max(1, length),
                            additional_information=tts, model_intermediate_buffer=dict(tts))
