"""Public realtime JSON protocol. Never derive a network target from a frame."""

import json
import os

from .api_route_proof import (
    ROUTE_FIELD, ASR_ROUTE_FIELD, ASR_ACK_FIELD, TTS_ROUTE_FIELD, TTS_WIRE_PARAMETERS, TTS_ACK_FIELD, LOCAL_ASR_PROOF, LOCAL_ASR_ACK, redact,
)

from .stage_io_wire import has_private, strip_private

LOCAL_MODELS_FIELD = "omniduplex_local_models"
LLM_ACK_FIELD = "omniduplex_llm_bound_route"
SEMANTIC_INTERRUPT = "omniduplex_semantic_interrupt"
PUBLIC_MODEL = "cascade"
def _local_model(name, models):
    value = os.environ.get(name, models[0])
    if value not in models:
        raise ValueError(f"unsupported {name}")
    return value


NATIVE_MODEL = _local_model("OMNI_LOCAL_ASR_MODEL", (
    "Qwen/Qwen3-ASR-0.6B", "Qwen/Qwen3-ASR-1.7B"))
NATIVE_TTS_MODEL = _local_model("OMNI_LOCAL_TTS_MODEL", (
    "Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice", "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"))


def validate_local_tts_style(value):
    if isinstance(value, str) and value.strip():
        from omniduplex_native.api_tts_profile import local_tts_supports_instructions
        if not local_tts_supports_instructions(NATIVE_TTS_MODEL):
            raise ValueError("unsupported_local_tts_instructions")
AURA_MODEL = "aura"
from .e2e_session import MODEL as E2E_MODEL, NATIVE_MODEL as E2E_NATIVE_MODEL
NATIVE_MODELS = {PUBLIC_MODEL: NATIVE_MODEL, AURA_MODEL: "aurateam/AURA_2", E2E_MODEL: E2E_NATIVE_MODEL}
CLIENT_EVENTS = {
    "input_audio_buffer.append", "input_audio_buffer.commit", "input_audio_buffer.clear",
    "output_audio_buffer.clear", "conversation.item.create", "conversation.item.truncate",
    "conversation.item.delete", "response.create", "response.cancel", "session.update",
    "session.close", "session.heartbeat", "playback.ack", "playback.interrupted",
    "playback.quality", "client.audio_processing",
}
SESSION_FIELDS = {
    "model", "instructions", "modalities", "tools", "tool_choice", "temperature",
    "max_tokens", "input_audio_format", "output_audio_format", "sample_rate_hz", "audio",
    "overlap_policy", "turn_detection", "playback_commit_policy", "extra_body",
}
EXTRA_FIELDS = {
    "auto_response", "cascade_max_tool_rounds", "cascade_history_turns", "top_p", "top_k",
    "min_p", "presence_penalty", "repetition_penalty", "tool_result_timeout_s",
    "tts_task_type", "tts_speaker", "tts_language", "tts_instruct", "tts_parameters",
}


def _validate_managed_sampling(profile, values):
    # Keep the public wire codec importable without Console data/schema dependencies.
    # A managed Gateway grant explicitly supplies the selected model profile.
    from .model_schema import validate_sampling_values
    validate_sampling_values(profile, values)


def pending_semantic_commit(event):
    details = event.get("event")
    return (event["type"] == "input_audio_buffer.committed" and isinstance(details, dict)
            and details.get("semantic_interrupt_pending") is True)


def parse_event(raw: str) -> dict:
    event = json.loads(raw)
    if not isinstance(event, dict) or not isinstance(event.get("type"), str):
        raise ValueError("invalid_event")
    return event


def to_native(raw: str, model: str = PUBLIC_MODEL, policy=None, observer=None, *, internal_route=None, hosted_llm=False) -> str:
    return native_event(parse_event(raw), model, policy, observer, internal_route=internal_route, hosted_llm=hosted_llm)


