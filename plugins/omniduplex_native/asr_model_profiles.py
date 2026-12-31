"""Trusted ASR model declarations shared by Console and Native.

Only packaged YAML is read. Its adapter ID selects a compiled implementation
from an explicit registry; no path, import, URL or adapter is client supplied.
The current private route format contains an immutable exact model ID, so
streaming declarations reserve that ID globally and reject cross-provider reuse.
"""
from functools import lru_cache
from pathlib import Path
import math
import yaml

# Implementations, not customer-editable provider settings.
STREAM_ADAPTERS = {"volcengine_realtime": "volcengine", "qianwen_streaming": "qwen"}
HTTP_PROVIDERS = frozenset({"siliconflow", "vllm", "xinference"})


def model_root():
    here = Path(__file__).resolve()
    for path in (here.with_name("model_declarations"),
                 here.parents[2] / "console/backend/app/providers",
                 Path("/srv/console/app/providers")):
        if (path / "models.yaml").is_file():
            return path
    raise RuntimeError("Packaged model declarations unavailable")


def load_stream_models(root):
    result = {}
    for path in sorted(root.glob("*/*.yaml")):
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        if raw.get("model_type") != "speech2text":
            continue
        props = raw.get("model_properties", {})
        if props.get("asr_mode") != "streaming":
            if props.get("adapter") is not None or "ready_only_preconnect" in props:
                raise ValueError("ASR streaming adapter requires streaming mode")
            continue
        adapter = props.get("adapter")
        preset = path.parent.name
        model = raw["model"]
        if (STREAM_ADAPTERS.get(adapter) != preset or not isinstance(model,str)
                or not model or any(existing.casefold() == model.casefold() for existing in result) or raw.get("aliases")):
            raise ValueError("Invalid or ambiguous streaming ASR declaration")
        rules = {}
        for rule in raw["parameter_rules"]:
            name = rule["name"]
            if (name in rules or rule.get("scope") != "upstream"
                    or rule.get("required", False) or rule.get("type") not in {"boolean", "string", "int"}):
                raise ValueError("Invalid streaming ASR parameter declaration")
            if rule["type"] == "int" and (
                    adapter != "qianwen_streaming" or rule.get("options") is not None
                    or any(type(rule.get(k)) is not int for k in ("min", "default", "max", "step"))
                    or not rule["min"] <= rule["default"] <= rule["max"] or rule["step"] != 1):
                raise ValueError("Invalid streaming ASR integer bounds")
            if rule["type"] == "boolean" and type(rule.get("default")) is not bool:
                raise ValueError("Invalid streaming ASR boolean default")
            rules[name] = rule
        if adapter == "qianwen_streaming":
            from .qianwen_api import validate_platforms
            validate_platforms(raw.get("platforms"))
            expected = {"keep_dialect": "boolean", "max_sentence_silence": "int",
                        "disfluency_removal_enabled": "boolean"}
            if ({key: rule["type"] for key, rule in rules.items()} != expected
                    or rules["max_sentence_silence"]["min"] < 200
                    or rules["max_sentence_silence"]["max"] > 6000):
                raise ValueError("Invalid Qianwen ASR protocol parameters")
        elif "platforms" in raw:
            raise ValueError("Unexpected ASR platforms")
        preconnect = props.get("ready_only_preconnect", False)
        if type(preconnect) is not bool:
            raise ValueError("Invalid streaming ASR preconnect declaration")
        result[model] = {"preset":preset, "adapter":adapter, "rules":rules, "ready_only_preconnect":preconnect,
                         "platforms":tuple(raw.get("platforms", ()))}
    return result


@lru_cache(maxsize=1)
def stream_models():
    return load_stream_models(model_root())


def streaming_model(model_id, preset=None):
    entry = stream_models().get(model_id) if isinstance(model_id,str) else None
    return bool(entry and (preset is None or entry["preset"] == preset))


def ready_only_preconnect(model_id, preset=None):
    entry = stream_models().get(model_id) if isinstance(model_id,str) else None
    return bool(entry and entry["ready_only_preconnect"] and (preset is None or entry["preset"] == preset))


def reserved_streaming_id(model_id):
    # Case variants are not valid wire identities, but must not accidentally
    # become batch routes through another provider or legacy configuration.
    return isinstance(model_id,str) and any(
        model_id.casefold() == name.casefold() for name in stream_models()
    )


def streaming_adapter(model_id):
    return stream_models().get(model_id, {}).get("adapter")


def streaming_platforms(model_id):
    return stream_models().get(model_id, {}).get("platforms", ())


def asr_presets():
    result = {}
    for model, entry in stream_models().items():
        result.setdefault(entry["preset"], []).append(model)
    return result


def supported_provider(preset):
    return preset in HTTP_PROVIDERS or preset in STREAM_ADAPTERS.values()


def admitted_model(preset, model_id):
    # Reserved streaming identities may never be admitted as batch models,
    # even on a different provider endpoint.
    if reserved_streaming_id(model_id):
        return preset is not None and streaming_model(model_id, preset)
    return preset in HTTP_PROVIDERS


def validated_parameters(model_id, values):
    entry = stream_models().get(model_id)
    if entry is None or not isinstance(values, dict):
        raise ValueError("Invalid streaming ASR parameters")
    rules = entry["rules"]
    if set(values) - rules.keys():
        raise ValueError("Invalid streaming ASR parameters")
    result = {key: rule["default"] for key,rule in rules.items()
              if rule.get("default") is not None}
    for key,value in values.items():
        rule = rules[key]
        if (rule["type"] == "boolean" and type(value) is not bool
                or rule["type"] == "int" and (type(value) is not int or not rule["min"] <= value <= rule["max"])
                or rule["type"] == "string" and (type(value) is not str or value not in rule["options"])):
            raise ValueError("Invalid streaming ASR parameter")
        result[key] = value
    return result


@lru_cache(maxsize=1)
def local_asr_profile():
    raw = yaml.safe_load((model_root() / "models.yaml").read_text(encoding="utf-8"))
    profile = raw["profiles"]["local_asr"]
    models = profile["models"]
    rules = {rule["name"]:rule for rule in profile["asr_parameters"]}
    if not isinstance(models,list) or not models or not all(isinstance(m,str) and m for m in models):
        raise ValueError("Invalid local ASR models")
    return tuple(models), rules


def local_asr_supported(model):
    return model in local_asr_profile()[0]


def local_asr_values(values):
    rules = local_asr_profile()[1]
    if not isinstance(values,dict):
        raise ValueError("Invalid local ASR parameters")
    for key,value in values.items():
        rule = rules.get(key)
        if (rule is None or type(value) not in (int,float)
                or not math.isfinite(value) or (rule["type"] == "int" and type(value) is not int)
                or not rule["min"] <= value <= rule["max"]):
            raise ValueError("Invalid local ASR parameters")
    return dict(values)
