"""Select the native API audio stage for a staged Cascade deployment."""

from dataclasses import dataclass
from functools import lru_cache
import math
import os
from pathlib import Path

import regex
import yaml

from .asr_model_profiles import model_root

STAGE_ID = 5
LOCAL_AUDIO_STAGE_ID = 4
REQUEST_KEY = "omniduplex_api_tts_json"
SOCKET_PATH = "/run/omniduplex-api/tts/stage.sock"
MAX_TEXT = 65536
RATE = 24000


@lru_cache(maxsize=1)
def provider_catalog():
    return load_provider_catalog(model_root())


def load_provider_catalog(root):
    """Merge trusted per-model declarations with the existing adapter defaults."""
    catalog = yaml.safe_load(Path(__file__).with_name("tts_providers.yaml").read_text(encoding="utf-8"))
    for path in sorted(root.glob("*/tts/*.yaml")):
        spec = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(spec, dict) or not isinstance(spec.get("adapter"), str):
            raise ValueError("Missing TTS adapter")
        from .qianwen_api import validate_platforms
        validate_platforms(spec.get("platforms"))
        adapter = spec["adapter"]
        model = spec.get("model")
        entry = catalog.get(adapter)
        if (not entry or entry.get("preset_id") != path.parent.parent.name
                or model != path.stem or spec.get("model_type") != "tts"
                or model in entry["models"] or adapter != "qwen_audio"
                or "platform" in spec
                or spec.get("voice_sync") is not False or spec.get("system_catalog") is not True
                or spec.get("voice_sources") != ["system", "manual"] or spec.get("voice_source") != "system"):
            raise ValueError("Invalid TTS model declaration")
        for field in ("streaming_input", "streaming_output", "input_mode", "transport",
                      "session_reuse", "preconnect_mode"):
            if spec.get(field) != entry[field] or type(spec[field]) is not type(entry[field]):
                raise ValueError("Unsupported TTS protocol capability")
        names = spec.get("voice_names")
        if (not isinstance(names, dict) or spec.get("default_voice") not in names
                or not all(isinstance(k, str) and k and isinstance(v, str) and v for k, v in names.items())):
            raise ValueError("Invalid TTS voice declaration")
        spec["voices"] = list(names)
        rules = spec.get("parameters")
        if (not isinstance(rules, dict) or set(rules) != {"language", "instructions"}
                or not all(isinstance(rule, dict) and rule.get("label") and "default" in rule
                           for rule in rules.values())):
            raise ValueError("Invalid TTS rules")
        language, prompt = rules["language"], rules["instructions"]
        options = language.get("options")
        if (language.get("type") != "enum"
                or language.get("field") != "language_hints" or language["default"] is not None
                or not isinstance(options, list) or not options
                or not all(type(code) is str and code for code in options) or len(set(options)) != len(options)
                or prompt.get("type") != "string" or prompt.get("field") != "instruction" or prompt["default"] != ""
                or prompt.get("max_length") != 100 or prompt.get("han_weight") != 2):
            raise ValueError("Invalid Qianwen TTS parameter declaration")
        entry["models"][model] = spec
    return catalog


def preset_adapters(preset, *, catalog=None):
    catalog = provider_catalog() if catalog is None else catalog
    return tuple(name for name,entry in catalog.items() if entry.get("preset_id") == preset)


def tts_presets():
    return tuple(dict.fromkeys(entry["preset_id"] for entry in provider_catalog().values()
                               if entry.get("preset_id")))


def catalog_model(preset, model, *, catalog=None):
    catalog = provider_catalog() if catalog is None else catalog
    adapters = preset_adapters(preset, catalog=catalog)
    matches = [(adapter, catalog[adapter]["models"][model]) for adapter in adapters
               if model in catalog[adapter].get("models", {})]
    if len(matches) > 1:
        raise ValueError("Ambiguous TTS model declaration")
    if matches:
        adapter, profile = matches[0]
        return adapter, profile
    generic = [adapter for adapter in adapters if catalog[adapter].get("allow_unlisted_model")]
    if len(generic) > 1:
        raise ValueError("Ambiguous TTS fallback adapter")
    return (generic[0], {}) if generic else None


def listed_tts_model(preset, model):
    spec = provider_catalog()
    choice = catalog_model(preset, model, catalog=spec)
    if choice is None:
        return False
    adapter, profile = choice
    if model not in spec[adapter].get("models", {}):
        return spec[adapter].get("list_unlisted_model", True)
    return profile.get("console_enabled", True)



def preset_tts_models(preset):
    spec = provider_catalog()
    return {model:profile for adapter in preset_adapters(preset, catalog=spec)
            for model, profile in spec[adapter].get("models", {}).items()
            if listed_tts_model(preset, model)}


