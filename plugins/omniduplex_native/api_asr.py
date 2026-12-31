"""Official committed-turn ASR adapters, independent from LLM and GPU runtimes.

https://docs.siliconflow.cn/docs/api/audio-transcriptions-post
https://docs.vllm.ai/en/stable/serving/online_serving/speech_to_text/
https://inference.readthedocs.io/en/stable/models/model_abilities/audio.html
"""
from array import array
import asyncio
import base64
from dataclasses import dataclass, field
import io
import ipaddress
import json
import math
import sys
from urllib.parse import urlsplit
import wave

import httpx

from omniduplex_native.provider_observation import attach_error_detail, read_http_error_detail

MAX_SECONDS = 30
RATE = 16000
MAX_PCM = MAX_SECONDS * RATE * 4
MAX_AUDIO_B64 = 4 * ((MAX_PCM + 2) // 3)
MAX_TEXT_BYTES = 16384
MAX_RESPONSE = 65536
TIMEOUT = 15
SILICONFLOW_ROOTS = {"https://api.siliconflow.cn/v1", "https://api.siliconflow.com/v1"}
from omniduplex_native.asr_model_profiles import admitted_model, streaming_model, supported_provider


class ApiASRError(RuntimeError):
    """Only bounded, constant errors cross the worker boundary."""


class ApiASRTimeout(ApiASRError):
    """Bounded upstream deadline or HTTP timeout."""
    outcome = "timeout"


class ApiASRRateLimited(ApiASRError):
    """Explicit upstream HTTP 429; no automatic retry."""
    outcome = "rate_limited"


class ApiASRNetworkError(ApiASRError):
    outcome = "network_error"


class ApiASRProtocolError(ApiASRError):
    outcome = "protocol_error"


@dataclass(frozen=True)
class ASRConfig:
    provider: str
    base_url: str = field(repr=False)
    model: str
    api_key: str = field(default="", repr=False)
    parameters: dict = field(default_factory=dict, repr=False)

    def __post_init__(self):
        if (not supported_provider(self.provider) or not isinstance(self.base_url, str)
                or not 1 <= len(self.base_url) <= 1024 or not isinstance(self.model, str)
                or not 1 <= len(self.model) <= 120 or not isinstance(self.api_key, str)
                or len(self.api_key) > 8192 or any(not 32 <= ord(c) <= 126 for c in self.api_key)):
            raise ValueError("Invalid ASR configuration")
        root = self.base_url.rstrip("/")
        u = urlsplit(root)
        if (u.scheme not in ("http", "https") or not u.hostname or u.username is not None
                or u.query or u.fragment or u.port == 0 or "\\" in root
                or any(ord(c) < 33 or ord(c) == 127 for c in root)):
            raise ValueError("Invalid ASR configuration")
        host = u.hostname.rstrip(".").lower()
        if host in {"metadata", "metadata.google.internal", "instance-data"} or host.endswith(".localhost"):
            raise ValueError("Invalid ASR configuration")
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            ip = None
        if ip is not None and (ip.is_link_local or ip.is_multicast or ip.is_unspecified or ip.is_reserved):
            raise ValueError("Invalid ASR configuration")
        if self.provider == "siliconflow" and (root not in SILICONFLOW_ROOTS or not self.api_key.strip()):
            raise ValueError("Invalid cloud ASR configuration")
        if not admitted_model(self.provider, self.model):
            raise ValueError("Unsupported ASR model")
        if streaming_model(self.model, self.provider):
            from .api_asr_protocol import adapter
            protocol = adapter(self.model)
            if (not protocol.valid_root(root, self.model) or not self.api_key.strip()
                    or self.api_key.lstrip().startswith("{")):
                raise ValueError("Invalid streaming ASR configuration")
            protocol.validate_parameters(self.parameters, self.model)
        elif self.parameters:
            raise ValueError("Unsupported batch ASR parameters")
        object.__setattr__(self, "parameters", dict(self.parameters))
        object.__setattr__(self, "base_url", root)

    @property
    def endpoint(self):
        return self.base_url + "/audio/transcriptions"


def pcm_to_wav(audio):
    """Exactly one committed, normalized 16 kHz mono float32 audio turn."""
    try:
        if not isinstance(audio, str) or not audio or len(audio) > MAX_AUDIO_B64:
            raise ValueError
        raw = base64.b64decode(audio, validate=True)
        if not raw or len(raw) > MAX_PCM or len(raw) % 4:
            raise ValueError
        samples = array("f")
        samples.frombytes(raw)
        if samples.itemsize != 4:
            raise ValueError
        if sys.byteorder != "little":
            samples.byteswap()
        if not all(math.isfinite(v) for v in samples):
            raise ValueError
        pcm = array("h", (round(max(-1.0, min(1.0, v)) * 32767) for v in samples))
        if pcm.itemsize != 2:
            raise ValueError
        if sys.byteorder != "little":
            pcm.byteswap()
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(RATE)
            wav.writeframes(pcm.tobytes())
        return buffer.getvalue()
    except (ValueError, TypeError, OverflowError):
        raise ApiASRError("Invalid or oversized ASR audio") from None


def transcript(value):
    if not isinstance(value, str) or len(value.encode("utf-8")) > MAX_TEXT_BYTES:
        raise ValueError("Invalid ASR transcript")
    return value.strip()


async def transcribe(config, wav, *, transport=None):
    """One bounded multipart POST, no retries, redirect or environment proxy."""
    if streaming_model(config.model):
        raise ApiASRError("Streaming ASR cannot use batch")
    headers = {"Accept": "application/json"}
    if config.api_key:
        headers["Authorization"] = "Bearer " + config.api_key
    try:
        async with asyncio.timeout(TIMEOUT):
            async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport, trust_env=False,
                                         follow_redirects=False) as client:
                async with client.stream("POST", config.endpoint, headers=headers,
                        data={"model": config.model}, files={"file": ("turn.wav", wav, "audio/wav")}) as response:
                    if response.status_code != 200:
                        failure = (ApiASRRateLimited("ASR provider HTTP 429") if response.status_code == 429
                                   else ApiASRError("ASR provider request failed"))
                        failure.http_status = response.status_code
                        detail, _ = await read_http_error_detail(response)
                        raise attach_error_detail(failure, detail)
                    raw = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        if len(raw) + len(chunk) > MAX_RESPONSE:
                            raise ValueError
                        raw.extend(chunk)
        result = json.loads(raw)
        return transcript(result["text"])
    except (TimeoutError, httpx.TimeoutException):
        raise ApiASRTimeout("ASR provider timeout") from None
    except (httpx.NetworkError, httpx.ProxyError):
        raise ApiASRNetworkError("ASR provider network failure") from None
    except (httpx.ProtocolError, httpx.DecodingError, ValueError, TypeError, KeyError, RecursionError, UnicodeError):
        raise ApiASRProtocolError("ASR provider unavailable or invalid response") from None
    except httpx.HTTPError:
        raise ApiASRError("ASR provider unavailable or invalid response") from None
