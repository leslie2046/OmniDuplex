"""Persisted app preferences; never accept network destinations or credentials."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator, model_validator

SUPPORTED_MODELS = {"cascade", "aura"}
SEMANTIC_APP_POLICY = "semantic_interrupt"
TEXT_POLICY = "omniduplex_text_overlap"
SEMANTIC_WIRE_FIELD = "omniduplex_semantic_interrupt"


def semantic_route_supported(cfg, model, upstream, asr_binding=None):
    """Structural support only; actual Judge and ASR support require Native ACKs."""
    return bool(model == "cascade" and upstream and (
        (asr_binding is None and upstream in (
            *cfg.upstreams_for("cascade"), cfg.cascade_managed_upstream,
        )) or (asr_binding is not None and upstream == cfg.cascade_managed_upstream)
    ))
TOP = {"instructions": "instructions", "temperature": "temperature",
       "overlap_policy": "overlap_policy"}
EXTRA = {"top_p": "top_p", "top_k": "top_k", "min_p": "min_p",
         "presence_penalty": "presence_penalty", "repetition_penalty": "repetition_penalty",
         "tts_speaker": "tts_speaker", "tts_language": "tts_language",
         "tts_instruct": "tts_instruct", "tool_result_timeout_s": "tool_result_timeout_s"}


class ServiceSessionDefaults(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    allow_override: bool = Field(default=True, strict=True)
    instructions: str | None = Field(default=None, max_length=8000)
    temperature: float | None = Field(default=None, ge=0, le=2, strict=True)
    max_tokens: int | None = Field(default=None, ge=1, le=32768, strict=True)
    top_p: float | None = Field(default=None, gt=0, le=1, strict=True)
    top_k: int | None = Field(default=None, ge=-1, le=100000, strict=True)
    min_p: float | None = Field(default=None, ge=0, le=1, strict=True)
    presence_penalty: float | None = Field(default=None, ge=-2, le=2, strict=True)
    repetition_penalty: float | None = Field(default=None, ge=.01, le=2, strict=True)
    tts_speaker: str | None = Field(default=None, max_length=128)
    tts_language: str | None = Field(default=None, max_length=128)
    tts_instruct: str | None = Field(default=None, max_length=1000)
    overlap_policy: Literal["barge_in_on_speech", "listen_only"] | None = None
    vad_mode: Literal["semantic_vad", "server_vad"] | None = None
    silence_ms: int | None = Field(default=None, ge=32, le=8000, strict=True)
    output_audio: bool | None = Field(default=None, strict=True)
    output_text: bool | None = Field(default=None, strict=True)
    video_input: bool | None = Field(default=None, strict=True)

    @model_validator(mode="after")
    def check_output(self):
        if self.output_audio is False and self.output_text is False:
            raise ValueError("empty_output")
        return self

    history_turns: int | None = Field(default=None, ge=0, le=1000, strict=True)
    max_tool_rounds: int | None = Field(default=None, ge=1, le=5, strict=True)
    tool_result_timeout_s: float | None = Field(default=None, ge=1, le=120, strict=True)

    @field_validator("top_k")
    @classmethod
    def nonzero_top_k(cls, value):
        if value == 0:
            raise ValueError("top_k cannot be zero")
        return value

    @field_validator("instructions", "tts_speaker", "tts_language", "tts_instruct")
    @classmethod
    def blank_is_default(cls, value):
        return value if value and value.strip() else None

    def supported_for(self, model):
        if model not in SUPPORTED_MODELS:
            return False
        return model != "aura" or (self.presence_penalty is None and self.repetition_penalty is None)


class SmartTurnParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, frozen=True)
    candidate_silence_ms: int = Field(ge=32, le=8000, strict=True)
    max_silence_ms: int = Field(ge=32, le=30000, strict=True)
    completion_threshold: float = Field(gt=0, le=1, strict=True)

    @model_validator(mode="after")
    def ordered_pause(self):
        if self.max_silence_ms < self.candidate_silence_ms:
            raise ValueError("max_silence_ms cannot be shorter than candidate_silence_ms")
        return self


Preset = Literal["fast", "balanced", "patient"]
# Unversioned application rows keep their original behavior indefinitely.
_LEGACY_SMART_TURN_PRESETS: dict[Preset, SmartTurnParameters] = {
    "fast": SmartTurnParameters(candidate_silence_ms=300, max_silence_ms=2000, completion_threshold=.5),
    "balanced": SmartTurnParameters(candidate_silence_ms=500, max_silence_ms=3000, completion_threshold=.5),
    "patient": SmartTurnParameters(candidate_silence_ms=1500, max_silence_ms=8000, completion_threshold=.5),
}
# Console selections, independent of the standalone WebUI's Native profiles.
SMART_TURN_PRESETS: dict[Preset, SmartTurnParameters] = {
    "fast": SmartTurnParameters(candidate_silence_ms=300, max_silence_ms=900, completion_threshold=.5),
    "balanced": SmartTurnParameters(candidate_silence_ms=500, max_silence_ms=1500, completion_threshold=.5),
    "patient": SmartTurnParameters(candidate_silence_ms=1000, max_silence_ms=3000, completion_threshold=.5),
}


def legacy_smart_turn(silence_ms: int | None) -> SmartTurnParameters | None:
    if silence_ms is None:
        return None
    return SmartTurnParameters(candidate_silence_ms=silence_ms,
                               max_silence_ms=max(3000, silence_ms), completion_threshold=.5)


class SmartTurnOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: Literal["fast", "balanced", "patient", "custom"]
    parameters: SmartTurnParameters | None = None
    # Older rows stored only the name; no version means the original values.
    preset_version: Literal["console_v1"] | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def custom_only(self):
        if (self.preset == "custom") != (self.parameters is not None):
            raise ValueError("parameters must be supplied exactly for the custom preset")
        if self.preset == "custom" and self.preset_version is not None:
            raise ValueError("custom parameters do not use a preset version")
        return self

    def resolved_parameters(self) -> SmartTurnParameters:
        if self.preset == "custom":
            assert self.parameters is not None
            return self.parameters
        presets = _LEGACY_SMART_TURN_PRESETS if self.preset_version is None else SMART_TURN_PRESETS
        return presets[self.preset]

    def native_values(self):
        return self.resolved_parameters().model_dump()


class SessionDefaults(ServiceSessionDefaults):
    # App-owned JSONB only. None leaves existing Gateway/native defaults untouched.
    smart_turn: SmartTurnOverride | None = None
    asr_parameters: dict[str, str | bool | int | float] | None = Field(default=None, max_length=8)
    llm_thinking_parameters: dict[str, StrictStr | StrictBool | StrictInt] | None = Field(default=None, max_length=3)
    overlap_policy: Literal["barge_in_on_speech", "listen_only", "semantic_interrupt"] | None = None


class DefaultsEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1, strict=True)
    defaults: SessionDefaults


class StageSampling(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    temperature: float = Field(ge=0, le=2, strict=True)
    max_tokens: int = Field(ge=1, le=2048, strict=True)


class DefaultsView(DefaultsEdit):
    service_defaults: SessionDefaults
    inherits_override: bool
    stage_defaults: dict[str, dict[str, str | float | int]]
    smart_turn_presets: dict[Preset, SmartTurnParameters] | None = None
    smart_turn_legacy: SmartTurnParameters | None = None
    smart_turn_saved_parameters: SmartTurnParameters | None = None
    semantic_interrupt_supported: bool = False
    local_asr_options_supported: bool | None = None

    model: Literal["cascade", 'minicpm-o', 'aura']


def native_fields(model):
    prefix = "aura" if model == "aura" else "cascade"
    top = {**TOP, "max_tokens": "max_response_output_tokens" if model == "aura" else "max_tokens"}
    extra = {**EXTRA, "history_turns": prefix + "_history_turns",
             "max_tool_rounds": prefix + "_max_tool_rounds"}
    if model == "aura":
        extra.pop("presence_penalty")
        extra.pop("repetition_penalty")
    return top, extra


class SessionPolicy:
    """Apply the authenticated defaults and enforce the negotiated input and interruption modes."""
    def __init__(self, model, defaults, *, sdk=False):
        self.model = model
        self.sdk_options = sdk and model == "cascade"
        self.input_modalities = None
        self.sdk_started = False
        self.sdk_semantic = False
        self.defaults = SessionDefaults.model_validate(defaults or {})
        self.initialized = False
        self.values = self.defaults.model_dump(exclude_none=True)
        self.has_defaults = bool(self.values.keys() - {"allow_override"})
        self.top, self.extra = native_fields(model)
        self.app_semantic = self.defaults.overlap_policy == SEMANTIC_APP_POLICY
        self.semantic_turn = None
        self.semantic_sdk_text = False
        self.text_policy = None
        if self.app_semantic:
            # The app enum is not a Native overlap-policy value.
            self.values.pop("overlap_policy")

    def _sdk_session(self, session):
        """Consume public options before applying defaults. Native never sees SDK-only fields."""
        semantic = session.get("overlap_policy") == SEMANTIC_APP_POLICY
        if "input_modalities" in session or semantic:
            if self.initialized or self.sdk_started or not self.defaults.allow_override:
                raise ValueError("sdk_override_unavailable")
        if "input_modalities" in session:
            modes = session.pop("input_modalities")
            if modes not in (["text"], ["text", "audio"], ["audio", "text"]):
                raise ValueError("invalid_input_modalities")
            self.input_modalities = ["text"] if modes == ["text"] else ["text", "audio"]
        if self.input_modalities == ["text"]:
            if session.get("turn_detection") is not None or (
                    "overlap_policy" in session and (self.initialized or session["overlap_policy"] not in
                                                     ("barge_in_on_speech", "listen_only", SEMANTIC_APP_POLICY))):
                raise ValueError("text_input_only")
            if not self.initialized:
                session["turn_detection"] = None
        if semantic:
            self.sdk_semantic = True
            self.app_semantic = True
            self.values.pop("overlap_policy", None)
            session.pop("overlap_policy")
        if self.sdk_semantic and self.input_modalities != ["text"]:
            outputs = session.get("modalities", ["text", "audio"])
            if not isinstance(outputs, list) or "audio" not in outputs:
                raise ValueError("invalid_semantic_interrupt")
            turn = session.get("turn_detection", {})
            if (not isinstance(turn, dict) or turn.get("interrupt_response", False) is not False
                    or turn.get("create_response", True) is not True
                    or session.get("playback_commit_policy", "ack_only") != "ack_only"
                    or "overlap_policy" in session):
                raise ValueError("invalid_semantic_interrupt")

    def _check_sdk_input(self, event):
        if event["type"] not in {"session.heartbeat", "session.close"}:
            self.sdk_started = True
        if self.input_modalities is not None and event.get("video_frames"):
            raise ValueError("unsupported_input_modality")
        if self.input_modalities != ["text"]:
            return
        if event["type"] in {"input_audio_buffer.append", "input_audio_buffer.commit"}:
            raise ValueError("text_input_only")
        if event["type"] == "conversation.item.create":
            item = event.get("item")
            if isinstance(item, dict) and item.get("type") != "function_call_output":
                content = item.get("content")
                if not isinstance(content, list) or any(
                    not isinstance(part, dict) or part.get("type") not in {"input_text", "text"}
                    for part in content
                ):
                    raise ValueError("text_input_only")

    def apply(self, event, *, playground_text_input=False, playground_voice_input=False, semantic_route=False):
        if (event["type"] == "input_audio_buffer.append" and self.defaults.video_input is False
                and not self.defaults.allow_override and event.get("video_frames")):
            raise ValueError("video_input_disabled")
        if event["type"] != "session.update":
            if self.sdk_options:
                self._check_sdk_input(event)
            if self.semantic_sdk_text and event["type"] in {"input_audio_buffer.append", "input_audio_buffer.commit"}:
                raise ValueError("semantic_interrupt_reconnect_required")
            if not self.initialized and self.has_defaults:
                if event["type"] not in {"session.close", "session.heartbeat"}:
                    raise ValueError("session_update_required")
            return
        session = event["session"]
        first = not self.initialized
        if self.sdk_options:
            # Turn detection can be nested in audio.input. Check both spellings
            # before deciding whether an explicit SDK request is consistent.
            if ("input_modalities" in session or self.input_modalities is not None
                    or session.get("overlap_policy") == SEMANTIC_APP_POLICY or self.sdk_semantic):
                self._normalize_turn(session)
            self._sdk_session(session)
        self.initialized = True
        values = self.values
        locked = not self.defaults.allow_override

        if self.semantic_sdk_text and (
            session.get("modalities", ["text"]) != ["text"] or session.get("turn_detection") is not None
            or "audio" in session
        ):
            raise ValueError("semantic_interrupt_reconnect_required")
        requested_overlap = session.get("overlap_policy")
        app_semantic = self.app_semantic and self.input_modalities != ["text"] and (
            self.semantic_turn is not None or (first and (locked or requested_overlap is None))
        )
        if app_semantic:
            if not first and requested_overlap not in (None, "listen_only"):
                raise ValueError("semantic_interrupt_reconnect_required")
            # A locked app owns the interruption strategy; a conflicting raw
            # overlap override cannot suppress its semantic policy.
            if first and locked:
                session.pop("overlap_policy", None)

        # Normalize AURA public aliases before merging. Conflicting aliases are rejected.
        if self.model == "aura":
            extra = session.get("extra_body", {})
            for obj, old, new in (
                (session, "max_tokens", "max_response_output_tokens"),
                (extra, "cascade_history_turns", "aura_history_turns"),
                (extra, "cascade_max_tool_rounds", "aura_max_tool_rounds"),
            ):
                if old in obj:
                    if new in obj:
                        raise ValueError("conflicting_session_alias")
                    obj[new] = obj.pop(old)

        def apply_fields(obj, mapping):
            for key, target in mapping.items():
                if key in values and ((first and target not in obj) or (locked and (first or target in obj))):
                    obj[target] = values[key]

        apply_fields(session, self.top)
        extra = session.get("extra_body", {})
        apply_fields(extra, self.extra)
        if extra or "extra_body" in session:
            session["extra_body"] = extra

        app_mode = values.get("vad_mode", "semantic_vad")
        smart = self.defaults.smart_turn if self.model == "cascade" and app_mode == "semantic_vad" else None
        effective_overlap = session.get("overlap_policy")
        sync_overlap = (self.model == "cascade" and "overlap_policy" in session) or ("overlap_policy" in values and (first or locked))
        if sync_overlap and self.model == "cascade":
            self._normalize_turn(session)
        if smart is not None or app_semantic:
            # The pinned Native contract accepts both locations. Apply app
            # policy to either form before forwarding a single canonical value.
            self._normalize_turn(session)
            if locked and "turn_detection" in session and session["turn_detection"] is None:
                # Output modalities do not identify the input mode. Only the
                # authenticated Playground can negotiate text input separately.
                if not playground_text_input and session.get("modalities") != ["text"]:
                    raise ValueError("turn_detection_locked")

        # A null detector disables the microphone path, not text interruption.
        # Keep Native VAD off. Carry the authenticated strategy separately,
        # since Native always normalizes a null detector to listen_only.
        if first and self.model == "cascade" and (playground_text_input or self.input_modalities == ["text"]
                or (session.get("turn_detection", {}) is None and self.input_modalities is None)):
            self.text_policy = session.get("overlap_policy", self.defaults.overlap_policy)
            if self.sdk_semantic:
                self.text_policy = SEMANTIC_APP_POLICY
            if self.text_policy == SEMANTIC_APP_POLICY:
                if not semantic_route:
                    raise ValueError("semantic_interrupt_route_unavailable")
                self.semantic_sdk_text = not playground_text_input and self.input_modalities is None
        if self.text_policy is not None:
            if (self.text_policy not in ("listen_only", "barge_in_on_speech", SEMANTIC_APP_POLICY)
                    or session.get("turn_detection") is not None
                    or session.get("playback_commit_policy", "ack_only") != "ack_only"
                    or (not first and requested_overlap not in (None, self.text_policy))):
                raise ValueError("invalid_text_overlap")
            session.update(turn_detection=None, overlap_policy="listen_only", playback_commit_policy="ack_only")
            session.setdefault("extra_body", {})[TEXT_POLICY] = self.text_policy
            app_semantic = False
        if app_semantic:
            if (not semantic_route or session.get("turn_detection", {}) is None
                    or (not first and "modalities" in session and "audio" not in session["modalities"])):
                raise ValueError("semantic_interrupt_route_unavailable")
            if self.semantic_turn is not None and "turn_detection" not in session:
                session["turn_detection"] = dict(self.semantic_turn)

        # Preserve explicit text sessions; never enable the camera implicitly.
        if session.get("turn_detection", {}) is not None or self.input_modalities == ["text"]:
            if self.input_modalities != ["text"] and (first or locked) and ("vad_mode" in values or "silence_ms" in values or smart is not None):
                turn = session.get("turn_detection", {})
                if not isinstance(turn, dict):
                    raise ValueError("invalid_turn_detection")
                if locked and turn.get("type") != app_mode:
                    turn = {}
                mode = turn.setdefault("type", app_mode)
                turn.setdefault("create_response", True)
                if smart is not None and app_mode == mode == "semantic_vad":
                    # These explicit app options take precedence over the legacy
                    # silence-derived pair; an unlocked client keeps explicit fields.
                    if locked:
                        turn["eagerness"] = "auto"
                        turn.update(smart.native_values())
                    else:
                        turn.setdefault("eagerness", "auto")
                        for field, setting in smart.native_values().items():
                            turn.setdefault(field, setting)
                elif "silence_ms" in values:
                    field = "candidate_silence_ms" if mode == "semantic_vad" else "silence_duration_ms"
                    if locked or field not in turn:
                        turn[field] = values["silence_ms"]
                    if mode == "semantic_vad":
                        turn.setdefault("eagerness", "auto")
                        if locked or "max_silence_ms" not in turn:
                            turn["max_silence_ms"] = max(3000, values["silence_ms"])
                session["turn_detection"] = turn
            if (first or locked) and ("output_audio" in values or "output_text" in values):
                if locked or "modalities" not in session:
                    session["modalities"] = [m for m in ("text", "audio") if values.get("output_" + m, True)]
            if locked and values.get("video_input") is False and isinstance(session.get("modalities"), list):
                session["modalities"] = [m for m in session["modalities"] if m != "video"]

        if app_semantic:
            modalities = session.get("modalities")
            # Only the authenticated voice Playground handshake expressly
            # separates microphone input from the initial reply modalities.
            text_output = first and playground_voice_input and modalities == ["text"]
            if ((first or modalities is not None) and not text_output and
                    (not isinstance(modalities, list) or "audio" not in modalities)):
                # Native defaults to both channels if the first SDK request
                # omits modalities and the app has no explicit output limit.
                if first and modalities is None and values.get("output_audio") is not False:
                    session["modalities"] = ["text", "audio"]
                else:
                    raise ValueError("semantic_interrupt_route_unavailable")
            turn = session.setdefault("turn_detection", {"type": app_mode})
            if not isinstance(turn, dict) or turn.get("type", app_mode) not in ("semantic_vad", "server_vad"):
                raise ValueError("invalid_turn_detection")
            turn.setdefault("type", app_mode)
            turn.update(interrupt_response=False, create_response=True)
            self.semantic_turn = dict(turn)
            session["overlap_policy"] = "listen_only"
            session["playback_commit_policy"] = "ack_only"
            session.setdefault("extra_body", {})[SEMANTIC_WIRE_FIELD] = True

        # The effective allowed strategy drives the Native VAD interruption
        # bit, even when a semantic app default was removed from ``values``
        # and replaced by a client's non-semantic strategy. Do not touch null
        # (model-owned turns), text policy, or unrelated updates.
        if sync_overlap and not app_semantic and self.text_policy is None:
            policy = session.get("overlap_policy", values.get("overlap_policy"))
            if policy not in ("listen_only", "barge_in_on_speech"):
                raise ValueError("invalid_overlap_policy")
            if "turn_detection" not in session:
                # Native omission leaves the detector unchanged. A later
                # policy-only update could otherwise diverge from the actual
                # detector, so require its explicit configuration rather than
                # replaying an unacknowledged previous candidate.
                if (self.model == "cascade" and not first and effective_overlap is not None
                        and not (locked and "overlap_policy" in values)):
                    raise ValueError("turn_detection_required_for_overlap_override")
                if (self.model == "cascade" and first
                        and (playground_voice_input or self.input_modalities == ["text", "audio"])):
                    session["turn_detection"] = {"type": app_mode}
            if isinstance(session.get("turn_detection"), dict):
                session["turn_detection"]["interrupt_response"] = policy == "barge_in_on_speech"

    @staticmethod
    def _normalize_turn(session):
        audio = session.get("audio")
        audio_input = audio.get("input") if isinstance(audio, dict) else None
        if isinstance(audio_input, dict) and "turn_detection" in audio_input:
            turn = audio_input.pop("turn_detection")
            if "turn_detection" in session and session["turn_detection"] != turn:
                raise ValueError("conflicting_turn_detection")
            session["turn_detection"] = turn
