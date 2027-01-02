"""Independent turn-commit Cascade using the framework-owned Duplex contracts."""
import base64
import json
import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
import numpy as np
from vllm import SamplingParams
from vllm.sampling_params import RequestOutputKind
from omniduplex_native.prompt import load_tokenizer, native_prompt, llm_prompt_budget
from vllm_omni.config.pipeline_registry import register_pipeline
from vllm_omni.engine.duplex.config import DuplexCapabilities
from vllm_omni.engine.duplex.contracts import DuplexAppendPlan, DuplexOutputAction, DuplexOutputDecision, ToolCallAbandonReason
from vllm_omni.engine.duplex.plugin import DefaultDuplexModelSessionState, DuplexModelPlugin, DuplexRuntimeConfigError, duplex_text_history
from vllm_omni.engine.duplex.response_judge import judge_rejects
from omniduplex_native.topology import build_pipeline
from omniduplex_native.pcm import CommitBuffer
from omniduplex_native.streaming_asr import enabled, StreamingCommitBuffer
from omniduplex_native.managed_streaming_asr import ManagedCommitBuffer
from omniduplex_native.asr_stream_binding import retire_payload, payload_items
from omniduplex_native.local_asr_parameters import PROOF as LOCAL_ASR_PROOF, ACK as LOCAL_ASR_ACK, PARAMETERS as LOCAL_ASR_PARAMETERS, FINGERPRINT as LOCAL_ASR_HASH, update as local_asr_update
from vllm_omni.engine.duplex.response_judge import JudgeSpec, _chat_prompt, _chat_rejects
from omniduplex_native.judge_context import contextual_transcript
from omniduplex_native.judge_config import resolve_judge_config
from omniduplex_native.tts_text import spoken_text
from omniduplex_native.text import DEFAULT_PROMPT, qwen_asr_text, clean_reply, output_text, render_prompt, speech_prefix
from omniduplex_native.projection import CascadeDataPlane
from omniduplex_native.request_trace import cascade_input
from omniduplex_native.stage_io import (Capture, FIELD as IO_PROOF, ENABLED as IO_ENABLED, PROMPT_FIELDS, proof_update, fields, messages_fields)
from omniduplex_native.api_profile import REQUEST_KEY as API_CHAT_KEY
from omniduplex_native.api_tts_profile import REQUEST_KEY as API_SPEECH_KEY
from omniduplex_native.stage_timing import (has_pcm, llm_token_counts, llm_reasoning_observed, llm_api_usage,
    talker_output_visible, talker_terminal_success)
from omniduplex_native.tts_stream import plan as plan_tts, plan_api as plan_api_tts
from omniduplex_native.tool_parser import parser_name_for_config
from omniduplex_native.tool_parser_config import supports_streaming_speech
from omniduplex_native.api_profile import enabled as api_stage_enabled, api_prompt, shared, use_api
from omniduplex_native.api_tts_profile import local_tts_supports_instructions, parameter_rules, voice_profile
from omniduplex_native.api_tts_routes import (
    TTS_FIELD, TTS_INFO, TTS_HASH, TTS_PARAMETERS, tts_route_for_update,
)
from omniduplex_native.api_routes import ROUTE_FIELD, ROUTE_INFO, LLM_THINKING_INFO, route_for_update, signing_key
from omniduplex_native.tts_route_parameters import TTS_WIRE_PARAMETERS
from omniduplex_native.api_asr_routes import ASR_FIELD, ASR_INFO, ASR_HASH, ASR_ACK_FIELD, enabled as api_asr_enabled, asr_route_for_update
from omniduplex_native.semantic_interrupt_text import TEXT_POLICY
from omniduplex_native.semantic_interrupt_runner import FIELD as SEMANTIC_FIELD, RUNTIME as SEMANTIC_RUNTIME
from omniduplex_native.patch_console_output_modes import METADATA_ID, RUNTIME as CONSOLE_OUTPUT_RUNTIME

logger = logging.getLogger(__name__)

TTS_KEYS = ("tts_speaker", "tts_language", "tts_instruct")
LOCAL_TEMPERATURE_READBACK = "_omniduplex_local_temperature_readback"
PRIVATE = frozenset({LOCAL_TEMPERATURE_READBACK, ROUTE_INFO, LLM_THINKING_INFO, "_api_route_proof_hash", "_shared_local", "cascade_batch", "cascade_results", "cascade_exchanges", "cascade_api_calls", ASR_INFO, ASR_HASH, ASR_ACK_FIELD})
PRIVATE |= {TTS_INFO, TTS_HASH, TTS_PARAMETERS}
PRIVATE |= {SEMANTIC_RUNTIME, LOCAL_ASR_PARAMETERS, LOCAL_ASR_HASH, LOCAL_ASR_ACK, "asr_parameters"}
PRIVATE |= {"_speech_enabled", CONSOLE_OUTPUT_RUNTIME, "cascade_input_item_id"}


def register():
    register_pipeline(build_pipeline())


