"""Persisted app preferences; never accept network destinations or credentials."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SUPPORTED_MODELS = {"cascade-local", "cascade-api", "aura"}
TOP = {"instructions": "instructions", "temperature": "temperature",
       "overlap_policy": "overlap_policy"}
EXTRA = {"top_p": "top_p", "top_k": "top_k", "min_p": "min_p",
         "presence_penalty": "presence_penalty", "repetition_penalty": "repetition_penalty",
         "tts_speaker": "tts_speaker", "tts_language": "tts_language",
         "tts_instruct": "tts_instruct", "tool_result_timeout_s": "tool_result_timeout_s"}


class SessionDefaults(BaseModel):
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
        if model == "cascade-api":
            return self.top_k is None and self.min_p is None and self.repetition_penalty is None
        return model != "aura" or (self.presence_penalty is None and self.repetition_penalty is None)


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

    model: Literal['cascade-local', 'cascade-api', 'minicpm-o', 'aura']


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
    """A snapshot fixed at authentication. Apply defaults only, not transport controls."""
    def __init__(self, model, defaults):
        self.model = model
        self.defaults = SessionDefaults.model_validate(defaults or {})
        self.initialized = False
        self.values = self.defaults.model_dump(exclude_none=True)
        self.has_defaults = bool(self.values.keys() - {"allow_override"})
        self.top, self.extra = native_fields(model)

    def apply(self, event):
        if (event["type"] == "input_audio_buffer.append" and self.defaults.video_input is False
                and not self.defaults.allow_override and event.get("video_frames")):
            raise ValueError("video_input_disabled")
        if event["type"] != "session.update":
            if not self.initialized and self.has_defaults:
                if event["type"] not in {"session.close", "session.heartbeat"}:
                    raise ValueError("session_update_required")
            return
        session = event["session"]
        first = not self.initialized
        self.initialized = True
        values = self.values
        locked = not self.defaults.allow_override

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

        # Preserve explicit text sessions; never enable the camera implicitly.
        if session.get("turn_detection", {}) is not None:
            if (first or locked) and ("vad_mode" in values or "silence_ms" in values):
                turn = session.get("turn_detection", {})
                if not isinstance(turn, dict):
                    raise ValueError("invalid_turn_detection")
                mode = values.get("vad_mode", "semantic_vad")
                if locked and turn.get("type") != mode:
                    turn = {}
                mode = turn.setdefault("type", mode)
                turn.setdefault("create_response", True)
                if "silence_ms" in values:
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

        # A locked/default overlap strategy must also control VAD interruption.
        # Text-only sessions explicitly set turn_detection=null; keep that intact.
        if "overlap_policy" in values and (first or locked):
            policy = session.get("overlap_policy", values["overlap_policy"])
            if policy not in ("listen_only", "barge_in_on_speech"):
                raise ValueError("invalid_overlap_policy")
            if isinstance(session.get("turn_detection"), dict):
                session["turn_detection"]["interrupt_response"] = policy == "barge_in_on_speech"
