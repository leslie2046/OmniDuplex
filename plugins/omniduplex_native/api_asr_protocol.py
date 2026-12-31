"""Shared streaming ASR frame contract and trusted adapter dispatch."""
from array import array
import math
import sys

from .api_asr import ApiASRProtocolError
from .asr_model_profiles import streaming_adapter

FRAME_BYTES = 320 * 4  # 20 ms mono, float32 input
MAX_FRAME_BYTES = 1600 * 4  # 100 ms
MAX_EVENT_BYTES = 256 * 1024
MAX_ITEMS = 128
INIT_TIMEOUT = 5
FINAL_TIMEOUT = 10
MAX_STREAM_SECONDS = 120  # bounded local task, not a provider limit
SUBCOMMIT = object()


def pcm16(raw):
    if not raw or len(raw) % 4 or len(raw) > MAX_FRAME_BYTES:
        raise ApiASRProtocolError("Invalid streaming ASR audio frame")
    a = array("f")
    a.frombytes(raw)
    if sys.byteorder != "little":
        a.byteswap()
    if not all(math.isfinite(x) for x in a):
        raise ApiASRProtocolError("Invalid streaming ASR samples")
    out = array("h", (round(max(-1.0, min(1.0, x)) * 32767) for x in a))
    if sys.byteorder != "little":
        out.byteswap()
    return out.tobytes()


def adapter(model):
    implementation = streaming_adapter(model)
    if implementation == "volcengine_realtime":
        from . import volcengine_asr
        return volcengine_asr
    if implementation == "qianwen_streaming":
        from . import qianwen_asr
        return qianwen_asr
    raise ValueError("Unknown streaming ASR protocol")


def validate_parameters(parameters, model):
    return adapter(model).validate_parameters(parameters, model)


async def prepare_provider(config, **kwargs):
    return await adapter(config.model).prepare_provider(config, **kwargs)


async def stream(config, frames, on_partial, **kwargs):
    return await adapter(config.model).stream(config, frames, on_partial, **kwargs)