def native_event(event: dict, model: str = PUBLIC_MODEL, policy=None, observer=None, *, internal_route=None, hosted_llm=False, semantic_allowed=False, playground_text_input=False, playground_voice_input=False, semantic_route=False, llm_profile=None, hotpath=None) -> str:
    kind = event["type"]
    if model == E2E_MODEL:
        raise ValueError("e2e_voice_session_required")
    if kind not in CLIENT_EVENTS or has_private(event):
        raise ValueError("unsupported_event")
    if kind == "session.update":
        session = event.get("session")
        fields = SESSION_FIELDS | ({"max_response_output_tokens"} if model == AURA_MODEL else set())
        sdk_options = model == PUBLIC_MODEL and policy is not None and policy.sdk_options
        if sdk_options:
            fields = fields | {"input_modalities"}
        extra_fields = EXTRA_FIELDS | ({"aura_history_turns", "aura_max_tool_rounds"} if model == AURA_MODEL else set())
        if (event.keys() - {"type", "event_id", "session"} or not isinstance(session, dict)
                or session.keys() - fields or session.get("model", model) != model):
            raise ValueError("invalid_session")
        if session.get("overlap_policy") == "semantic_interrupt" and not sdk_options:
            # Only the gateway-authenticated initial text Playground handshake
            # can request this override without a microphone VAD configuration.
            if not (playground_text_input and model == PUBLIC_MODEL and semantic_route
                    and policy is not None and policy.defaults.allow_override):
                raise ValueError("unsupported_options")
        extra = session.get("extra_body", {})
        if semantic_allowed and model == PUBLIC_MODEL:
            extra_fields = extra_fields | {SEMANTIC_INTERRUPT}
        if hosted_llm:
            extra_fields = extra_fields - {"top_k", "min_p", "repetition_penalty"}
        if not isinstance(extra, dict) or extra.keys() - extra_fields:
            raise ValueError("unsupported_options")
        if llm_profile is not None:
            _validate_managed_sampling(llm_profile, {**extra, **{key:session[key] for key in ("temperature","max_tokens") if key in session}})
        if SEMANTIC_INTERRUPT in extra:
            turn = session.get("turn_detection")
            if (extra[SEMANTIC_INTERRUPT] is not True or session.get("overlap_policy") != "listen_only"
                    or not isinstance(turn, dict) or turn.get("interrupt_response") is not False
                    or turn.get("create_response") is not True
                    or turn.get("type") not in ("server_vad", "semantic_vad")):
                raise ValueError("invalid_semantic_interrupt")
        if "tts_parameters" in extra:
            params = extra["tts_parameters"]
            if (model != "cascade" or not isinstance(params, dict) or len(params) > 20
                    or any(len(k) > 32 or type(v) not in (str, int, float, bool)
                           or isinstance(v, str) and len(v) > 1000 for k, v in params.items())):
                raise ValueError("invalid_tts_parameters")
        tools = session.get("tools", [])
        if not isinstance(tools, list) or any(
            not isinstance(tool, dict) or tool.get("type") != "function"
            or tool.keys() - {"type", "name", "description", "parameters", "strict"}
            for tool in tools
        ):
            raise ValueError("unsupported_tools")
        session["model"] = NATIVE_MODELS[model]
    elif kind == "response.create":
        if event.keys() - {"type", "event_id", "response"} or event.get("response", {}) != {}:
            raise ValueError("unsupported_response_options")
    elif event.keys() & {"session", "model", "tools", "extra_body", "response"}:
        raise ValueError("unexpected_options")
    if policy is not None:
        policy.apply(event, playground_text_input=playground_text_input,
                     playground_voice_input=playground_voice_input, semantic_route=semantic_route)
    if kind == "session.update" and llm_profile is not None:
        session = event["session"]
        _validate_managed_sampling(llm_profile, {**session.get("extra_body", {}), **{key:session[key] for key in ("temperature","max_tokens") if key in session}})
    if internal_route is not None and kind == 'session.update':
        internal_route(event)
    if observer is not None and kind == "conversation.item.create":
        observer(event)
    # Reserialize the validated object so duplicate keys cannot be reinterpreted upstream.
    return (hotpath.call("upload_native_json_encode",json.dumps,event,allow_nan=False,separators=(",", ":"))
            if hotpath is not None else json.dumps(event, allow_nan=False, separators=(",", ":")))


_MEDIA_DELTAS = frozenset(("response.output_audio.delta", "response.output_audio_transcript.delta"))
_PRIVATE_DELTA_SNAPSHOTS = frozenset(("stage_metrics", "omniduplex_request_trace"))


