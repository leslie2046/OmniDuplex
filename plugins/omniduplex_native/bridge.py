"""Native ASR/Judge/LLM/Talker bridges; no model-specific duplex inheritance."""
from vllm_omni.engine.duplex.response_judge import after_judge, judge_input, JudgeSpec, _chat_rejects
from vllm_omni.inputs.data import OmniTokensPrompt
from vllm_omni.model_executor.models.qwen3_tts.prompt_embeds_builder import Qwen3TTSPromptEmbedsBuilder
from vllm.tokenizers import cached_tokenizer_from_config
from omniduplex_native.text import clean_asr, output_text, render_prompt, speech_prefix, DEFAULT_PROMPT
from omniduplex_native.judge_context import contextual_transcript
from omniduplex_native.prompt import native_prompt
from omniduplex_native.api_profile import enabled as api_stage_enabled, api_prompt
from omniduplex_native.sentence_stream import PARTIAL, CLOSE, LAST
from vllm_omni.data_entry_keys import JOYAI_FINISH_ON_NEXT_STOP_KEY


def source_prompts(outputs, prompt):
    prompts = prompt if isinstance(prompt, list) else [prompt] * len(outputs)
    return zip(outputs, prompts)


def transcript(output, prompt):
    info = (prompt or {}).get("additional_information") or {}
    if info.get('streaming_asr_text'):
        return str(info['streaming_asr_text'])
    if info.get("is_speech") is False:
        return ""
    return clean_asr(output_text(output))


def judge_transcript(output, prompt):
    return contextual_transcript(transcript(output, prompt),
                                 (prompt.get("additional_information") or {}).get("cascade_history", []))


def asr2llm(source_outputs, prompt=None, requires_multimodal_data=False, *, target_model_config):
    tokenizer = None if api_stage_enabled() else cached_tokenizer_from_config(target_model_config)
    result = []
    for output, source in source_prompts(source_outputs, prompt):
        info = dict((source or {}).get("additional_information") or {})
        history = list(info.get("cascade_history", []))
        text = transcript(output, source)
        if not text:
            continue
        history.append({"role": "user", "content": text})
        if api_stage_enabled():
            result.append(api_prompt(info, history))
        else:
            result.append({"prompt": native_prompt(tokenizer, info.get("instructions", DEFAULT_PROMPT), history,
                                                  info.get("cascade_tools", []), budget=int(info["cascade_prompt_budget"]),
                                                  history_turns=info.get("cascade_history_turns")),
                           "additional_information": info})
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
    tokenizer = cached_tokenizer_from_config(target_model_config)
    config = target_model_config.hf_config.talker_config
    result = []
    for output, source in source_prompts(source_outputs, prompt):
        info = (source or {}).get("additional_information") or {}
        partial, close, last = (bool(info.get(key)) for key in (PARTIAL, CLOSE, LAST))
        text = "" if close else (output_text(output) if partial else speech_prefix(output_text(output))).strip()
        if not text and not close:
            continue
        speaker = str(info.get("tts_speaker", "Vivian")).strip().lower()
        if speaker not in {str(key).lower() for key in (getattr(config, "spk_id", {}) or {})}:
            raise ValueError("Unsupported Qwen3-TTS speaker: " + speaker)
        tts = {"task_type": ["CustomVoice"], "language": [info.get("tts_language", "Chinese")],
               "speaker": [speaker], "instruct": [info.get("tts_instruct", "")], "text": [text]}
        length = 1 if close else Qwen3TTSPromptEmbedsBuilder.estimate_prompt_len_from_additional_information(
            additional_information=tts, task_type="CustomVoice",
            tokenize_prompt=lambda text: tokenizer.encode(text, add_special_tokens=True),
            codec_language_id=getattr(config, "codec_language_id", None),
            spk_is_dialect=getattr(config, "spk_is_dialect", None))
        if partial and not close:
            tts["meta"] = {"replace_streaming_prompt": True,
                           "replace_runtime_additional_information": True,
                           "talker_prefill_offset": 0, "talker_text_offset": 0}
            if last:
                tts["meta"][JOYAI_FINISH_ON_NEXT_STOP_KEY] = True
            tts["embed"] = {"prefill": []}
            tts["hidden_states"] = {"trailing_text": []}
        result.append(OmniTokensPrompt(prompt_token_ids=[0] * max(1, length),
                                      additional_information=tts, model_intermediate_buffer=dict(tts)))
    return result
