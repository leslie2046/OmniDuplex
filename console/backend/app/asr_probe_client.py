"""Admin diagnostic client: a fixed deployment Head, signed body, no provider IO."""
import asyncio
import base64
import hashlib
import hmac
import json
import unicodedata
from urllib.parse import urlsplit, urlunsplit

import httpx

from .api_route_proof import proof
from .asr_parameters import is_stream_model, validated_parameters

PATH = "/internal/omniduplex/api-asr/probe"
DOMAIN = b"omniduplex-asr-probe-v1\0"
MAX_PCM = 320000
MAX_AUDIO = 4 * ((MAX_PCM + 2) // 3)
CODES = {"ok", "asr_empty", "asr_mismatch", "asr_failed", "timeout"}


def validate_input(audio, expected):
    if (not isinstance(audio, str) or len(audio) > MAX_AUDIO or not isinstance(expected, str)
            or not 1 <= len(expected) <= 256 or not any(
                unicodedata.category(ch)[0] in "LNM" for ch in unicodedata.normalize("NFKC", expected))):
        raise ValueError("invalid_asr_probe_input")
    try:
        pcm = base64.b64decode(audio, validate=True)
    except (ValueError, TypeError):
        raise ValueError("invalid_asr_probe_input") from None
    if not 8000 <= len(pcm) <= MAX_PCM or len(pcm) % 2 or not any(pcm):
        raise ValueError("invalid_asr_probe_input")


async def run_asr_probe(binding, key, audio, expected, *, transport=None):
    # Only the exact managed Head URL is derived from deployment settings.
    u = urlsplit(binding.upstream)
    if u.scheme not in ("ws", "wss") or not u.hostname or u.username or u.query or u.fragment:
        return "connection_failed", None
    endpoint = urlunsplit(("https" if u.scheme == "wss" else "http", u.netloc, PATH, "", ""))
    parameters = validated_parameters(binding.model_id, {}) if is_stream_model(binding.model_id) else None
    token = proof(binding, key, asr_parameters=parameters)
    raw = json.dumps({"audio_pcm16":audio,"expected_text":expected}, ensure_ascii=True,
                     separators=(",",":")).encode()
    mac = hmac.new(key.encode(), DOMAIN + token.encode("ascii") + b"\0" + raw, hashlib.sha256).hexdigest()
    headers = {"x-omniduplex-asr-proof":token, "x-omniduplex-asr-signature":mac,
               "Content-Type":"application/json", "Accept":"application/json", "Accept-Encoding":"identity"}
    try:
        async with asyncio.timeout(30):
            async with httpx.AsyncClient(timeout=httpx.Timeout(28, connect=4), trust_env=False,
                                         follow_redirects=False, transport=transport) as client:
                async with client.stream("POST", endpoint, content=raw, headers=headers) as response:
                    if response.status_code != 200:
                        return "asr_probe_unavailable", None
                    if response.headers.get("content-encoding", "identity").lower() != "identity":
                        raise ValueError
                    data = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=1024):
                        if len(data) + len(chunk) > 4096:
                            raise ValueError
                        data.extend(chunk)
        result = json.loads(data)
        if (not isinstance(result, dict) or set(result) != {"code","total_ms"}
                or not isinstance(result["code"], str) or result["code"] not in CODES
                or type(result["total_ms"]) is not int or not 0 <= result["total_ms"] <= 60000):
            raise ValueError
        return result["code"], result["total_ms"]
    except TimeoutError:
        return "timeout", None
    except (httpx.HTTPError, OSError):
        return "connection_failed", None
    except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
        return "invalid_asr_probe_result", None
