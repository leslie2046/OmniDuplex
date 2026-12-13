"""Build native AURA text turns without synthesizing an ASR input."""
from dataclasses import replace
from collections.abc import Mapping

from omniduplex_native.aura_options import trim_history


def plan_typed_turn(plugin, *, request_id, fence, session_config, runtime_config, payload):
    from vllm_omni.engine.duplex.contracts import DuplexAppendPlan
    from vllm_omni.engine.duplex.plugin import DuplexRuntimeConfigError, duplex_text_history
    from vllm_omni.model_executor.models.aura_omni.control_tokens import AURA_V2
    from vllm_omni.model_executor.models.aura_omni.duplex.history import get_or_create_session_history
    from vllm_omni.model_executor.models.aura_omni.duplex.tools_utils import build_tools_block
    from vllm_omni.model_executor.stage_input_processors.aura_omni import _aura_prompt

    sources = set(payload.get("_omniduplex_aura_typed", ()))
    conversation = session_config.get("conversation", [])
    ids = session_config.get("conversation_item_ids", ())
    source_ids = session_config.get("conversation_user_source_ids", {})
    selected = [msg for item_id, msg in zip(ids, conversation)
                if msg.get("role") == "user" and source_ids.get(item_id) in sources]
    text = "\n".join(t.strip() for role, t in duplex_text_history(selected)
                     if role == "user" and t.strip())
    if not text:
        raise DuplexRuntimeConfigError("No committed text input for AURA")

    history = get_or_create_session_history(fence.session_id)
    # Prepare on a copy; commit the pending user only once the stage accepts.
    candidate = replace(history, messages=[dict(m) for m in history.messages])
    trim_history(candidate, runtime_config.get("aura_history_turns"))
    candidate.begin_user_turn(text)
    videos = candidate.retained_videos()
    mm = {"video": videos} if videos else {}
    two_token = bool(runtime_config.get("aura_two_token", plugin._profile is AURA_V2))
    info = {
        "aura_system_prompt": runtime_config.get("aura_system_prompt", plugin._default_system_prompt()),
        "aura_session_id": fence.session_id, "session_id": fence.session_id,
        "epoch": fence.epoch, "turn_id": fence.turn_id,
        "aura_duplex": True, "aura_two_token": two_token,
        "aura_history_turns": runtime_config.get("aura_history_turns"),
        "is_speech": False,
        "tts_task_type": runtime_config.get("tts_task_type", "CustomVoice"),
        "tts_language": runtime_config.get("tts_language", "Chinese"),
        "tts_speaker": runtime_config.get("tts_speaker", "Vivian"),
    }
    for key in ("tts_instruct", "tts_ref_audio", "tts_ref_text", "tts_x_vector_only_mode", "aura_tools"):
        if key in runtime_config:
            info[key] = runtime_config[key]
    prompt = {"prompt": _aura_prompt(str(info["aura_system_prompt"]), text, {},
                                    history_prefix=candidate.render_prefix(think_prefix=two_token),
                                    two_token=two_token, tools_block=build_tools_block(info.get("aura_tools") or [])),
              "additional_information": info,
              "_aura_tool_pending_consumed": True, "_aura_tool_rounds": 0}
    if mm:
        prompt["multi_modal_data"] = mm
    staged = plugin._omniduplex_typed_history
    for key in [key for key, value in staged.items() if value[0] == fence.session_id]:
        del staged[key]
    staged[request_id] = (fence.session_id, candidate)
    return DuplexAppendPlan(prompt=prompt)


def commit_typed_turn(plugin, request_id):
    from vllm_omni.model_executor.models.aura_omni.duplex.history import get_or_create_session_history
    staged = plugin._omniduplex_typed_history.pop(request_id, None)
    if staged is None:
        return False
    session_id, candidate = staged
    history = get_or_create_session_history(session_id)
    history.messages = candidate.messages
    history.pending_user = candidate.pending_user
    history.pending_video = candidate.pending_video
    return True
