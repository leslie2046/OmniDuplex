"""Independent turn-commit Cascade using the framework-owned Duplex contracts."""
import base64
import json
from collections.abc import Mapping
import numpy as np
from vllm_omni.config.pipeline_registry import register_pipeline
from vllm_omni.engine.duplex.config import DuplexCapabilities
from vllm_omni.engine.duplex.contracts import DuplexAppendPlan, DuplexOutputAction, DuplexOutputDecision, ToolCallAbandonReason
from vllm_omni.engine.duplex.plugin import DefaultDuplexModelSessionState, DuplexModelPlugin, DuplexRuntimeConfigError, duplex_text_history
from vllm_omni.engine.duplex.response_judge import judge_rejects
from omniduplex_native.topology import build_pipeline
from omniduplex_native.pcm import CommitBuffer
from omniduplex_native.text import DEFAULT_PROMPT, clean_asr, output_text, render_prompt, speech_prefix
from omniduplex_native.projection import CascadeDataPlane

TTS_KEYS = ("tts_speaker", "tts_language", "tts_instruct")
PRIVATE = frozenset({"cascade_batch", "cascade_results", "cascade_exchanges"})


def register():
    register_pipeline(build_pipeline())
    register_pipeline(build_pipeline(judged=True))


class CascadeDuplexPlugin(DuplexModelPlugin):
    plugin_id = "omniduplex_cascade"
    private_runtime_config_keys = PRIVATE
    abandoned_tool_call_reasons = frozenset({ToolCallAbandonReason.TIMEOUT})

    def __init__(self, encode_audio):
        super().__init__(encode_audio)
        self.llm = 1
        self.judge = None
        self.data_plane = CascadeDataPlane(encode_audio)

    def configure_pipeline(self, pipeline_config):
        super().configure_pipeline(pipeline_config)
        roles = {s.model_stage: s.stage_id for s in pipeline_config.stages}
        self.llm = roles["llm"]
        self.judge = roles.get("response_judge")
        self.data_plane.configure(self.llm, roles["code2wav"])

    def create_session_state(self):
        return DefaultDuplexModelSessionState(audio_buffer=CommitBuffer())

    def capabilities(self, *, max_sessions):
        return DuplexCapabilities(
            supports_input_append=True, supports_replace_latest_chunk=False,
            supports_reencode_context=True, supports_turn_commit_only=True,
            supports_text_only_turn=True, required_input_modalities=frozenset({"audio"}),
            optional_input_modalities=frozenset({"text"}), supports_independent_io_streams=True,
            supports_realtime_endpoint=True, supports_multi_session=max_sessions > 1,
            supports_multi_session_same_replica=max_sessions > 1, supports_session_lease=True,
            supports_session_resume=True, session_admission_mode="engine_managed",
            tool_mode="declared", function_call_output_continuation="client_response_create",
            max_tools=32, clears_function_call_block_on_user_commit=True,
            adapter_patterns=["turn_commit"], signal_sources=["client_event", "server_policy"],
            stage_handoff_transport="stage_connector", target_barge_in_latency_ms=None)

    def configure_sampling_params(self, *, runtime_config, defaults):
        return tuple(defaults)

    async def prepare_runtime_config(self, config, *, model_config):
        return self.runtime_config_for_update(config, {})

    def runtime_config_for_update(self, config, current):
        updated = dict(current)
        extra = config.extra_body or {}
        if extra.get("tts_task_type", "CustomVoice") != "CustomVoice":
            raise DuplexRuntimeConfigError("Cascade currently supports CustomVoice TTS only")
        updated["instructions"] = config.instructions or current.get("instructions") or DEFAULT_PROMPT
        for key, default in zip(TTS_KEYS, ("Vivian", "Chinese", "")):
            updated[key] = extra.get(key, current.get(key, default))
        if "realtime_tools" in extra:
            raw = extra["realtime_tools"] or []
            updated["tools"] = [{"type": "function", "function": {k: t[k] for k in ("name", "description", "parameters") if k in t}}
                                for t in raw if t.get("type") == "function" and isinstance(t.get("name"), str)]
        return updated

    def input_stage_id(self, payload):
        return 0 if isinstance(payload, Mapping) and payload.get("audio") else self.llm

    def plan_append(self, *, request_id, fence, session_config, runtime_config, seq, turn_seq, payload, final, sampling_params):
        if not final or not isinstance(payload, Mapping) or payload.get("video_frames"):
            raise DuplexRuntimeConfigError("Cascade requires a committed audio or text turn")
        audio = payload.get("audio")
        history = [{"role": role, "content": text} for role, text in
                   duplex_text_history(session_config.get("conversation", []))
                   if role in ("user", "assistant") and text.strip()]
        # Bound complete user-led turns, not an arbitrary message suffix.
        starts = [i for i, msg in enumerate(history) if msg["role"] == "user"]
        history = history[starts[-8] if len(starts) >= 8 else starts[0]:] if starts else []
        exchanges = []
        # A new speech or typed turn retires prior tool outputs. A bare create
        # with a completed batch continues directly at the LLM stage.
        continuing = not audio and self.has_pending_tool_followup(runtime_config)
        if continuing:
            pending = {r["call_id"]: r for r in runtime_config["cascade_results"]}
            exchanges = [*runtime_config.get("cascade_exchanges", []),
                         [pending[key] for key in runtime_config["cascade_batch"]]]
        tools = runtime_config.get("tools", [])
        if len(exchanges) >= 5:
            tools = []
        info = {"instructions": runtime_config["instructions"], "cascade_history": history,
                "cascade_tools": tools, **{key: runtime_config[key] for key in TTS_KEYS}}
        self.data_plane.set_request(request_id, session_config.get("modalities", ["text", "audio"]),
                                    tools)
        if audio:
            if payload.get("format") != "pcm_f32le" or payload.get("sample_rate_hz") != 16000:
                raise DuplexRuntimeConfigError("Expected normalized 16 kHz float32 PCM")
            samples = np.frombuffer(base64.b64decode(audio, validate=True), dtype="<f4").copy()
            if not samples.size or not np.isfinite(samples).all():
                raise DuplexRuntimeConfigError("Invalid PCM")
            info["is_speech"] = bool(payload.get("is_speech", True))
            if isinstance(payload.get("realtime_item_id"), str):
                info["realtime_item_id"] = payload["realtime_item_id"]
            prompt = {"prompt": "<|im_start|>user\n<|audio_start|><|audio_pad|><|audio_end|>Please transcribe this speech.<|im_end|>\n<|im_start|>assistant\n",
                      "multi_modal_data": {"audio": (samples, 16000)}, "additional_information": info}
        else:
            if not history:
                raise DuplexRuntimeConfigError("No text conversation to answer")
            prompt = {"prompt": render_prompt(info["instructions"], history, tools, exchanges),
                      "additional_information": info}
        prompt["_cascade_exchanges"] = exchanges
        return DuplexAppendPlan(prompt=prompt)

    def runtime_patch_for_submitted_prompt(self, prompt):
        if "_cascade_exchanges" not in prompt:
            return None
        return {"cascade_batch": [], "cascade_results": [],
                "cascade_exchanges": prompt.pop("_cascade_exchanges")}

    def user_transcript(self, *, stage_id, output, prompt, finished):
        if stage_id != 0 or not finished:
            return None
        if ((prompt or {}).get("additional_information") or {}).get("is_speech") is False:
            return None
        return clean_asr(output_text(output)) or None

    def project_intermediate_output(self, *, stage_id, output, context):
        return stage_id == self.llm

    def decide_output(self, *, stage_id, final_stage_id, segment_finished, segment_token_ids,
                      segment_output_metadata, output, streaming_context=None):
        if not segment_finished:
            return None
        if self.judge is not None and stage_id == self.judge and judge_rejects(output, streaming_context):
            return DuplexOutputDecision(action=DuplexOutputAction.DIRECT_RESPONSE,
                                        metadata={"model_listen": True, "listen_source": "response_judge",
                                                  "duplex_direct_response": True})
        if stage_id == self.llm:
            state = self.data_plane.requests.get(getattr(output, "request_id", None))
            if not speech_prefix(output_text(output)).strip() or (state and "audio" not in state.modalities):
                return DuplexOutputDecision(action=DuplexOutputAction.DIRECT_RESPONSE)
        return None

    def prewarms_downstream_stages(self, request_id):
        state = self.data_plane.requests.get(request_id)
        return state is None or "audio" in state.modalities

    def parse_function_call(self, model_result):
        return model_result.get("cascade_function_call")

    def function_call_releases_turn(self, model_result):
        return model_result.get("cascade_tool_ends_turn") is True

    def note_published_function_call(self, runtime_config, *, call_id, history_len):
        return {**runtime_config, "cascade_batch": [*runtime_config.get("cascade_batch", []), call_id]}

    def runtime_config_for_function_output(self, config, current, item, *, history_len=None):
        call_id = item.get("call_id")
        if call_id not in current.get("cascade_batch", []):
            return dict(current)
        if not all(isinstance(item.get(k), str) for k in ("name", "arguments", "output")):
            raise DuplexRuntimeConfigError("Invalid tool output")
        args = json.loads(item["arguments"])
        if not isinstance(args, dict):
            raise DuplexRuntimeConfigError("Invalid tool arguments")
        return {**current, "cascade_results": [*current.get("cascade_results", []),
                {k: item[k] for k in ("call_id", "name", "arguments", "output")}]}

    def has_pending_tool_followup(self, runtime_config):
        batch = runtime_config.get("cascade_batch") or []
        ready = {r["call_id"] for r in runtime_config.get("cascade_results") or []}
        return bool(batch) and set(batch) <= ready

    def retire_pending_function_output(self, config, current):
        return {**current, "cascade_batch": [], "cascade_results": [], "cascade_exchanges": []}