@dataclass(slots=True)
class CascadeSessionState(DefaultDuplexModelSessionState):
    rejected_user_sources: set[int] = field(default_factory=set)

    def clear_committed_audio(self):
        # A dropped deferred turn (e.g. explicit cancellation/abandoned
        # retain) owns provider work even when there is no pending PCM.
        retire_payload(self.audio_buffer, self.committed_audio_payload)
        for payload in self.commit_prefix_payloads:
            retire_payload(self.audio_buffer, payload)
        return super(CascadeSessionState, self).clear_committed_audio()

    def retain_committed_audio(self, payload, *, operation_id, reserved_bytes=0):
        # A legitimate listen-only merge explicitly carries each prior
        # item's span. Discard only superseded, not-yet-consumed owners.
        if not self.committed_audio_consume_started:
            keep = payload_items(payload)
            for prefix in self.commit_prefix_payloads:
                keep |= payload_items(prefix)
            retire_payload(self.audio_buffer, self.committed_audio_payload, keep=keep)
        return super(CascadeSessionState, self).retain_committed_audio(
            payload, operation_id=operation_id, reserved_bytes=reserved_bytes)


class CascadeDuplexPlugin(DuplexModelPlugin):
    plugin_id = "omniduplex_cascade"
    private_runtime_config_keys = PRIVATE
    abandoned_tool_call_reasons = frozenset({ToolCallAbandonReason.TIMEOUT})

    def __init__(self, encode_audio):
        super().__init__(encode_audio)
        self.llm = 2
        self.judge = 1
        self.llm_tokenizer = None
        self.llm_context_limit = None
        self.codec = 4
        self.api_tts_stage = None
        self.tts_default_voice = "Vivian"
        self.local_tts_model = None
        self.local_tts_instructions_supported = True
        local_tts = parameter_rules("native_qwen3_tts", None)
        self.tts_default_language = local_tts["language"]["default"]
        self.tts_default_instruct = local_tts["instructions"]["default"]
        self.incremental_tts = False
        self.streaming_asr = enabled()
        self.api_asr = api_asr_enabled()
        self.streaming_judge_config = None
        self.streaming_judge_spec = None
        self.local_asr_model = None
        self.semantic_judge_stage = None
        self.semantic_judge_config = None
        self.semantic_judge_spec = None
        self.data_plane = CascadeDataPlane(encode_audio)

    def configure_pipeline(self, pipeline_config):
        super().configure_pipeline(pipeline_config)
        roles = {s.model_stage: s.stage_id for s in pipeline_config.stages}
        self.llm = roles["llm"]
        self.judge = roles["response_judge"]
        self.api_tts_stage = roles.get("api_tts")
        self.codec = roles["code2wav"]
        self.data_plane.configure(self.llm, self.codec, api_tts_stage=self.api_tts_stage)

    def configure_resolved_stages(self, stages, *, local_full_pipeline):
        super().configure_resolved_stages(stages, local_full_pipeline=local_full_pipeline)
        self.semantic_judge_stage = next((s for s in stages if s.stage_id == self.judge), None)
        local_asr_stage = next((s for s in stages if s.stage_id == 0), None)
        self.local_asr_model = getattr(getattr(local_asr_stage, "model_config", None), "model", None)
        if self.api_asr and (not (api_stage_enabled(self.llm) or shared(self.llm)) or not signing_key() or self.streaming_asr):
            raise DuplexRuntimeConfigError("API ASR requires the signed API cascade Head without experimental streaming ASR")
        if self.streaming_asr or self.api_asr:
            judge_stage = next(s for s in stages if s.stage_id == self.judge)
            self.streaming_judge_config = resolve_judge_config(judge_stage)
            self.streaming_judge_spec = JudgeSpec.for_model_config(self.streaming_judge_config)
            if self.streaming_judge_spec.format != 'chat_yes_no':
                raise DuplexRuntimeConfigError('API ASR and streaming ASR require chat_yes_no Judge')
        stage = next(s for s in stages if s.stage_id == self.llm)
        mc = stage.model_config
        talker = next((s for s in stages if s.stage_id == self.llm + 1), None)
        # Resolved deployment inputs are not a vLLM ModelConfig. They only
        # describe availability/model selection, and cannot initialize a
        # tokenizer or provide the Talker HF configuration.
        self.local_talker_available = talker is not None
        self.talker_runtime_config = None
        if talker is not None:
            model = talker.model_config.model
            self.local_tts_model = model
            self.local_tts_instructions_supported = local_tts_supports_instructions(model)
            self.tts_default_voice = voice_profile("native_qwen3_tts", model).get("default_voice", "Vivian")
            rules = parameter_rules("native_qwen3_tts", model, self.tts_default_voice)
            self.tts_default_language = rules["language"]["default"]
            self.tts_default_instruct = rules.get("instructions", {}).get("default", "")
        if api_stage_enabled(self.llm):
            self.data_plane.parser_name = "openai_api"
        else:
            self.llm_tokenizer = load_tokenizer(stage.load_config.tokenizer or mc.model,
                                                mc.tokenizer_revision or mc.revision, mc.trust_remote_code)
            self.data_plane.tokenizer = self.llm_tokenizer
            try:
                self.data_plane.parser_name = parser_name_for_config(mc, os.environ.get('OMNI_TOOL_PARSER'))
            except ValueError as exc:
                raise DuplexRuntimeConfigError(str(exc)) from None
        self.llm_context_limit = stage.scheduler_config.max_model_len
        if not self.llm_context_limit or self.llm_context_limit < 1:
            raise DuplexRuntimeConfigError("Cascade requires an explicit positive LLM max_model_len")

    def configure_async_chunk(self, *, enabled):
        self.incremental_tts = bool(enabled and os.environ.get("OMNI_INCREMENTAL_TTS", "1") == "1")

    def plan_partial_stage_output(self, orchestrator, stage_id, replica_id, output, req_state):
        if stage_id != self.llm:
            return None
        state = self.data_plane.requests.get(req_state.request_id)
        # Supported Qwen parsers share the tool_call envelope. Never stream
        # an unknown parser format into speech before its syntax is validated.
        if state is None or "audio" not in state.modalities:
            return None
        terminal_only = bool(state.tools and not supports_streaming_speech(self.data_plane.parser_name))
        if self.api_tts_stage is not None and req_state.final_stage_id == self.api_tts_stage:
            return plan_api_tts(stage_id, output, req_state, llm=self.llm, terminal_only=terminal_only,
                                configuration=state.tts_configuration)
        if terminal_only or not self.incremental_tts:
            return None
        return plan_tts(orchestrator, stage_id, output, req_state, llm=self.llm)

    def observe_stage_input(self, request_id, stage_id, prompt, captured=None):
        """Observe exact constructed input after the upstream renderer succeeds."""
        try:
            state = self.data_plane.requests.get(request_id)
            if state is None or state.stage_io is None or not isinstance(prompt, Mapping):
                return
            info = prompt.get("additional_information") or {}
            if captured:
                state.stage_io.input(stage_id, captured)
            elif stage_id == 0:
                state.stage_io.input(stage_id, fields(("输入", "[音频]")))
            elif stage_id == self.llm and isinstance(info.get(API_CHAT_KEY), str):
                data = json.loads(info[API_CHAT_KEY])
                state.stage_io.input(stage_id, messages_fields(data.get("messages")))
            elif stage_id == self.api_tts_stage and isinstance(info.get(API_SPEECH_KEY), str):
                state.stage_io.input(stage_id, fields(("输入", json.loads(info[API_SPEECH_KEY]).get("text"))))
            elif stage_id == self.llm + 1:
                text = info.get("text")
                if isinstance(text, list) and len(text) == 1:
                    state.stage_io.input(stage_id, fields(("输入", text[0])))
        except Exception:
            # Observations must not affect inference.
            return

    def observe_stage_append(self, request_id, stage_id, text):
        try:
            state = self.data_plane.requests.get(request_id)
            if state is not None and state.stage_io is not None and text:
                state.stage_io.input(stage_id, fields(("输入", text)), append=True)
        except Exception:
            return

    def observe_stage_content(self, stage_id, output, state, finished):
        io = state.stage_io
        if io is None:
            return
        if stage_id == 0 and finished:
            io.output(0, fields(("输出", qwen_asr_text(output_text(output)))), finished=True)
        elif stage_id == self.judge and finished:
            io.output(stage_id, fields(("输出 · 判定结果", clean_reply(output_text(output)))), finished=True)
        elif stage_id == self.llm and finished:
            # Capture final visible text only. Do not repeatedly sanitize the
            # growing LLM buffer on every token; the actual tool parser adds
            # terminal tool names without exposing arguments/reasoning.
            answer = speech_prefix(output_text(output))
            if answer:
                io.output(stage_id, fields(("Final Answer", answer)), finished=False)
        elif stage_id in (self.codec, self.api_tts_stage) and has_pcm(output):
            target = self.api_tts_stage if stage_id == self.api_tts_stage else self.llm + 1
            io.output(target, fields(("输出", "[音频]")), finished=finished)
        elif stage_id in (self.codec, self.api_tts_stage) and finished:
            target = self.api_tts_stage if stage_id == self.api_tts_stage else self.llm + 1
            if "输出" in io.rows.get(target, {}):
                io.done.add(target)

    def observe_stage_timing(self, stage_id, output, req_state, pool):
        state = self.data_plane.requests.get(req_state.request_id)
        if state is None or self.data_plane.is_terminal(req_state.request_id):
            return
        # Read the timestamp before inspecting tensors. Keep the observer out
        # of scheduling and never let diagnostics break an inference request.
        now = time.perf_counter()
        try:
            output_kind = None
            if stage_id in (self.codec, self.api_tts_stage):
                nonempty = has_pcm(output)
            elif stage_id == self.llm + 1:
                nonempty = talker_output_visible(pool, output)
                output_kind = "upstream_nonempty"
            else:
                nonempty = bool(output_text(output))
            segment_finished = getattr(output, "is_segment_finished", None)
            if segment_finished is None:
                segment_finished = bool(req_state.streaming.enabled and
                                        req_state.streaming.segment(stage_id).finished)
            finished = bool(getattr(output, "finished", False)) and not segment_finished
            try:
                self.observe_stage_content(stage_id, output, state, finished)
            except Exception:
                pass
            state.timing.observe(stage_id, req_state.stage_submit_perf, now,
                                 nonempty=nonempty, finished=finished,
                                 output_kind=output_kind)
            if stage_id == self.llm:
                prompt_count, output_count = llm_token_counts(output)
                state.timing.observe_llm_tokens(stage_id, now, input_tokens=prompt_count,
                                                output_tokens=output_count)
                row = state.timing.stages.get(str(stage_id), {})
                api_usage = llm_api_usage(output) if finished else None
                if api_usage is not None:
                    row["omni_api_request_completed"] = True
                    if api_usage[0] is not None:
                        row["omni_api_input_tokens"], row["omni_api_output_tokens"] = api_usage
                observed = llm_reasoning_observed(output) if finished else None
                if observed is not None:
                    row["omni_api_reasoning_observed"] = observed
                if finished and not row.get("omni_llm_metrics_logged"):
                    row["omni_llm_metrics_logged"] = True
                    logger.info("LLM performance request=%s input_tokens=%s output_tokens=%s decode_ms=%s TPS=%s TPOT_ms=%s",
                                req_state.request_id, row.get("omni_llm_input_tokens"),
                                row.get("omni_llm_output_tokens"), row.get("omni_llm_decode_ms"),
                                row.get("omni_llm_tps"), row.get("omni_llm_tpot_ms"))
        except Exception:
            # Timing is optional; unavailable values stay missing.
            return

    def observe_raw_stage_terminal(self, stage_id, eco, req_state):
        # The native raw terminal can be swallowed by the output processor for
        # a non-final stage. Capture its actual arrival, without forwarding it.
        if stage_id != self.llm + 1:
            return
        try:
            if not talker_terminal_success(eco):
                return
            state = self.data_plane.requests.get(req_state.request_id)
            if state is None or self.data_plane.is_terminal(req_state.request_id):
                return
            state.timing.observe(stage_id, req_state.stage_submit_perf,
                                 time.perf_counter(), finished=True, raw_terminal=True)
        except Exception:
            return

    def create_session_state(self):
        return CascadeSessionState(audio_buffer=StreamingCommitBuffer() if self.streaming_asr else (ManagedCommitBuffer() if self.api_asr else CommitBuffer()))

    def note_judge_rejection(self, state, request_id):
        request = self.data_plane.requests.get(request_id)
        if request is not None and request.input_source_id is not None:
            state.rejected_user_sources.add(request.input_source_id)

    def prepare_prompt_config(self, config, *, state, payload):
        if not state.rejected_user_sources:
            return config
        sources = config["conversation_user_source_ids"]
        state.rejected_user_sources.intersection_update(sources.values())
        retained = [(message, item_id) for message, item_id in
                    zip(config["conversation"], config["conversation_item_ids"], strict=True)
                    if sources.get(item_id) not in state.rejected_user_sources]
        return {**config, "conversation": [message for message, _ in retained],
                "conversation_item_ids": tuple(item_id for _, item_id in retained),
                "conversation_user_source_ids": {item_id: source_id for item_id, source_id in sources.items()
                                                 if source_id not in state.rejected_user_sources}}

    def capabilities(self, *, max_sessions):
        return DuplexCapabilities(
            supports_input_append=True, supports_replace_latest_chunk=False,
            supports_reencode_context=True, supports_turn_commit_only=True,
            supports_text_only_turn=True, required_input_modalities=frozenset(),
            optional_input_modalities=frozenset({"audio"}), supports_independent_io_streams=True,
            supports_realtime_endpoint=True, supports_multi_session=max_sessions > 1,
            supports_multi_session_same_replica=max_sessions > 1, supports_session_lease=True,
            supports_session_resume=True, session_admission_mode="engine_managed",
            tool_mode="declared", function_call_output_continuation="client_response_create",
            max_tools=32, clears_function_call_block_on_user_commit=True,
            adapter_patterns=["turn_commit"], signal_sources=["client_event", "server_policy"],
            stage_handoff_transport="stage_connector", target_barge_in_latency_ms=None)

    def configure_sampling_params(self, *, runtime_config, defaults):
        configured = []
        for i, params in enumerate(defaults):
            if isinstance(params, SamplingParams):
                params = params.clone()
                params.output_kind = (RequestOutputKind.DELTA if i in (self.codec, self.api_tts_stage) or (self.incremental_tts and i == self.llm + 1) else
                                      RequestOutputKind.CUMULATIVE if i == self.llm else RequestOutputKind.FINAL_ONLY)
                if i == 0 and LOCAL_ASR_PARAMETERS in runtime_config and ASR_INFO not in runtime_config:
                    for key, value in runtime_config[LOCAL_ASR_PARAMETERS].items():
                        setattr(params, key, value)
                if i == self.llm:
                    params.skip_special_tokens = False
                    for key in ('temperature', 'max_tokens', 'top_p', 'top_k', 'min_p', 'presence_penalty', 'repetition_penalty'):
                        if runtime_config.get(key) is not None:
                            setattr(params, key, runtime_config[key])
            configured.append(params)
        return tuple(configured)

    def capture_session_sampling(self, runtime_config, configured):
        """Snapshot the actual validated local LLM stage sampling for session ACK."""
        runtime_config.pop(LOCAL_TEMPERATURE_READBACK, None)
        if use_api(runtime_config) or not 0 <= self.llm < len(configured):
            return
        params = configured[self.llm]
        if isinstance(params, SamplingParams):
            value = params.temperature
            if type(value) in (int, float) and 0 <= value <= 2:
                runtime_config[LOCAL_TEMPERATURE_READBACK] = value

    async def prepare_runtime_config(self, config, *, model_config):
        return self.runtime_config_for_update(config, {})

    def runtime_config_for_update(self, config, current):
        updated = dict(current)
        extra = dict(config.extra_body or {})
        if IO_PROOF in extra:
            try:
                updated.update(proof_update(extra, current, signing_key()))
            except ValueError as exc:
                raise DuplexRuntimeConfigError(str(exc)) from None
        if TTS_FIELD in extra or TTS_WIRE_PARAMETERS in extra:
            if self.api_tts_stage is None:
                raise DuplexRuntimeConfigError("API TTS is unavailable")
            try:
                updated.update(tts_route_for_update(extra.pop(TTS_FIELD, None),
                                                    extra.pop(TTS_WIRE_PARAMETERS, None),
                                                    current, signing_key()))
            except ValueError as exc:
                raise DuplexRuntimeConfigError(str(exc)) from None
        if ROUTE_FIELD in extra:
            if not (api_stage_enabled(self.llm) or shared(self.llm)) or current.get("_shared_local"):
                raise DuplexRuntimeConfigError('API route selection is unavailable')
            try:
                updated.update(route_for_update(extra, current, signing_key()))
            except ValueError as exc:
                raise DuplexRuntimeConfigError(str(exc)) from None
            extra.pop(ROUTE_FIELD)
        if ASR_FIELD in extra:
            if not self.api_asr or not (api_stage_enabled(self.llm) or shared(self.llm)):
                raise DuplexRuntimeConfigError("API ASR route selection is unavailable")
            try:
                updated.update(asr_route_for_update(extra, current, signing_key()))
            except ValueError as exc:
                raise DuplexRuntimeConfigError(str(exc)) from None
            extra.pop(ASR_FIELD)
        if LOCAL_ASR_PROOF in extra:
            if self.streaming_asr or ASR_INFO in updated:
                raise DuplexRuntimeConfigError("Local ASR options require local ASR")
            try:
                updated.update(local_asr_update(extra.pop(LOCAL_ASR_PROOF), signing_key(), self.local_asr_model, current))
            except ValueError as exc:
                raise DuplexRuntimeConfigError(str(exc)) from None
        if LOCAL_ASR_PARAMETERS in updated and ASR_INFO in updated:
            raise DuplexRuntimeConfigError("Local and API ASR options cannot coexist")
        self.validate_client_extra_body(extra)
        metadata = extra.get("realtime_metadata")
        # The Gateway attaches a correlated ID only after validating the
        # authenticated Playground handshake. Do not change bare SDK defaults.
        playground_output = isinstance(metadata, dict) and isinstance(metadata.get(METADATA_ID), str)
        if SEMANTIC_FIELD in extra and type(extra[SEMANTIC_FIELD]) is not bool:
            raise DuplexRuntimeConfigError("Invalid semantic interrupt preference")
        typed = extra.get(TEXT_POLICY)
        if typed is not None:
            if (typed not in ("semantic_interrupt", "barge_in_on_speech", "listen_only")
                    or extra.get("realtime_turn_detection") is not None or extra.get(SEMANTIC_FIELD)
                    or config.overlap_policy != "listen_only" or config.playback_commit_policy != "ack_only"):
                raise DuplexRuntimeConfigError("Invalid text overlap policy")
            updated[TEXT_POLICY] = typed
        else:
            updated.pop(TEXT_POLICY, None)
        if extra.get(SEMANTIC_FIELD) is True or typed == "semantic_interrupt":
            turn = extra.get("realtime_turn_detection")
            text_playground_output = playground_output and tuple(config.resolved_modalities) == ("text",)
            if (self.streaming_asr or self.semantic_judge_stage is None
                    or config.overlap_policy != "listen_only" or config.playback_commit_policy != "ack_only"
                    or (not typed and "audio" not in config.resolved_modalities and not text_playground_output)
                    or extra.get("clock") == "input"
                    or (not typed and (not isinstance(turn, dict) or turn.get("create_response") is not True))):
                raise DuplexRuntimeConfigError("Semantic interrupt is unavailable for this Cascade session")
            if self.semantic_judge_spec is None:
                self.semantic_judge_config = resolve_judge_config(self.semantic_judge_stage)
                spec = JudgeSpec.for_model_config(self.semantic_judge_config)
                if spec.format != "chat_yes_no":
                    raise DuplexRuntimeConfigError("Semantic interrupt requires a chat_yes_no Judge")
                self.semantic_judge_spec = spec
        if extra.get(SEMANTIC_FIELD) is True:
            updated[SEMANTIC_RUNTIME] = True
        else:
            updated.pop(SEMANTIC_RUNTIME, None)
        # Only the authenticated Gateway uses this private metadata envelope.
        # Local and admitted API routes share Cascade's response-scoped
        # modality snapshot. An output-only update retains existing routes.
        # Experimental streaming ASR remains excluded until its boundary is verified.
        if playground_output and not self.streaming_asr:
            updated[CONSOLE_OUTPUT_RUNTIME] = True
        else:
            updated.pop(CONSOLE_OUTPUT_RUNTIME, None)
        if (api_stage_enabled(self.llm) or shared(self.llm)) and any(k in extra for k in ("api", "api_key", "base_url", "api_base_url", "llm_api_key", "llm_api_base_url", "llm_api_model", "llm_backend", "model")):
            raise DuplexRuntimeConfigError("LLM connection settings are server-owned")
        for key in ('temperature', 'max_tokens'):
            updated[key] = getattr(config, key, None)
        for key, low, high in (('top_p', 0.0, 1.0), ('top_k', -1, 100000), ('min_p', 0.0, 1.0), ('presence_penalty', -2.0, 2.0), ('repetition_penalty', 0.01, 2.0)):
            if key in extra:
                value = extra[key]
                if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high or (key == 'top_p' and value == 0) or (key == 'top_k' and (not isinstance(value, int) or value == 0)):
                    raise DuplexRuntimeConfigError('Invalid ' + key)
                updated[key] = value
        # Thinking remains disabled until reasoning-aware streaming/tool parsing is validated.
        if extra.get("tts_task_type", "CustomVoice") != "CustomVoice":
            raise DuplexRuntimeConfigError("Cascade currently supports CustomVoice TTS only")
        updated["instructions"] = config.instructions if config.instructions is not None else DEFAULT_PROMPT
        for key, default in zip(TTS_KEYS, (config.voice or self.tts_default_voice,
                                          self.tts_default_language, self.tts_default_instruct)):
            updated[key] = extra.get(key, current.get(key, default))
            if not isinstance(updated[key], str) or len(updated[key]) > (1000 if key == "tts_instruct" else 128):
                raise DuplexRuntimeConfigError("Invalid " + key)
        # Do not silently accept a style instruction that the actual 0.6B
        # Talker cannot execute. Existing API TTS routes keep their own
        # signed provider-model parameters; the local Talker is not used.
        if (TTS_INFO not in updated and not getattr(self, "local_tts_instructions_supported", True)
                and updated["tts_instruct"].strip()):
            raise DuplexRuntimeConfigError("tts_instruct is unsupported for the loaded local TTS model")
        max_rounds = extra.get("cascade_max_tool_rounds", current.get("max_tool_rounds", 5))
        if type(max_rounds) is not int or not 1 <= max_rounds <= 5:
            raise DuplexRuntimeConfigError("Invalid cascade_max_tool_rounds")
        updated["max_tool_rounds"] = max_rounds
        if "cascade_history_turns" in extra:
            history_turns = extra["cascade_history_turns"]
            if history_turns is None:
                updated.pop("cascade_history_turns", None)
            elif type(history_turns) is int and 0 <= history_turns <= 1000:
                updated["cascade_history_turns"] = history_turns
            else:
                raise DuplexRuntimeConfigError("Invalid cascade_history_turns")
        if "realtime_tools" in extra:
            raw = extra["realtime_tools"] or []
            if raw and not self.data_plane.parser_name:
                raise DuplexRuntimeConfigError("No native tool parser configured for this LLM")
            updated["tools"] = [{"type": "function", "function": {k: t[k] for k in ("name", "description", "parameters") if k in t}}
                                for t in raw if t.get("type") == "function" and isinstance(t.get("name"), str)]
        updated["_speech_enabled"] = TTS_INFO in updated or getattr(self, "local_talker_available", False)
        return updated

    def input_stage_id(self, payload):
        if isinstance(payload, Mapping) and payload.get("type") == "omniduplex.speech":
            return payload["speech_stage"]
        if (self.streaming_asr or self.api_asr) and isinstance(payload, Mapping) and payload.get('_streaming_asr_text'):
            return self.judge
        return 0 if isinstance(payload, Mapping) and payload.get("audio") else self.llm

    @staticmethod
    def semantic_asr_prompt(payload):
        if payload.get("format") != "pcm_f32le" or payload.get("sample_rate_hz") != 16000:
            raise DuplexRuntimeConfigError("Expected normalized 16 kHz float32 PCM")
        samples = np.frombuffer(base64.b64decode(payload["audio"], validate=True), dtype="<f4").copy()
        if not samples.size or not np.isfinite(samples).all():
            raise DuplexRuntimeConfigError("Invalid PCM")
        return {"prompt": "<|im_start|>user\n<|audio_start|><|audio_pad|><|audio_end|>Please transcribe this speech.<|im_end|>\n<|im_start|>assistant\n",
                "multi_modal_data": {"audio": (samples, 16000)}}

    @staticmethod
    def semantic_asr_text(output):
        return qwen_asr_text(output_text(output))

    @staticmethod
    def semantic_judge_text(output):
        return output_text(output)

    def semantic_judge_labels(self):
        options = self.semantic_judge_spec.options
        return str(options.get("accept_label", "YES")), str(options.get("reject_label", "NO"))

    def semantic_judge_prompt(self, transcript, history, *, capture=False):
        history = [{"role": role, "content": text} for role, text in duplex_text_history(history)
                   if role in ("user", "assistant") and text.strip()]
        captured = [] if capture else None
        spec = self.semantic_judge_spec
        prompt = _chat_prompt(spec, contextual_transcript(transcript, history),
                              self.semantic_judge_config,
                              **({"stage_io_capture": captured} if capture else {}))
        if captured:
            prompt[PROMPT_FIELDS] = captured
        return prompt

    def plan_append(self, *, request_id, fence, session_config, runtime_config, seq, turn_seq, payload, final, sampling_params):
        if not final or not isinstance(payload, Mapping) or payload.get("video_frames"):
            raise DuplexRuntimeConfigError("Cascade requires a committed audio or text turn")
        if payload.get("type") == "omniduplex.speech":
            return self.speech_plan(request_id, fence, runtime_config, payload)
        audio = payload.get("audio")
        if audio and runtime_config.get(ASR_INFO) and not payload.get("_streaming_asr_text"):
            raise DuplexRuntimeConfigError("Verified remote ASR transcript required")
        history = [{"role": role, "content": text} for role, text in
                   duplex_text_history(session_config.get("conversation", []))
                   if role in ("user", "assistant") and text.strip()]
        # Bound complete user-led turns, not an arbitrary message suffix.
        starts = [i for i, msg in enumerate(history) if msg["role"] == "user"]
        # Actual tokenizer budget is the primary bound; preserve all complete turns until trimming.
        history = history[starts[0]:] if starts else []
        exchanges = []
        # A new speech or typed turn retires prior tool outputs. A bare create
        # with a completed batch continues directly at the LLM stage.
        accepted_interrupt = runtime_config.get(SEMANTIC_RUNTIME) and payload.get("type") == "semantic_interrupt"
        continuing = (payload.get("type") == "conversation" and "_cascade_typed_sources" not in payload
                      and not audio and not payload.get("_streaming_asr_text") and not accepted_interrupt
                      and self.has_pending_tool_followup(runtime_config))
        if continuing:
            pending = {r["call_id"]: r for r in runtime_config["cascade_results"]}
            exchanges = [*runtime_config.get("cascade_exchanges", []),
                         [pending[key] for key in runtime_config["cascade_batch"]]]
        tools = runtime_config.get("tools", [])
        if len(exchanges) >= runtime_config.get("max_tool_rounds", 5):
            tools = []
        # The native plan_append argument is the selected entry-stage params;
        # the complete per-stage snapshot is provided in session_config.
        try:
            budget = llm_prompt_budget(session_config, self.llm, self.llm_context_limit,
                                       remote=use_api(runtime_config))
        except ValueError as exc:
            raise DuplexRuntimeConfigError(str(exc)) from exc
        info = {"instructions": runtime_config["instructions"], "cascade_history": history,
                "cascade_prompt_budget": budget,
                "cascade_tools": tools, **{key: runtime_config[key] for key in TTS_KEYS}}
        if runtime_config.get(IO_ENABLED) is True:
            info[IO_ENABLED] = True
        if "cascade_history_turns" in runtime_config:
            info["cascade_history_turns"] = runtime_config["cascade_history_turns"]
        if use_api(runtime_config):
            if ROUTE_INFO in runtime_config:
                info[ROUTE_INFO] = runtime_config[ROUTE_INFO]
                if LLM_THINKING_INFO in runtime_config:
                    info[LLM_THINKING_INFO] = runtime_config[LLM_THINKING_INFO]
            elif signing_key():
                raise DuplexRuntimeConfigError("API route authorization required")
        input_source_id = None
        input_item_id = cascade_input(payload, session_config, runtime_config, following=continuing)
        if (audio or ((self.streaming_asr or self.api_asr) and payload.get("_streaming_asr_text"))
                or accepted_interrupt):
            input_source_id = session_config.get("conversation_user_source_ids", {}).get(payload.get("realtime_item_id"))
        streaming_text = payload.get('_streaming_asr_text') if (self.streaming_asr or self.api_asr) else None
        # Budget rejection before binding a request cannot leave a stale stage
        # reservation. Later-stage audio forwarding is cleaned by the orchestrator.
        direct_api_prompt = api_prompt(info, history, exchanges) if (
            not streaming_text and not audio and history and use_api(info)
        ) else None
        self.data_plane.set_request(request_id, session_config.get("modalities", ["text", "audio"]),
                                    tools, input_source_id=input_source_id, input_item_id=input_item_id)
        state = self.data_plane.requests[request_id]
        if runtime_config.get(IO_ENABLED) is True:
            state.stage_io = Capture()
        if TTS_INFO in runtime_config:
            self.data_plane.requests[request_id].tts_configuration = {
                "route": runtime_config.get(TTS_INFO), "parameters": runtime_config.get(TTS_PARAMETERS, {})
            }
        if streaming_text:
            info['streaming_asr_text'] = streaming_text
            info['streaming_asr_reject_label'] = str(self.streaming_judge_spec.options.get('reject_label', 'NO'))
            state = self.data_plane.requests[request_id]
            state.streaming_asr = True
            if runtime_config.get(ASR_INFO):
                state.timing.seed_api_asr(payload.get("_api_asr_timing"))
                # This is the successfully committed managed recognition, not a
                # label inferred from whether a partial happened to arrive.
                if state.timing.stages.get("0", {}).get("omni_api_asr_completed") is True:
                    from omniduplex_native.asr_stream_binding import streaming_route
                    state.timing.stages["0"]["omni_asr_streaming"] = streaming_route(runtime_config[ASR_INFO]) is not None
            capture = [] if state.stage_io is not None else None
            prompt = _chat_prompt(self.streaming_judge_spec, contextual_transcript(streaming_text, history), self.streaming_judge_config,
                                  **({"stage_io_capture": capture} if capture is not None else {}))
            if capture:
                prompt[PROMPT_FIELDS] = capture
            if state.stage_io is not None:
                state.stage_io.input(0, fields(("输入", "[音频]")))
                state.stage_io.output(0, fields(("输出", streaming_text)), finished=True)
            prompt['additional_information'] = info
        elif audio:
            info["is_speech"] = bool(payload.get("is_speech", True))
            if isinstance(payload.get("realtime_item_id"), str):
                info["realtime_item_id"] = payload["realtime_item_id"]
            prompt = {**self.semantic_asr_prompt(payload), "additional_information": info}
        else:
            if not history:
                raise DuplexRuntimeConfigError("No text conversation to answer")
            if direct_api_prompt is not None:
                prompt = direct_api_prompt
            else:
                capture = [] if state.stage_io is not None else None
                rendered = native_prompt(self.llm_tokenizer, info["instructions"], history, tools, exchanges,
                                         budget=budget, history_turns=info.get("cascade_history_turns"), capture=capture)
                prompt = {"prompt": rendered, "additional_information": info,
                          **({PROMPT_FIELDS: capture} if capture else {})}
        # Consumed by runtime_patch_for_submitted_prompt before worker submission.
        prompt["_cascade_input_item_id"] = input_item_id
        prompt["_cascade_exchanges"] = exchanges
        return DuplexAppendPlan(prompt=prompt)

    def speech_plan(self, request_id, fence, runtime, payload):
        from omniduplex_native.provider_turn_failure import TurnFailure
        text = payload["text"]
        configuration = {}
        if TTS_INFO in runtime:
            configuration = {"route": runtime[TTS_INFO], "parameters": runtime.get(TTS_PARAMETERS, {})}
            update = dict(configuration, text=text, final=payload["final"], session=fence.session_id)
            prompt = {"prompt_token_ids": [0], "additional_information": {
                API_SPEECH_KEY: json.dumps(update, ensure_ascii=False)}}
        else:
            from omniduplex_native.bridge import talker_prompt
            spoken = spoken_text(text)
            if not spoken or not payload["final"]:
                raise TurnFailure("native_tts_input_stream_closed")
            try:
                # The speech handler binds the already initialized local
                # StagePool runtime config before starting the append.
                config = self.talker_runtime_config
                if config is None:
                    raise ValueError("Local Talker runtime config unavailable")
                prompt = talker_prompt(spoken, runtime, config)
            except ValueError as exc:
                raise TurnFailure("native_tts_input_stream_closed") from exc
        self.data_plane.set_request(request_id, ["audio", "text"], [])
        state = self.data_plane.requests[request_id]
        state.speech = text
        state.tts_configuration = configuration
        if runtime.get(IO_ENABLED) is True:
            state.stage_io = Capture()
        return DuplexAppendPlan(prompt=prompt)

    def runtime_patch_for_submitted_prompt(self, prompt):
        if "_cascade_exchanges" not in prompt:
            return None
        local = shared() and ROUTE_INFO not in prompt.get("additional_information", {})
        return {**({"_shared_local": True} if local else {}), "cascade_batch": [], "cascade_results": [], "cascade_api_calls": {},
                "cascade_input_item_id": prompt.pop("_cascade_input_item_id", None),
                "cascade_exchanges": prompt.pop("_cascade_exchanges")}

    def user_transcript(self, *, stage_id, output, prompt, finished):
        if stage_id != 0 or not finished:
            return None
        if ((prompt or {}).get("additional_information") or {}).get("is_speech") is False:
            return None
        return qwen_asr_text(output_text(output)) or None

    def project_intermediate_output(self, *, stage_id, output, context):
        return stage_id == self.llm

    def decide_output(self, *, stage_id, final_stage_id, segment_finished, segment_token_ids,
                      segment_output_metadata, output, streaming_context=None):
        if not segment_finished:
            return None
        # An empty transcript must not trigger a reply to an earlier user turn.
        if stage_id == 0 and not qwen_asr_text(output_text(output)):
            return DuplexOutputDecision(action=DuplexOutputAction.DIRECT_RESPONSE,
                                        metadata={"model_listen": True, "listen_source": "asr_empty",
                                                  "duplex_direct_response": True})
        state = self.data_plane.requests.get(getattr(output, 'request_id', None))
        if stage_id == self.judge and (
                _chat_rejects(self.streaming_judge_spec, output) if getattr(state, 'streaming_asr', False)
                else judge_rejects(output, streaming_context)):
            return DuplexOutputDecision(action=DuplexOutputAction.DIRECT_RESPONSE,
                                        metadata={"model_listen": True, "listen_source": "response_judge",
                                                  "duplex_direct_response": True})
        if stage_id == self.llm:
            state = self.data_plane.requests.get(getattr(output, "request_id", None))
            tts = (getattr(streaming_context, "bridge_states", None) or {}).get("omniduplex_tts")
            spoken = getattr(tts, "started", False) or spoken_text(
                speech_prefix(output_text(output)), markdown=final_stage_id != self.api_tts_stage)
            if not spoken or (state and "audio" not in state.modalities):
                return DuplexOutputDecision(action=DuplexOutputAction.DIRECT_RESPONSE)
        return None

    def prewarms_downstream_stages(self, request_id):
        state = self.data_plane.requests.get(request_id)
        return state is None or ("audio" in state.modalities and not state.tts_configuration.get("route"))

    def parse_function_call(self, model_result):
        return model_result.get("cascade_function_call")

    def function_call_releases_turn(self, model_result):
        return model_result.get("cascade_tool_ends_turn") is True

    def note_published_function_call(self, runtime_config, *, call_id, history_len, source_id=None, api_context=None):
        updated = {**runtime_config, "cascade_batch": [*runtime_config.get("cascade_batch", []), call_id]}
        if api_context is not None:
            updated["cascade_api_calls"] = {**runtime_config.get("cascade_api_calls", {}),
                                            call_id: json.loads(api_context)}
        return updated

    def runtime_config_for_function_output(self, config, current, item, *, history_len=None):
        call_id = item.get("call_id")
        if call_id not in current.get("cascade_batch", []):
            return dict(current)
        if not all(isinstance(item.get(k), str) for k in ("name", "arguments", "output")):
            raise DuplexRuntimeConfigError("Invalid tool output")
        args = json.loads(item["arguments"])
        if not isinstance(args, dict):
            raise DuplexRuntimeConfigError("Invalid tool arguments")
        result = {k: item[k] for k in ("call_id", "name", "arguments", "output")}
        api_context = current.get("cascade_api_calls", {}).get(call_id)
        if api_context is not None:
            result["api_context"] = api_context
        return {**current, "cascade_results": [*current.get("cascade_results", []), result]}

    def has_pending_tool_followup(self, runtime_config):
        batch = runtime_config.get("cascade_batch") or []
        ready = {r["call_id"] for r in runtime_config.get("cascade_results") or []}
        return bool(batch) and set(batch) <= ready

    def retire_pending_function_output(self, config, current):
        return {**current, "cascade_batch": [], "cascade_results": [],
                "cascade_exchanges": [], "cascade_api_calls": {}, "cascade_input_item_id": None}