def _compact_native_snapshot(container):
    """Copy only the metadata path; the server observer keeps the full event."""
    if not isinstance(container, dict):
        return container
    native = container.get("vllm_omni")
    if not isinstance(native, dict) or not _PRIVATE_DELTA_SNAPSHOTS.intersection(native):
        return container
    return {**container, "vllm_omni": {
        key: value for key, value in native.items() if key not in _PRIVATE_DELTA_SNAPSHOTS
    }}


def _compact_media_delta(event):
    if event.get("type") not in _MEDIA_DELTAS:
        return event
    # Public provenance has several canonical locations. Keep every other
    # metadata field, including conflicting references, for client validation.
    compact = _compact_native_snapshot(event)
    metadata = event.get("metadata")
    projected = _compact_native_snapshot(metadata)
    if projected is not metadata:
        compact = {**compact, "metadata": projected}
    response = event.get("response")
    if isinstance(response, dict):
        metadata = response.get("metadata")
        projected = _compact_native_snapshot(metadata)
        if isinstance(metadata, dict):
            duplex = metadata.get("duplex_event")
            clean_duplex = _compact_native_snapshot(duplex)
            if clean_duplex is not duplex:
                projected = {**projected, "duplex_event": clean_duplex}
        if projected is not metadata:
            compact = {**compact, "response": {**response, "metadata": projected}}
    return compact


def to_public(raw: str, model: str = PUBLIC_MODEL, observer=None, *, parsed_audio=None) -> str:
    if model == 'cascade' and 'odr1_' in raw:
        raw = redact(raw)
        parsed_audio = None
    # Gateway has already parsed and checked the exact audio delta. Do not
    # decode the same large Base64 JSON frame again on the event loop. All
    # other events, including any route proof redaction, take the normal path.
    event = parsed_audio if (isinstance(parsed_audio, dict) and
                             parsed_audio.get("type") == "response.output_audio.delta") else parse_event(raw)
    if has_private(event):
        strip_private(event)
        raw = json.dumps(event, allow_nan=False, separators=(",", ":"))
    if observer is not None:
        observer(event)
    # Keep collection/MCP and terminal snapshots untouched. Only the public
    # high-frequency media deltas omit the heavy internal snapshots.
    compact = _compact_media_delta(event)
    if compact is not event:
        return json.dumps(compact, allow_nan=False, separators=(",", ":"))
    if event["type"].startswith("session."):
        for obj in (event, event.get("session")):
            if isinstance(obj, dict):
                if "model" in obj:
                    obj["model"] = model
                if isinstance(obj.get("extra_body"), dict):
                    obj["extra_body"].pop("omniduplex_text_overlap", None)
                    obj["extra_body"].pop(ROUTE_FIELD, None)
                    obj["extra_body"].pop(ASR_ROUTE_FIELD, None)
                    obj["extra_body"].pop(ASR_ACK_FIELD, None)
                    obj["extra_body"].pop(LOCAL_ASR_PROOF, None)
                    obj["extra_body"].pop(LOCAL_ASR_ACK, None)
                    obj["extra_body"].pop(LLM_ACK_FIELD, None)
                    obj["extra_body"].pop(TTS_ROUTE_FIELD, None)
                    obj["extra_body"].pop(TTS_WIRE_PARAMETERS, None)
                    obj["extra_body"].pop(TTS_ACK_FIELD, None)
                obj.pop("omniduplex_console_turn_detection", None)
                obj.pop(LOCAL_MODELS_FIELD, None)
                obj.pop(ROUTE_FIELD, None)
                obj.pop(ASR_ROUTE_FIELD, None)
                obj.pop(ASR_ACK_FIELD, None)
                obj.pop(LOCAL_ASR_PROOF, None)
                obj.pop(LOCAL_ASR_ACK, None)
                obj.pop(LLM_ACK_FIELD, None)
                obj.pop(TTS_ROUTE_FIELD, None)
                obj.pop(TTS_WIRE_PARAMETERS, None)
                obj.pop(TTS_ACK_FIELD, None)
        return json.dumps(event, allow_nan=False, separators=(",", ":"))
    return raw
