"""Explicit, packaged model capabilities for application thinking overrides.

No capability is inferred from a model name, reasoning feature tag or existing
upstream metadata. The Console and API Worker will use the same declarations.
An empty override deliberately preserves the current ProviderModel/runtime
defaults. This module does not enable any existing model by itself.
"""
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import yaml

from omniduplex_native.asr_model_profiles import model_root

MODE = "enable_thinking"
EFFORT = "reasoning_effort"
BUDGET = "thinking_budget"
# Existing API adapter families only. Do not map arbitrary user-supplied keys.
FIELDS = {
    "deepseek": frozenset((MODE, EFFORT)),
    "qwen": frozenset((MODE, EFFORT, BUDGET)),
    "siliconflow": frozenset((MODE, EFFORT, BUDGET)),
    "minimax": frozenset((MODE, EFFORT)),
}


@dataclass(frozen=True)
class Rule:
    kind: str
    options: tuple[str, ...] = ()
    minimum: int | None = None
    maximum: int | None = None

    def check(self, value):
        if self.kind == "boolean":
            return type(value) is bool
        if self.kind == "enum":
            return type(value) is str and value in self.options
        return type(value) is int and self.minimum <= value <= self.maximum


@dataclass(frozen=True)
class Profile:
    mode: str
    adapter: str
    rules: dict[str, Rule]
    display: str | None = None


def compile_profile(provider, entry):
    """Accept only deliberately application-scoped fields, never upstream hints."""
    props = entry.get("model_properties") or {}
    capability = props.get("app_thinking")
    params = [p for p in entry.get("parameter_rules", []) if p.get("scope") == "thinking"]
    if capability is None:
        if params:
            raise ValueError("Thinking fields require an explicit capability")
        return None
    if (entry.get("model_type") != "llm" or props.get("mode") != "chat"
            or not isinstance(capability, dict) or not {"mode", "adapter"} <= set(capability) <= {"mode", "adapter", "display"}
            or ("display" in capability and (capability["display"] != "reasoning_content" or provider not in ("deepseek", "qwen", "siliconflow")))
            or capability["mode"] not in ("toggle", "fixed")
            or capability["adapter"] != provider or provider not in FIELDS):
        raise ValueError("Invalid application thinking capability")
    mode = capability["mode"]
    result = {}
    for param in params:
        name = param.get("name")
        if (name not in FIELDS[provider] or name in result
                or param.get("use_template") is not None or param.get("required")
                or set(param.get("label") or {}) != {"zh_Hans", "en_US"}):
            raise ValueError("Invalid application thinking parameter")
        if name == MODE:
            if (param.get("type") != "boolean" or mode != "toggle"
                    or any(param.get(k) is not None for k in ("options", "min", "max", "step"))):
                raise ValueError("Invalid thinking mode rule")
            rule = Rule("boolean")
        elif name == EFFORT:
            opts = param.get("options")
            if (param.get("type") != "string" or not isinstance(opts, list) or not opts
                    or any(type(v) is not str or not v or len(v) > 24 or v == "none" for v in opts)
                    or len(set(opts)) != len(opts)
                    or any(param.get(k) is not None for k in ("min", "max", "step"))):
                raise ValueError("Invalid thinking effort rule")
            rule = Rule("enum", tuple(opts))
        else:
            lo, hi = param.get("min"), param.get("max")
            if (param.get("type") != "int" or type(lo) is not int or type(hi) is not int
                    or lo < 1 or hi < lo or param.get("step") != 1 or param.get("options") is not None):
                raise ValueError("Invalid thinking budget rule")
            rule = Rule("int", minimum=lo, maximum=hi)
        default = param.get("default")
        if default is not None and not rule.check(default):
            raise ValueError("Invalid thinking parameter reference default")
        result[name] = rule
    if mode == "toggle" and MODE not in result:
        raise ValueError("Toggle capability requires a mode parameter")
    if mode == "fixed" and MODE in result:
        raise ValueError("Fixed thinking mode is not configurable")
    return Profile(mode, provider, result, capability.get("display"))


