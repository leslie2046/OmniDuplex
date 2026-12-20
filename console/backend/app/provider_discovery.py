"""Bounded, read-only model catalog adapters. Model IDs are never type hints."""
import asyncio
import json

import httpx
from fastapi import HTTPException

from .model_schema import catalog
from .provider_presets import TTS_ONLY_PRESETS, qwen_catalog_root


def supports_discovery(preset, base_url):
    # This adapter uses the OpenAI-compatible MiniMax catalog.
    return preset not in TTS_ONLY_PRESETS and (
        preset != "minimax" or not base_url.endswith("/anthropic"))


def tokens(value):
    values = value if isinstance(value, list) else [value]
    return {v.strip().lower().replace("_", "-") for v in values if isinstance(v, str)}


ASR = {"asr", "audio2text", "speech-to-text", "transcription", "transcribe",
       "automatic-speech-recognition", "audio-transcription"}
LLM = {"llm", "chat", "generate", "text-generation", "chat-completion", "chat-completions", "tg"}
OTHER = {"embedding", "embed", "rerank", "reranker", "score", "tts", "text-to-speech",
         "text2audio", "image", "video", "image-generation", "video-generation", "pooling"}


def classify(row, known_kind=None):
    types = set().union(*(tokens(row.get(k)) for k in ("kind", "model_type", "type", "sub_type", "task")))
    abilities = set().union(*(tokens(row.get(k)) for k in ("model_ability", "capabilities", "supported_tasks", "tasks")))
    if types & OTHER or abilities & OTHER:
        return None
    asr = bool((types | abilities) & ASR)
    llm = bool((types | abilities) & LLM)
    # A generic audio type alone cannot distinguish recognition from synthesis.
    if asr and not llm:
        return "asr"
    if llm and not asr and "audio" not in types:
        return "llm"
    # DeepSeek and other providers may expose explicit text output modalities.
    inputs = tokens(row.get("input_modalities"))
    outputs = tokens(row.get("output_modalities"))
    if not asr and not llm and outputs == {"text"}:
        if "audio" in inputs:
            return None  # audio input alone does not establish transcription
        if "text" in inputs:
            return "llm"
    if not (types - {"model"} or abilities or inputs or outputs):
        return known_kind
    return None


def compatible_preset_kinds(preset):
    if preset not in {"minimax", "qwen"}:
        return {}
    spec = catalog()
    llm = spec.providers.get(preset, {}).keys()
    asr = spec.asr_providers.get(preset, {}).keys()
    return {**dict.fromkeys(llm - asr, "llm"), **dict.fromkeys(asr - llm, "asr")}


def valid_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 120 and value == value.strip()
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


async def discover_models(preset, base_url, key):
    if not supports_discovery(preset, base_url):
        raise HTTPException(409, "provider_discovery_unsupported")
    headers = {"Authorization": "Bearer " + key} if key else {}
    total = 0

    async def get(client, path, params=None, optional=False, root=None):
        nonlocal total
        async with client.stream("GET", (root or base_url) + path, headers=headers, params=params) as response:
            if optional and response.status_code in (404, 405):
                return []
            if response.status_code != 200:
                raise HTTPException(502, "provider_discovery_failed")
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=8192):
                total += len(chunk)
                if total > 1048576:
                    raise HTTPException(502, "provider_discovery_failed")
                body.extend(chunk)
        return json.loads(body)

    def rows(payload):
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError()
        return [r for r in payload["data"] if isinstance(r, dict) and valid_id(r.get("id"))]

    found = {}
    def add(row, kind):
        mid = row["id"]
        if mid in found and found[mid] != kind:
            found[mid] = None  # conflicting upstream metadata is not actionable
        else:
            found[mid] = kind

    try:
        async with asyncio.timeout(5):
            async with httpx.AsyncClient(timeout=3, follow_redirects=False, trust_env=False) as client:
                if preset == "siliconflow":
                    # Official server-side subtype filters supply the classification
                    # even when returned rows contain only IDs.
                    for subtype, kind in (("chat", "llm"), ("speech-to-text", "asr")):
                        for row in rows(await get(client, "/models", {"sub_type": subtype})):
                            add(row, kind)
                elif preset == "qwen" and (root := qwen_catalog_root(base_url)):
                    # The official regional catalog is paginated and supplies
                    # semantic capabilities rather than guessing from names.
                    for page in range(1, 11):
                        payload = await get(client, "/api/v1/models", {
                            "page_no": page, "page_size": 50, "capabilities": ["TG", "ASR"],
                        }, root=root)
                        if payload.get("success") is not True:
                            raise ValueError()
                        output = payload["output"]
                        models = output["models"]
                        if not isinstance(models, list) or type(output["total"]) is not int:
                            raise ValueError()
                        for row in models:
                            if isinstance(row, dict) and valid_id(row.get("model")):
                                add({"id": row["model"]}, classify(row))
                        if not models or page * 50 >= output["total"]:
                            break
                else:
                    listed = rows(await get(client, "/models"))
                    # These cloud catalogs can omit capability fields. Only use
                    # an exact classified preset for IDs returned by upstream.
                    preset_kinds = compatible_preset_kinds(preset)
                    registrations = {}
                    if preset == "xinference" and any(
                        "audio" in tokens(r.get("model_type")) and not tokens(r.get("model_ability")) and not classify(r)
                        for r in listed
                    ):
                        # Older audio descriptions omit model_ability. Join by the
                        # provider's registered model_name, not the deployed UID.
                        payload = await get(client, "/model_registrations/audio", {"detailed": "true"}, optional=True)
                        if not isinstance(payload, list):
                            raise ValueError()
                        for registration in payload:
                            if isinstance(registration, dict) and isinstance(registration.get("model_name"), str):
                                name = registration["model_name"]
                                kind = classify(registration)
                                registrations[name] = kind if name not in registrations or registrations[name] == kind else None
                    for row in listed:
                        kind = classify(row, preset_kinds.get(row["id"].casefold()))
                        if (not kind and preset == "xinference" and "audio" in tokens(row.get("model_type"))
                                and not tokens(row.get("model_ability"))):
                            name = row.get("model_name")
                            if isinstance(name, str) and registrations.get(name) == "asr":
                                kind = "asr"
                        # DeepSeek's official legacy list is exclusively language
                        # models; do not override explicit incompatible metadata.
                        if not kind and preset == "deepseek" and not any(
                            k in row for k in ("kind", "model_type", "type", "task", "capabilities",
                                               "model_ability", "supported_tasks", "output_modalities")
                        ):
                            kind = "llm"
                        add(row, kind)
    except (httpx.HTTPError, TimeoutError, ValueError, KeyError, TypeError, RecursionError, AttributeError):
        raise HTTPException(502, "provider_discovery_failed") from None
    finally:
        headers.clear()
    return dict(sorted((mid, kind) for mid, kind in found.items() if kind)[:500])
