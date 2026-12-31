"""Shared runtime-compatible application-owned ASR model parameters."""
import sys
from pathlib import Path

# Match the trusted plugin package used by Console and the native image.
plugins = Path(__file__).resolve().parents[3] / "plugins"
if plugins.is_dir():
    sys.path.append(str(plugins))

from omniduplex_native.asr_model_profiles import (
    admitted_model, asr_presets, local_asr_profile, local_asr_values,
    streaming_adapter, streaming_model as is_stream_model, supported_provider, validated_parameters,
)

from omniduplex_native.qianwen_api import BEIJING_ENDPOINTS


def streaming_model(preset, model):
    return preset is not None and is_stream_model(model, preset)

def local_asr_model():
    # The Gateway's internal Cascade model identity is fixed by the deployed
    # protocol, not inferred from order in the catalog or client fields.
    # Keep older known model declarations for strict recognition by Native.
    from .protocol import NATIVE_MODEL
    if NATIVE_MODEL not in local_asr_profile()[0]:
        raise ValueError("undeclared local ASR model")
    return NATIVE_MODEL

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