def load_thinking_profiles(root: Path):
    profiles = {}
    seen = set()
    for path in sorted(root.glob("*/*.yaml")):
        entry = yaml.safe_load(path.read_text(encoding="utf8"))
        if entry.get("model_type") != "llm":
            # Reject erroneous thinking declarations on other model kinds.
            if (entry.get("model_properties") or {}).get("app_thinking") is not None:
                raise ValueError("Thinking requires LLM")
            continue
        profile = compile_profile(path.parent.name, entry)
        for model in [entry["model"], *entry.get("aliases", [])]:
            key = path.parent.name, model.casefold()
            if key in seen:
                raise ValueError("Duplicate LLM identity")
            seen.add(key)
            if profile is not None:
                profiles[key] = profile
    return profiles


@lru_cache(maxsize=1)
def thinking_profiles():
    return load_thinking_profiles(model_root())


def profile_for(provider, model):
    return thinking_profiles().get((provider, (model or "").casefold()))


def validate_overrides(profile, values, inherited=None):
    """Validate explicit app overrides without changing historical defaults.

    A dependent effort/budget is legal only for an effectively enabled mode.
    Unknown service defaults never imply an enabled mode. Fixed models can
    expose supported subparameters but not an on/off override.
    """
    if values is None or values == {}:
        return {}
    if not isinstance(values, dict) or profile is None:
        raise ValueError("Unsupported application thinking parameters")
    for key, value in values.items():
        rule = profile.rules.get(key)
        if rule is None or not rule.check(value):
            raise ValueError("Unsupported application thinking parameters")
    if profile.mode == "fixed" and inherited is False:
        raise ValueError("Conflicting provider default")
    enabled = True if profile.mode == "fixed" else values.get(MODE, inherited)
    if (EFFORT in values or BUDGET in values) and enabled is not True:
        raise ValueError("Thinking parameters require enabled thinking")
    return dict(values)


def wire_overrides(profile, values, inherited=None):
    """Render only verified, explicit overrides; never forward a generic map.

    These fields must merge with the existing adapter's normal payload before
    request submission. Mode is also used for sampling/tool safety checks.
    """
    values = validate_overrides(profile, values, inherited)
    if not values:
        return {}
    payload = {}
    enabled = values.get(MODE)
    if enabled is not None:
        if profile.adapter == "deepseek":
            payload["thinking"] = {"type": "enabled" if enabled else "disabled"}
        elif profile.adapter == "minimax":
            payload["thinking"] = {"type": "adaptive" if enabled else "disabled"}
        else:
            payload[MODE] = enabled
    if EFFORT in values:
        if profile.adapter == "minimax":
            payload["output_config"] = {"effort": values[EFFORT]}
        else:
            payload[EFFORT] = values[EFFORT]
    if BUDGET in values:
        payload[BUDGET] = values[BUDGET]
    return payload


def validate_claim(values):
    """Bound the signed/worker wire map before selecting the authoritative model."""
    if (not isinstance(values, dict) or set(values) - {MODE, EFFORT, BUDGET}
            or MODE in values and type(values[MODE]) is not bool
            or EFFORT in values and (type(values[EFFORT]) is not str or not 1 <= len(values[EFFORT]) <= 24)
            or BUDGET in values and (type(values[BUDGET]) is not int or not 1 <= values[BUDGET] <= 2147483647)):
        raise ValueError("Invalid application thinking parameters")
    return dict(values)


def apply_thinking(config, values):
    """Only a freshly authorized request may overlay an immutable cached config."""
    from dataclasses import replace
    from omniduplex_native.api_llm import ApiLLMError

    if not values:
        return config
    profile = profile_for(config.provider, config.model)
    try:
        values = validate_overrides(profile, validate_claim(values), config.enable_thinking)
        if profile.mode == "fixed" and config.enable_thinking is False:
            raise ValueError("Conflicting provider default")
    except ValueError:
        raise ApiLLMError("Unsupported application thinking parameters") from None
    return replace(config, enable_thinking=values.get(MODE, config.enable_thinking),
                   thinking_parameters=tuple(values.items()))
