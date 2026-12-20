"""Provider classification fixtures intentionally use arbitrary model aliases."""
import asyncio

import httpx
import pytest

from app import provider_discovery as discovery


def run(monkeypatch, preset, handler, base_url="https://provider.test/v1"):
    original = httpx.AsyncClient
    def client(**kwargs):
        assert not kwargs["follow_redirects"] and not kwargs["trust_env"]
        return original(transport=httpx.MockTransport(handler), **kwargs)
    monkeypatch.setattr(discovery.httpx, "AsyncClient", client)
    return asyncio.run(discovery.discover_models(preset, base_url, "fixture-key"))


def test_xinference_audio_and_llm(monkeypatch):
    def handler(request):
        assert request.headers["authorization"] == "Bearer fixture-key"
        if request.url.path.endswith("/model_registrations/audio"):
            assert request.url.params["detailed"] == "true"
            return httpx.Response(200, json=[
                {"model_name": "registered-a", "model_ability": ["audio2text"]},
                {"model_name": "registered-b", "model_ability": ["text2audio"]},
            ])
        return httpx.Response(200, json={"data": [
            {"id": "random-1", "model_type": "LLM", "model_ability": ["chat"]},
            {"id": "random-2", "model_type": "audio", "model_ability": ["audio2text"]},
            {"id": "random-3", "model_type": "audio", "model_name": "registered-a"},
            {"id": "random-4", "model_type": "audio", "model_name": "registered-b"},
            {"id": "random-5", "model_type": "audio", "model_ability": ["text2audio"]},
            {"id": "embedding-looks-like-chat", "model_type": "embedding"},
            {"id": "ASR-in-name-only"},
            {"id": "bad", "model_type": "LLM"}, {"id": "bad", "model_type": "embedding"},
        ]})
    assert run(monkeypatch, "xinference", handler) == {
        "random-1": "llm", "random-2": "asr", "random-3": "asr"}


def test_siliconflow_official_filters(monkeypatch):
    calls = []
    def handler(request):
        subtype = request.url.params["sub_type"]
        calls.append(subtype)
        return httpx.Response(200, json={"data": [{"id": {"chat": "a", "speech-to-text": "b"}[subtype]}]})
    assert run(monkeypatch, "siliconflow", handler) == {"a": "llm", "b": "asr"}
    assert calls == ["chat", "speech-to-text"]


@pytest.mark.parametrize("preset", ["vllm", "qwen", "minimax"])
def test_generic_metadata_requires_evidence(monkeypatch, preset):
    def handler(request):
        return httpx.Response(200, json={"data": [
            {"id": "a", "supported_tasks": ["generate"]},
            {"id": "b", "capabilities": ["ASR"]},
            {"id": "c", "task": "embed"},
            {"id": "d", "model_type": "audio", "model_ability": ["text2audio"]},
            {"id": "qwen-asr-name-only"},
        ]})
    assert run(monkeypatch, preset, handler) == {"a": "llm", "b": "asr"}


@pytest.mark.parametrize(("preset", "base_url", "known", "conflict", "voice"), [
    ("minimax", "https://api.minimaxi.com/v1", "MiniMax-M4", "MiniMax-M3", "speech-2.8-turbo"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "Qwen-Plus", "qwen-max", "qwen3-tts-flash-realtime"),
])
def test_cloud_compatibility_lists_classify_exact_presets(monkeypatch, preset, base_url, known, conflict, voice):
    def handler(request):
        assert str(request.url) == base_url + "/models"
        assert request.headers["authorization"] == "Bearer fixture-key"
        return httpx.Response(200, json={"object": "list", "data": [
            {"id": known, "object": "model", "owned_by": preset},
            {"id": conflict, "type": "embedding"},
            {"id": voice, "object": "model"},
            {"id": known + "-unrecognized", "object": "model"},
            {"id": "new-chat", "capabilities": ["chat"]},
        ]})

    assert run(monkeypatch, preset, handler, base_url) == {known: "llm", "new-chat": "llm"}


def test_deepseek_legacy_list_and_explicit_types(monkeypatch):
    def handler(request):
        return httpx.Response(200, json={"data": [
            {"id": "a", "object": "model"},
            {"id": "b", "input_modalities": ["text"], "output_modalities": ["text"]},
            {"id": "c", "type": "embedding"},
        ]})
    assert run(monkeypatch, "deepseek", handler) == {"a": "llm", "b": "llm"}


def test_anthropic_only_manual():
    assert not discovery.supports_discovery("minimax", "https://api.minimaxi.com/anthropic")


def test_qwen_workspace_catalog(monkeypatch):
    from app.provider_presets import valid_root
    base = "https://ws-example.cn-beijing.maas.aliyuncs.com/compatible-mode/v1"
    assert valid_root("qwen", base)
    assert not valid_root("qwen", base.replace("aliyuncs.com", "aliyuncs.com.evil.test"))
    original = httpx.AsyncClient
    calls = []

    def handler(request):
        assert request.url.host == "ws-example.cn-beijing.maas.aliyuncs.com"
        assert request.url.path == "/api/v1/models"
        assert request.url.params.get_list("capabilities") == ["TG", "ASR"]
        page = int(request.url.params["page_no"])
        calls.append(page)
        models = ([{"model": "opaque-id-1", "capabilities": ["TG"]}] if page == 1 else
                  [{"model": "opaque-id-2", "capabilities": ["ASR"]},
                   {"model": "opaque-id-3", "capabilities": ["TTS"]}])
        return httpx.Response(200, json={"success": True, "output": {"models": models, "total": 51}})

    monkeypatch.setattr(discovery.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    assert asyncio.run(discovery.discover_models("qwen", base, "fixture")) == {
        "opaque-id-1": "llm", "opaque-id-2": "asr"}
    assert calls == [1, 2]
