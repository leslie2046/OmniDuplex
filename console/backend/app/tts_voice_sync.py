"""Read supported vendor voice catalogs using the configured regional origin."""
from dataclasses import dataclass
import logging
import socket
import ssl
from time import monotonic
from urllib.parse import urlsplit

import httpx
from httpx import HTTPStatusError, RequestError, TimeoutException

from .tts_catalog import VoiceView

MINIMAX_PAGE_SIZE = 100
QWEN_PAGE_SIZE = 10
MAX_PAGES = 100
log = logging.getLogger(__name__)


@dataclass
class MiniMaxSyncDiagnostic:
    # Mutable, per refresh; retains the actual voice_type even if its await is cancelled by the deadline.
    phase: str = "queue"
    reason: str = "request_setup"
    http_status: int | None = None
    provider_code: int | None = None

    def report(self, started, error=None):
        reason = self.reason
        if isinstance(error, TimeoutException):
            reason = "request_timeout"
        elif isinstance(error, TimeoutError):
            reason = "deadline_exceeded"
        elif isinstance(error, HTTPStatusError):
            reason = "http_status"
        elif isinstance(error, RequestError):
            reason = "network"
            cause = error
            for _ in range(8):
                if isinstance(cause, ssl.SSLError):
                    reason = "tls"
                    break
                if isinstance(cause, socket.gaierror):
                    reason = "dns"
                    break
                if cause is None:
                    break
                cause = cause.__cause__ or cause.__context__
        # No exception messages, traces, credentials, URLs, or vendor-controlled strings.
        log.warning("minimax_voice_sync_failed phase=%s reason=%s upstream_http_status=%s provider_status_code=%s elapsed_ms=%d",
                    self.phase, reason, self.http_status if self.http_status is not None else "-",
                    self.provider_code if self.provider_code is not None else "-", (monotonic() - started) * 1000)


def voice_entry(voice_id, name, source):
    if (not isinstance(voice_id, str) or not voice_id.strip() or len(voice_id.strip()) > 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in voice_id)):
        raise ValueError("Invalid voice ID")
    voice_id = voice_id.strip()
    label = name.strip() if isinstance(name, str) else ""
    return VoiceView(id=voice_id, name=(label or voice_id)[:100], preset=source == "system", source=source)


async def read_page(client, url, key, body, diagnostic=None):
    if diagnostic:
        diagnostic.reason = "request_setup"
        diagnostic.http_status = diagnostic.provider_code = None
    response = await client.post(url, headers={"Authorization": f"Bearer {key}"}, json=body)
    if diagnostic:
        diagnostic.http_status = response.status_code if type(response.status_code) is int and 100 <= response.status_code <= 599 else None
    response.raise_for_status()
    if diagnostic:
        diagnostic.reason = "invalid_json"
    payload = response.json()
    if diagnostic:
        diagnostic.reason = "invalid_schema"
    if not isinstance(payload, dict):
        raise ValueError("Invalid voice response")
    return payload


async def minimax_voices(client, origin, key, diagnostic=None):
    voices = {}
    for category, source in (("system", "system"), ("voice_cloning", "clone")):
        if diagnostic:
            diagnostic.phase = category
        cursor = ""
        seen = set()
        for _ in range(MAX_PAGES):
            payload = await read_page(client, origin + "/v1/get_voice", key,
                                      {"voice_type": category, "page_size": MINIMAX_PAGE_SIZE, "cursor": cursor}, diagnostic)
            has_more = payload.get("has_more", False)
            code = payload["base_resp"]["status_code"]
            if diagnostic and type(code) is int and 0 <= code <= 99999:
                diagnostic.provider_code = code
                if code:
                    diagnostic.reason = "provider_status"
            if code != 0 or not isinstance(has_more, bool):
                raise ValueError("MiniMax voice query failed")
            # Request category "system" is returned as "system_voice" by MiniMax.
            # Only fall back when the canonical key is absent, never if its value is malformed.
            entries = payload.get("system_voice", payload.get("system")) if category == "system" else payload.get(category)
            if entries is None and category == "voice_cloning" and not has_more:
                entries = []
            if not isinstance(entries, list) or (category == "system" and not entries and not seen):
                raise ValueError("Invalid MiniMax voice list")
            for entry in entries:
                voice = voice_entry(entry["voice_id"], entry.get("voice_name"), source)
                voices.setdefault(voice.id, voice)
            if not has_more:
                break
            cursor = payload["next_cursor"]
            if not isinstance(cursor, str) or not cursor or cursor in seen:
                raise ValueError("Invalid MiniMax voice cursor")
            seen.add(cursor)
        else:
            if diagnostic:
                diagnostic.reason = "pagination_limit"
            raise ValueError("MiniMax voice catalog exceeds page limit")
    return list(voices.values())


async def qwen_voices(client, origin, key, model):
    voices = {}
    url = origin + "/api/v1/services/audio/tts/customization"
    for index in range(MAX_PAGES):
        payload = await read_page(client, url, key, {"model": "voice-enrollment", "input": {
            "action": "list_voice", "page_index": index, "page_size": QWEN_PAGE_SIZE,
        }})
        if payload.get("code"):
            raise ValueError("Qwen voice query failed")
        entries = payload["output"]["voice_list"]
        if not isinstance(entries, list):
            raise ValueError("Invalid Qwen voice list")
        for entry in entries:
            voice_id = entry["voice_id"]
            # Legacy clone and design responses can omit target_model. Both documented IDs start with it.
            target = entry.get("target_model")
            model_prefix = isinstance(voice_id, str) and voice_id.startswith(model + "-")
            if entry.get("status") == "OK" and (target == model or (target is None and model_prefix)):
                voice = voice_entry(voice_id, entry.get("voice_name"), "account")
                voices[voice.id] = voice
        if len(entries) < QWEN_PAGE_SIZE:
            return list(voices.values())
    raise ValueError("Qwen voice catalog exceeds page limit")


async def fetch_voices(preset, base_url, key, model, diagnostic=None):
    if diagnostic:
        diagnostic.phase = "setup"
        diagnostic.reason = "endpoint"
    origin = "https://" + urlsplit(base_url).netloc
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        if preset == "minimax":
            return await minimax_voices(client, origin, key, diagnostic)
        return await qwen_voices(client, origin, key, model)
