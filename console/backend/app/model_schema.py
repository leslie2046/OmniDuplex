"""Trusted, packaged YAML only. Model names never become filesystem paths."""
from functools import lru_cache
from pathlib import Path
from typing import Literal

import yaml
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .provider_presets import PRESETS


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    min: float | None = None
    max: float | None = None
    step: float | None = None
    default: float | str | None = None
    length: int | None = None
    exclude: list[int] = Field(default_factory=list)


class ModelProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    features: list[str]
    parameters: list[str]
    overrides: dict[str, Rule] = Field(default_factory=dict)


class Preset(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)
    model: str
    kind: Literal["llm", "asr"]
    aliases: list[str] = Field(default_factory=list)
    features: list[str] = Field(min_length=1)
    parameters: list[str]
    limits: dict[str, dict[Literal["min", "max"], float]] = Field(default_factory=dict)


class ModelCatalog(BaseModel):
    rules: dict[str, Rule]
    profiles: dict[str, ModelProfile]
    providers: dict[str, dict[str, ModelProfile]] = Field(default_factory=dict)
    asr_providers: dict[str, dict[str, ModelProfile]] = Field(default_factory=dict)


def load_catalog(root: Path) -> ModelCatalog:
    result = ModelCatalog.model_validate(yaml.safe_load((root / "models.yaml").read_text(encoding="utf8")))
    for profile in result.profiles.values():
        if set(profile.parameters) - result.rules.keys():
            raise ValueError("unknown provider parameter")
    for path in sorted(root.glob("*/*.yaml")):
        provider = path.parent.name
        if provider not in PRESETS:
            raise ValueError(f"unknown provider: {path}")
        entry = Preset.model_validate(yaml.safe_load(path.read_text(encoding="utf8")))
        asr = entry.kind == "asr"
        base = result.profiles["asr" if asr else provider if provider in result.profiles else "cascade-api"]
        if (not set(entry.parameters) <= set(base.parameters)
                or len(set(entry.parameters)) != len(entry.parameters)
                or not entry.limits.keys() <= set(entry.parameters)):
            raise ValueError(f"invalid parameters: {path}")
        profile = ModelProfile(features=entry.features, parameters=entry.parameters)
        for key, bounds in entry.limits.items():
            rule = result.rules[key]
            narrowed = rule.model_copy(update=bounds)
            if (rule.min is None or rule.max is None
                    or not rule.min <= narrowed.min <= narrowed.max <= rule.max
                    or (rule.default is not None and not narrowed.min <= rule.default <= narrowed.max)):
                raise ValueError(f"invalid limits: {path}")
            profile.overrides[key] = narrowed
        group = (result.asr_providers if asr else result.providers).setdefault(provider, {})
        for name in [entry.model, *entry.aliases]:
            if name.casefold() in group:
                raise ValueError(f"duplicate model: {path} {name}")
            group[name.casefold()] = profile
    return result


@lru_cache
def catalog() -> ModelCatalog:
    return load_catalog(Path(__file__).with_name("providers"))


def model_profile(preset, model_id, kind="llm", thinking=False):
    spec = catalog()
    key = (model_id or "").casefold()
    if kind == "asr":
        return spec.asr_providers.get(preset, {}).get(key, spec.profiles["asr"])
    if preset == "deepseek" and thinking and key != "deepseek-reasoner":
        return spec.profiles["deepseek-thinking"]
    fallback = spec.profiles.get(preset) if preset in PRESETS else None
    return spec.providers.get(preset, {}).get(key, fallback or spec.profiles["cascade-api"])


def validate_parameters(defaults, mode, preset=None, model_id=None, thinking=False):
    spec = catalog()
    profile = model_profile(preset, model_id, thinking=thinking) if mode == "cascade-api" else spec.profiles[mode]
    allowed = set(profile.parameters + spec.profiles["tts"].parameters)
    for key, value in defaults.model_dump(exclude_none=True).items():
        rule = profile.overrides.get(key) or spec.rules.get(key)
        if not rule:
            continue
        if (key not in allowed or value in rule.exclude
                or (rule.min is not None and value < rule.min)
                or (rule.max is not None and value > rule.max)
                or (rule.length is not None and len(value) > rule.length)):
            raise HTTPException(422, "unsupported_session_defaults")
