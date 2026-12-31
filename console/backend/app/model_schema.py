"""Trusted, packaged YAML only. Model names never become filesystem paths."""
from functools import lru_cache
import math
from pathlib import Path
from typing import Literal

import yaml
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .provider_presets import PRESETS
from .asr_parameters import is_stream_model


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    help: str | None = None
    min: float | None = None
    max: float | None = None
    step: float | None = None
    default: float | str | None = None
    length: int | None = None
    exclude: list[int] = Field(default_factory=list)


class Localized(BaseModel):
    zh_Hans: str
    en_US: str


class ThinkingCapability(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["toggle", "fixed"]
    adapter: Literal["deepseek", "qwen", "siliconflow", "minimax"]
    display: Literal["reasoning_content"] | None = None


class Properties(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["chat", "transcription"]
    context_size: int | None = Field(default=None, gt=0)
    file_upload_limit: int | None = Field(default=None, gt=0)
    supported_file_extensions: str | None = None
    asr_mode: Literal["streaming", "non_streaming"] | None = None
    adapter: str | None = None
    ready_only_preconnect: bool | None = Field(default=None, strict=True)
    app_thinking: ThinkingCapability | None = None


class SamplingProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parameters: list[str]
    overrides: dict[str, Rule]


class ThinkingSampling(BaseModel):
    model_config = ConfigDict(extra="forbid")
    disabled: SamplingProfile
    enabled: SamplingProfile


class ModelProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    features: list[str]
    parameters: list[str]
    models: list[str] = Field(default_factory=list)
    overrides: dict[str, Rule] = Field(default_factory=dict)
    label: Localized | None = None
    model_properties: Properties | None = None
    asr_parameters: list["Parameter"] = Field(default_factory=list)
    llm_thinking_parameters: list["Parameter"] = Field(default_factory=list)
    llm_thinking_sampling: ThinkingSampling | None = None


class Parameter(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    name: str = Field(min_length=1)
    scope: Literal["session", "upstream", "thinking"]
    type: Literal["int", "float", "string", "boolean"]
    use_template: str | None = None
    label: Localized | None = None
    help: Localized | None = None
    required: bool = False
    default: float | int | str | bool | None = None
    min: float | None = None
    max: float | None = None
    step: float | None = Field(default=None, gt=0)
    options: list[str] | None = None


FEATURES = {
    "text-generation": "文本生成", "streaming": "流式输出", "tool-call": "工具调用",
    "reasoning": "推理", "vision": "视觉理解", "code-generation": "代码生成",
    "instruction-following": "指令对话", "transcription": "语音转写", "multilingual": "多语言",
    "multi-tool-call": "并行工具调用", "stream-tool-call": "流式工具调用",
    "structured-output": "结构化输出", "video": "视频理解", "agent-thought": "智能体推理",
}


class Preset(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)
    model: str
    label: Localized
    model_type: Literal["llm", "speech2text"]
    platforms: list[str] | None = None
    aliases: list[str] = Field(default_factory=list)
    features: list[str] = Field(min_length=1)
    model_properties: Properties
    parameter_rules: list[Parameter]
    reference: str | None = None


def compile_profile(entry: Preset, base: ModelProfile, rules: dict[str, Rule]) -> ModelProfile:
    if entry.platforms is not None and entry.model_properties.adapter != "qianwen_streaming":
        raise ValueError("Unexpected Audio platforms")
    if (entry.model_type == "llm") != (entry.model_properties.mode == "chat"):
        raise ValueError("model type does not match mode")
    if entry.model_properties.adapter and (entry.model_type != "speech2text" or entry.model_properties.asr_mode != "streaming"):
        raise ValueError("ASR adapter requires streaming speech2text")
    if entry.model_properties.ready_only_preconnect is not None and (
            entry.model_type != "speech2text" or entry.model_properties.asr_mode != "streaming"):
        raise ValueError("Ready-only preconnect requires streaming speech2text")
    if entry.model_properties.asr_mode and entry.model_type != "speech2text":
        raise ValueError("asr mode requires speech2text")
    if set(entry.features) - FEATURES.keys():
        raise ValueError("unknown model feature")
    profile = ModelProfile(features=[FEATURES[f] for f in entry.features], parameters=[],
                           label=entry.label, model_properties=entry.model_properties)
    seen = set()
    for param in entry.parameter_rules:
        if param.name in seen:
            raise ValueError(f"duplicate parameter: {param.name}")
        seen.add(param.name)
        if param.scope == "thinking":
            profile.llm_thinking_parameters.append(param)
            continue
        if param.scope == "upstream":
            if param.use_template or param.name in base.parameters:
                raise ValueError(f"ambiguous upstream parameter: {param.name}")
            if param.options and param.default is not None and param.default not in param.options:
                raise ValueError(f"invalid upstream option: {param.name}")
            if entry.model_type == "speech2text" and entry.model_properties.asr_mode == "streaming":
                if (not param.label or param.type not in {"string", "boolean", "int"} or param.required
                        or param.type == "string" and (not param.options or len(set(param.options)) != len(param.options))
                        or param.type == "boolean" and (type(param.default) is not bool or param.options is not None)
                        or param.type == "int" and param.options is not None
                        or param.type != "int" and any(value is not None for value in (param.min, param.max, param.step))):
                    raise ValueError(f"invalid ASR parameter: {param.name}")
                profile.asr_parameters.append(param)
            continue
        key = param.use_template
        if (key not in base.parameters or key in profile.overrides
                or param.name not in ({key, "max_completion_tokens"} if key == "max_tokens" else {key})):
            raise ValueError(f"unsupported session parameter: {param.name}")
        limit = rules[key]
        integer = key == "max_tokens"
        if (param.type != ("int" if integer else "float") or param.label is None
                or param.min is None or param.max is None or param.step != limit.step
                or param.required or param.options is not None):
            raise ValueError(f"invalid session parameter: {key}")
        default = param.default
        if default is not None and (type(default) not in (int, float) or not param.min <= default <= param.max):
            raise ValueError(f"invalid default: {key}")
        if integer and any(v is not None and int(v) != v for v in (param.min, param.max, default)):
            raise ValueError(f"expected integer bounds: {key}")
        lo, hi = max(limit.min, param.min), min(limit.max, param.max)
        if integer and entry.model_properties.context_size:
            hi = min(hi, entry.model_properties.context_size)
        if lo > hi:
            raise ValueError(f"no supported range: {key}")
        # Keep the upstream definition intact. Controls must fit the gateway.
        if default is not None:
            default = min(hi, max(lo, default))
        profile.parameters.append(key)
        profile.overrides[key] = Rule(label=param.label.zh_Hans, min=lo, max=hi,
                                      step=param.step, default=default, exclude=limit.exclude,
                                      help=param.help.zh_Hans if param.help else None)
    return profile


class ModelCatalog(BaseModel):
    rules: dict[str, Rule]
    profiles: dict[str, ModelProfile]
    providers: dict[str, dict[str, ModelProfile]] = Field(default_factory=dict)
    asr_providers: dict[str, dict[str, ModelProfile]] = Field(default_factory=dict)
    local_tts_default_voices: dict[str, str] = Field(default_factory=dict)


def load_catalog(root: Path) -> ModelCatalog:
    result = ModelCatalog.model_validate(yaml.safe_load((root / "models.yaml").read_text(encoding="utf8")))
    for profile in result.profiles.values():
        if set(profile.parameters) - result.rules.keys():
            raise ValueError("unknown provider parameter")
    from omniduplex_native.asr_model_profiles import load_stream_models
    declared_streams = load_stream_models(root)
    for path in sorted(root.glob("*/*.yaml")):
        provider = path.parent.name
        if provider not in PRESETS:
            raise ValueError(f"unknown provider: {path}")
        raw = yaml.safe_load(path.read_text(encoding="utf8"))
        from omniduplex_native.llm_thinking_profiles import compile_profile as compile_thinking
        compile_thinking(provider, raw)
        entry = Preset.model_validate(raw)
        asr = entry.model_type == "speech2text"
        if asr and entry.model_properties.asr_mode == "streaming" and entry.model not in declared_streams:
            raise ValueError("unsupported streaming ASR declaration")
        base = result.profiles["asr" if asr else provider if provider in result.profiles else "hosted_llm"]
        try:
            profile = compile_profile(entry, base, result.rules)
        except ValueError as exc:
            raise ValueError(f"{path}: {exc}") from exc
        group = (result.asr_providers if asr else result.providers).setdefault(provider, {})
        for name in [entry.model, *entry.aliases]:
            if name.casefold() in group:
                raise ValueError(f"duplicate model: {path} {name}")
            group[name.casefold()] = profile
    return result


@lru_cache
def catalog() -> ModelCatalog:
    result = load_catalog(Path(__file__).with_name("providers"))
    from .protocol import NATIVE_TTS_MODEL
    from omniduplex_native.api_tts_profile import local_tts_supports_instructions, provider_catalog
    # Published reference defaults, not live Head session parameters.
    result.local_tts_default_voices = {
        model: voice for model, profile in provider_catalog().get("native_qwen3_tts", {}).get("models", {}).items()
        if isinstance(voice := profile.get("default_voice"), str) and voice in profile.get("voices", ())
    }
    local = result.profiles["tts"].model_copy(deep=True)
    if not local_tts_supports_instructions(NATIVE_TTS_MODEL):
        local.parameters.remove("tts_instruct")
        local.features = [feature for feature in local.features if feature != "风格提示"]
    result.profiles["cascade_tts"] = local
    return result


def model_profile(preset, model_id, kind="llm", thinking=False):
    spec = catalog()
    key = (model_id or "").casefold()
    if kind == "asr":
        profile = spec.asr_providers.get(preset, {}).get(key, spec.profiles["asr"])
        # The exact runtime identity, not casefold or an alias, controls admission.
        if profile.model_properties and profile.model_properties.asr_mode == "streaming" and not is_stream_model(model_id, preset):
            return spec.profiles["asr"]
        return profile
    fallback = spec.profiles.get(preset) if preset in PRESETS else None
    profile = spec.providers.get(preset, {}).get(key, fallback or spec.profiles["hosted_llm"])
    if profile.llm_thinking_parameters:
        enable_reference = False if preset == "deepseek" and thinking is None else thinking
        enabled_parameters = [
            key for key in profile.parameters
            if preset != "deepseek" or key in spec.profiles["deepseek-thinking"].parameters
        ]
        # Both views derive from the same effective model rules used for
        # server validation; the editor can change app thinking without a
        # stale provider-default-only sampling profile.
        conditional = ThinkingSampling(
            disabled=SamplingProfile(parameters=profile.parameters, overrides=profile.overrides),
            enabled=SamplingProfile(parameters=enabled_parameters,
                                    overrides={k: r for k, r in profile.overrides.items()
                                               if k in enabled_parameters}),
        )
        profile = profile.model_copy(update={
            "llm_thinking_sampling": conditional,
            "llm_thinking_parameters": [
                param.model_copy(update={"default": enable_reference}) if param.name == "enable_thinking" else param
                for param in profile.llm_thinking_parameters
            ],
        })
    if preset == "deepseek" and thinking:
        allowed = spec.profiles["deepseek-thinking"]
        active = profile.llm_thinking_sampling.enabled if profile.llm_thinking_sampling else None
        return profile.model_copy(update={
            "features": allowed.features,
            "parameters": active.parameters if active else [k for k in profile.parameters if k in allowed.parameters],
            "overrides": active.overrides if active else {k: r for k, r in profile.overrides.items() if k in allowed.parameters},
        })
    return profile


def validate_sampling_values(profile, values):
    """Reject explicit unsupported sampling. No worker inference defaults here."""
    rules = catalog().rules
    sampling = set(catalog().profiles["cascade"].parameters)
    for key, value in values.items():
        if key not in sampling or value is None:
            continue
        rule = profile.overrides.get(key) or rules.get(key)
        if (key not in profile.parameters or rule is None
                or type(value) not in (int, float) or type(value) is float and not math.isfinite(value)
                or key in {"max_tokens", "top_k"} and type(value) is not int
                or value in rule.exclude
                or rule.min is not None and value < rule.min
                or rule.max is not None and value > rule.max):
            raise ValueError("unsupported_model_sampling")


def validate_parameters(defaults, mode, preset=None, model_id=None, thinking=False):
    spec = catalog()
    profile = model_profile(preset, model_id, thinking=thinking) if mode == "cascade" and (preset or model_id not in (None, "local")) else spec.profiles[mode]
    allowed = set(profile.parameters + spec.profiles["tts"].parameters)
    values = defaults.model_dump(exclude_none=True)
    try:
        validate_sampling_values(profile, values)
    except ValueError:
        raise HTTPException(422, "unsupported_session_defaults") from None
    for key, value in values.items():
        rule = profile.overrides.get(key) or spec.rules.get(key)
        if not rule:
            continue
        if (key not in allowed or value in rule.exclude
                or (rule.min is not None and value < rule.min)
                or (rule.max is not None and value > rule.max)
                or (rule.length is not None and len(value) > rule.length)):
            raise HTTPException(422, "unsupported_session_defaults")
