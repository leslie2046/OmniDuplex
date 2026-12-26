"""Shared runtime-compatible application-owned ASR model parameters."""
import sys
from pathlib import Path

# Match the trusted plugin package used by Console and the native image.
plugins = Path(__file__).resolve().parents[3] / "plugins"
if plugins.is_dir():
    sys.path.append(str(plugins))

from omniduplex_native.asr_model_profiles import (
    admitted_model, asr_presets, local_asr_profile, local_asr_values,
    streaming_model as is_stream_model, supported_provider, validated_parameters,
)

def streaming_model(preset, model):
    return preset is not None and is_stream_model(model, preset)

def local_asr_model():
    # Existing wire contract has one immutable local ASR model identity. Do
    # not guess which model is loaded if a future declaration lists several.
    models = local_asr_profile()[0]
    if len(models) != 1:
        raise ValueError("ambiguous local ASR model")
    return models[0]

def validated_local_asr(values):
    return local_asr_values(values)

def validated_asr(preset, model, values):
    if not isinstance(values, dict):
        raise ValueError("invalid ASR parameters")
    if not streaming_model(preset, model):
        if values:
            raise ValueError("unsupported ASR parameters")
        return {}
    return validated_parameters(model, values)
