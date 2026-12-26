"""Native sampling capabilities from the same packaged YAML as Console.

The Native Stage sees both explicit, Gateway-validated values and vLLM
implicit sampling defaults, without provenance. Consequently unsupported or
out-of-range stage defaults are omitted, not coerced or rejected. Every
valid explicit Gateway value survives the same profile, subject to the
actual adapter's supported wire keys. This is not a token-context limiter.
"""
from functools import lru_cache
from pathlib import Path

import yaml

from omniduplex_native.asr_model_profiles import model_root


def _bounds(rule, parameter=None, context_size=None, *, key):
    parameter = parameter or {}
    lo = max(rule["min"], parameter.get("min", rule["min"]))
    hi = min(rule["max"], parameter.get("max", rule["max"]))
    if key == "max_tokens" and context_size is not None:
        hi = min(hi, context_size)
    if lo > hi:
        raise ValueError("Invalid LLM model sampling range")
    return lo, hi, frozenset(rule.get("exclude", []))


def load_profiles(root: Path):
    common = yaml.safe_load((root / "models.yaml").read_text(encoding="utf-8"))
    rules = common["rules"]
    profiles = common["profiles"]

    def fallback(name):
        base = profiles.get(name, profiles["hosted_llm"])
        return {key: _bounds(rules[key], key=key) for key in base["parameters"]}

    registered = {}
    for path in sorted(root.glob("*/*.yaml")):
        entry = yaml.safe_load(path.read_text(encoding="utf-8"))
        if entry.get("model_type") != "llm":
            continue
        if entry.get("model_properties", {}).get("mode") != "chat":
            raise ValueError("Invalid LLM model mode")
        provider = path.parent.name
        base = fallback(provider)
        compiled = {}
        context_size = entry["model_properties"].get("context_size")
        for param in entry["parameter_rules"]:
            if param.get("scope") != "session":
                continue
            key = param["use_template"]
            if (key not in base or key in compiled or
                    param.get("name") not in ({key, "max_completion_tokens"} if key == "max_tokens" else {key}) or
                    param.get("type") != ("int" if key == "max_tokens" else "float")):
                raise ValueError("Invalid LLM model sampling declaration")
            compiled[key] = _bounds(rules[key], param, context_size, key=key)
        for model in [entry["model"], *entry.get("aliases", [])]:
            identity = provider, model.casefold()
            if identity in registered:
                raise ValueError("Duplicate LLM model sampling declaration")
            registered[identity] = compiled
    return registered, fallback


@lru_cache(maxsize=1)
def profiles():
    return load_profiles(model_root())


def sampling_profile(config):
    registered, fallback = profiles()
    rules = registered.get((config.provider, config.model.casefold()))
    if rules is None:
        rules = fallback(config.provider)
    if config.provider == "deepseek" and config.enable_thinking is True:
        allowed = fallback("deepseek-thinking")
        rules = {key: value for key,value in rules.items() if key in allowed}
    return rules


def filter_sampling(config, sampling, adapter_keys):
    rules = sampling_profile(config)
    result = {}
    for key in adapter_keys:
        if key not in rules or (value := (sampling or {}).get(key)) is None:
            continue
        lo, hi, excluded = rules[key]
        if (type(value) in (int,float) and lo <= value <= hi
                and (key != "max_tokens" or type(value) is int) and value not in excluded):
            result[key] = value
    return result


def required_max_tokens(config, *, default):
    """A mandatory provider wire field, not a new optional model setting."""
    lo, hi, excluded = sampling_profile(config)["max_tokens"]
    value = int(min(hi, max(lo, default)))
    if value in excluded:
        raise ValueError("No valid required output token default")
    return value
