"""Read supported vendor voice catalogs using the configured regional origin."""
from urllib.parse import urlsplit

import httpx

from .tts_catalog import VoiceView

MINIMAX_PAGE_SIZE = 100
QWEN_PAGE_SIZE = 10
MAX_PAGES = 100


def voice_entry(voice_id, name, source):
    if (not isinstance(voice_id, str) or not voice_id.strip() or len(voice_id.strip()) > 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in voice_id)):
        raise ValueError("Invalid voice ID")
    voice_id = voice_id.strip()
    label = name.strip() if isinstance(name, str) else ""
    return VoiceView(id=voice_id, name=(label or voice_id)[:100], preset=source == "system", source=source)


async def read_page(client, url, key, body):
    response = await client.post(url, headers={"Authorization": f"Bearer {key}"}, json=body)
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Invalid voice response")
    return payload


async def minimax_voices(client, origin, key):
    voices = {}
    for category, source in (("system", "system"), ("voice_cloning", "clone")):
        cursor = ""
        seen = set()
        for _ in range(MAX_PAGES):
            payload = await read_page(client, origin + "/v1/get_voice", key,
                                      {"voice_type": category, "page_size": MINIMAX_PAGE_SIZE, "cursor": cursor})
            has_more = payload.get("has_more", False)
            if payload["base_resp"]["status_code"] != 0 or not isinstance(has_more, bool):
                raise ValueError("MiniMax voice query failed")
            entries = payload.get(category)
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


async def fetch_voices(preset, base_url, key, model):
    origin = "https://" + urlsplit(base_url).netloc
    async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
        if preset == "minimax":
            return await minimax_voices(client, origin, key)
        return await qwen_voices(client, origin, key, model)