def voice_catalog_capabilities(preset, model):
    choice = catalog_model(preset, model)
    profile = choice[1] if choice else {}
    sync = profile.get("voice_sync", False)
    return {"voice_sync": sync,
            "voice_sources": profile.get("voice_sources", ["preset", "custom"]),
            "voice_catalog_credentials": profile.get("voice_catalog_credentials"),
            "system_catalog": profile.get("system_catalog", False),
            "sync_voice_kind": profile.get("sync_voice_kind"),
            "voice_catalog_adapter": profile.get("voice_catalog_adapter")}


def voice_profile(provider, model, *, catalog=None):
    if catalog is None:
        catalog = provider_catalog()
    return catalog.get(provider, {}).get("models", {}).get(model, {})


def parameter_rules(provider, model, voice=None, *, catalog=None):
    if catalog is None:
        catalog = provider_catalog()
    profile = voice_profile(provider, model, catalog=catalog)
    rules = {**catalog.get(provider, {}).get("parameters", {}), **profile.get("parameters", {})}
    explicitly_unsupported = profile.get("unsupported_parameters", ())
    return {key: rule for key, rule in rules.items()
            if key not in explicitly_unsupported and ("voices" not in rule or voice in rule["voices"])}


def local_tts_supports_instructions(model):
    """Use the exact loaded Native model's published parameter declaration."""
    return "instructions" in parameter_rules("native_qwen3_tts", model)


def resolve_parameters(provider, model, voice, overrides, *, catalog=None):
    rules = parameter_rules(provider, model, voice, catalog=catalog)
    if not isinstance(overrides, dict):
        raise ValueError("TTS parameters must be an object")
    values = {key: rule["default"] for key, rule in rules.items()}
    for key, value in overrides.items():
        rule = rules.get(key)
        if rule is None:
            raise ValueError("Unsupported TTS parameter: " + key)
        kind = rule["type"]
        if kind == "enum":
            valid = any(type(value) is type(option) and value == option for option in rule["options"])
        elif kind == "string":
            valid = isinstance(value, str) and len(value) <= rule["max_length"]
            if valid and "han_weight" in rule:
                extra = len(regex.findall(r"\p{Script=Han}", value)) * (rule["han_weight"] - 1)
                valid = len(value) + extra <= rule["max_length"]
        elif kind == "boolean":
            valid = type(value) is bool
        else:
            valid = (type(value) in ((int,) if kind == "integer" else (int, float))
                     and rule["min"] <= value <= rule["max"] and math.isfinite(value)
                     and (not rule.get("exclusive_min") or value > rule["min"]))
        if not valid:
            raise ValueError("Invalid TTS parameter: " + key)
        values[key] = value
    if values.get("dialect") and values.get("language") not in (None, "zh-cn"):
        raise ValueError("TTS dialect requires a compatible language")
    return values


@dataclass(frozen=True)
class SpeechUpdate:
    request_id: str
    text: str
    final: bool = False
    parameters: dict | None = None
    route: dict | None = None


def enabled(stage_id=STAGE_ID):
    return stage_id == STAGE_ID and os.environ.get("OMNIDUPLEX_INTERNAL_TTS_STAGE") == "1"


def final_stage(runtime_config, stage_count):
    if not enabled(stage_count - 1):
        return stage_count - 1
    from omniduplex_native.api_tts_routes import TTS_INFO

    return STAGE_ID if TTS_INFO in runtime_config else LOCAL_AUDIO_STAGE_ID


def next_stage(stage_id, request):
    if enabled() and stage_id == 2 and request.session_owned and request.final_stage_id == STAGE_ID:
        return STAGE_ID
    return None  # Let the upstream resolver follow the pipeline topology.


def configure(config, argv):
    os.environ.pop("OMNIDUPLEX_INTERNAL_TTS_STAGE", None)
    setting = os.environ.get("OMNI_TTS_API_ENABLED", "0")
    if setting == "0":
        return False
    if (setting != "1" or config.get("pipeline") != "omniduplex_cascade_judged"
            or "--stage-id" not in argv):
        raise ValueError("API TTS requires the distributed Cascade deployment")
    stage_id = argv[argv.index("--stage-id") + 1]
    if stage_id not in ({"0", "1", "2", "3", "4"} if "--headless" in argv else {"none"}):
        raise ValueError("API TTS Stage runs in the Head alongside the native Cascade stages")

    # Reuse the cached ASR model metadata to satisfy native StageConfig and
    # EngineCoreRequest validation. The API replica loads no model weights.
    stages = config["stages"]
    source = next(stage for stage in stages if stage["stage_id"] == 0)
    stages.append({"stage_id": STAGE_ID, "model": source["model"], "async_chunk": False,
                   "trust_remote_code": True, "devices": "0", "max_num_seqs": 1,
                   "max_model_len": 4096, "max_num_batched_tokens": 1024,
                   "default_sampling_params": {"temperature": 0.0, "max_tokens": 1}})
    os.environ["OMNIDUPLEX_INTERNAL_TTS_STAGE"] = "1"
    return True
