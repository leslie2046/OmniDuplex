"""Application-owned ASR options from trusted model YAML."""
from .model_schema import catalog, model_profile
import math

STREAM_MODEL = "seed-asr-realtime-2.0"
LOCAL_ASR_MODEL = "Qwen/Qwen3-ASR-1.7B"

def streaming_model(preset, model):
    return preset == "volcengine" and model == STREAM_MODEL

def validated_local_asr(values):
    rules = {p.name:p for p in catalog().profiles["local_asr"].asr_parameters}
    if not isinstance(values, dict):
        raise ValueError("invalid local ASR parameters")
    for key,value in values.items():
        rule=rules.get(key)
        if (rule is None or type(value) not in (int,float) or not math.isfinite(value)
                or rule.type == "int" and type(value) is not int or not rule.min <= value <= rule.max):
            raise ValueError("invalid local ASR parameters")
    return dict(values)


def validated_asr(preset, model, values):
    if not isinstance(values, dict):
        raise ValueError("invalid ASR parameters")
    if not streaming_model(preset, model):
        if values:
            raise ValueError("unsupported ASR parameters")
        return {}
    profile = model_profile(preset, model, "asr")
    rules = {p.name: p for p in profile.asr_parameters}
    for key, value in values.items():
        rule = rules.get(key)
        if rule is None or rule.type == "boolean" and type(value) is not bool or rule.type == "string" and (type(value) is not str or value not in rule.options):
            raise ValueError("unsupported ASR parameters")
    return {**{p.name:p.default for p in rules.values() if p.default is not None}, **values}
