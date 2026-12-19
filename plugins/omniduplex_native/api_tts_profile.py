"""Select the native API audio stage for a staged Cascade deployment."""

from dataclasses import dataclass
from functools import lru_cache
import math
import os
from pathlib import Path

import yaml

STAGE_ID = 3
REQUEST_KEY = "omniduplex_api_tts_json"
SOCKET_PATH = "/run/omniduplex-api/tts/stage.sock"
MAX_TEXT = 65536
RATE = 24000


@lru_cache(maxsize=1)
def provider_catalog():
    return yaml.safe_load(Path(__file__).with_name("tts_providers.yaml").read_text(encoding="utf-8"))


def voice_profile(provider, model, *, catalog=None):
    if catalog is None:
        catalog = provider_catalog()
    return catalog.get(provider, {}).get("models", {}).get(model, {})


def parameter_rules(provider, model, voice=None, *, catalog=None):
    if catalog is None:
        catalog = provider_catalog()
    rules = {**catalog.get(provider, {}).get("parameters", {}),
             **voice_profile(provider, model, catalog=catalog).get("parameters", {})}
    return {key: rule for key, rule in rules.items()
            if "voices" not in rule or voice in rule["voices"]}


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


def configure(config, argv):
    os.environ.pop("OMNIDUPLEX_INTERNAL_TTS_STAGE", None)
    setting = os.environ.get("OMNI_TTS_API_ENABLED", "0")
    if setting == "0":
        return False
    if (setting != "1" or config.get("pipeline") != "omniduplex_cascade_judged"
            or "--stage-id" not in argv):
        raise ValueError("API TTS requires the distributed Cascade deployment")
    stage_id = argv[argv.index("--stage-id") + 1]
    if stage_id not in ({"0", "1", "2"} if "--headless" in argv else {"none"}):
        raise ValueError("API TTS replaces the native Talker and Code2Wav stages")

    # Reuse the cached ASR model metadata to satisfy native StageConfig and
    # EngineCoreRequest validation. The API replica loads no model weights.
    stages = config["stages"]
    source = next(stage for stage in stages if stage["stage_id"] == 0)
    stages[:] = [stage for stage in stages if stage["stage_id"] < STAGE_ID]
    stages.append({"stage_id": STAGE_ID, "model": source["model"], "async_chunk": False,
                   "trust_remote_code": True, "devices": "0", "max_num_seqs": 1,
                   "max_model_len": 4096, "max_num_batched_tokens": 1024,
                   "default_sampling_params": {"temperature": 0.0, "max_tokens": 1}})
    config.pop("connectors", None)
    config.pop("platforms", None)
    config["async_chunk"] = False
    os.environ["OMNIDUPLEX_INTERNAL_TTS_STAGE"] = "1"
    return True
