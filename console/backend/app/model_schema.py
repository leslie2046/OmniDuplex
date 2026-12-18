"""Trusted, packaged YAML only. Model names never become filesystem paths."""
from functools import lru_cache
from pathlib import Path

import yaml
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field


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
    features: list[str]
    parameters: list[str]


class ModelCatalog(BaseModel):
    rules: dict[str, Rule]
    profiles: dict[str, ModelProfile]
    providers: dict[str, dict[str, ModelProfile]]


@lru_cache
def catalog() -> ModelCatalog:
    source = Path(__file__).with_name("providers") / "models.yaml"
    result = ModelCatalog.model_validate(yaml.safe_load(source.read_text(encoding="utf8")))
    for profile in [*result.profiles.values(), *(p for group in result.providers.values() for p in group.values())]:
        if set(profile.parameters) - result.rules.keys():
            raise ValueError("unknown provider parameter")
    return result


def validate_parameters(defaults, mode, preset=None, model_id=None):
    spec = catalog()
    profile = spec.providers.get(preset, {}).get(model_id, spec.profiles[mode])
    allowed = set(profile.parameters + spec.profiles["tts"].parameters)
    for key, value in defaults.model_dump(exclude_none=True).items():
        rule = spec.rules.get(key)
        if not rule:
            continue
        if (key not in allowed or value in rule.exclude
                or (rule.min is not None and value < rule.min)
                or (rule.max is not None and value > rule.max)
                or (rule.length is not None and len(value) > rule.length)):
            raise HTTPException(422, "unsupported_session_defaults")
