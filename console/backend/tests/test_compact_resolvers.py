"""Compact TTS wire, authoritative exit checks, and request-local DB reuse."""
from statistics import median
from time import perf_counter
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app import api_binding, asr_binding, tts_catalog
from app.api_llm_resolver import resolver_router
from app.models import ModelProvider, ProviderModel, ProviderVoice
from app.provider_credentials import encrypt, model_identity
from omniduplex_native.tts_route_parameters import TTS_COMPACT_HEADER, compact_voice_header
from tests.test_resolver_request_dedup import (add, asr_descriptor, describe, resolver_store,
                                              tts_descriptor, SEED3, STREAM_ASR)


@pytest.mark.parametrize("preset,base,model,key", [
    ("volcengine", "https://openspeech.bytedance.com", SEED3, "fixture"),
    ("volcengine", "https://openspeech.bytedance.com", "seed-icl-2.0", '{"app_id":"fixture","key":"fixture"}'),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-audio-4-tts", "fixture"),
    ("qwen", "https://ws-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "qwen-audio-4-tts", "fixture"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3-tts-flash-realtime", "fixture"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-audio-3.1-tts-flash", "fixture"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "cosyvoice-v3.5-flash", "fixture"),
    ("minimax", "https://api.minimaxi.com/v1", "speech-2.8-turbo", "fixture"),
    ("xfyun", "https://cn-huabei-1.xf-yun.com", "x5_clone", '{"app_id":"fixture","key":"fixture","secret":"fixture"}'),
    ("xfyun", "https://cn-huabei-1.xf-yun.com", "x6_clone", '{"app_id":"fixture","key":"fixture","secret":"fixture"}'),
    ("vllm", "http://fixture/v1", "fixture-tts", None),
])
def test_compact_voice_matches_full_directory(resolver_store, preset, base, model, key):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, preset, base, model, provider_key=key, directory_size=20)
    descriptor = tts_descriptor(engine, cfg, mid)
    with Session(engine) as db:
        full = tts_catalog.managed_tts_config(db, cfg, descriptor)
    assert full and "fixture-voice-0001" not in full["voices"]
    with patch.object(tts_catalog, "voice_directory", side_effect=AssertionError("UI directory rebuilt")):
        for voice in [None, full["voices"][0], full["voices"][-1], "fixture-manual", "fixture-voice-0000"]:
            with Session(engine) as db:
                result = tts_catalog.managed_tts_config(db, cfg, descriptor, compact=True, requested_voice=voice)
            assert result == {"env": full["env"], "voice": voice or full["env"]["OMNI_TTS_API_VOICE"]}
        for voice in ("fixture-voice-0001", "not-present"):
            with Session(engine) as db:
                assert tts_catalog.managed_tts_config(db, cfg, descriptor, compact=True, requested_voice=voice) is None
        with Session(engine) as db:
            assert tts_catalog.managed_tts_config(db, config("other"), descriptor, compact=True) is None


def test_compact_http_payload_and_backward_compatibility(resolver_store):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com", SEED3, directory_size=3050)
    descriptor = tts_descriptor(engine, cfg, mid)
    app = FastAPI()
    app.include_router(resolver_router(cfg, engine, path="/tts", lookup_config=tts_catalog.managed_tts_config,
                                       token="fixture", tts_timing=True))
    auth = {"Authorization": "Bearer fixture"}
    compact = {**auth, TTS_COMPACT_HEADER: compact_voice_header("fixture-manual")}
    with TestClient(app) as client:
        old, new = [], []
        for _ in range(5):
            start = perf_counter()
            full = client.post("/tts", json=descriptor, headers=auth)
            old.append((perf_counter()-start)*1000)
            start = perf_counter()
            selected = client.post("/tts", json=descriptor, headers=compact)
            new.append((perf_counter()-start)*1000)
            assert full.status_code == selected.status_code == 200
            assert full.json()["descriptor"] == selected.json()["descriptor"] == descriptor
            assert selected.json()["config"] == {"env":full.json()["config"]["env"], "voice":"fixture-manual"}
            assert selected.headers["Cache-Control"] == "no-store"
        assert len(selected.content) < len(full.content) / 20
        print("synthetic resolver body bytes", len(full.content), len(selected.content),
              "median ms", round(median(old), 2), round(median(new), 2))
        assert client.post("/tts", json=descriptor, headers={TTS_COMPACT_HEADER: compact_voice_header(None)}).status_code == 401
        assert client.post("/tts", json=descriptor, headers={**auth, TTS_COMPACT_HEADER:"invalid"}).status_code == 400
        assert client.post("/tts", json=descriptor, headers={**auth, TTS_COMPACT_HEADER:compact_voice_header("hidden")}).status_code == 409


def test_compact_directory_fallback_and_version_race(resolver_store, monkeypatch):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com", SEED3, directory_size=20)
    descriptor = tts_descriptor(engine, cfg, mid)
    # The existing Pydantic path accepts bool coercion; preserve it if an
    # older snapshot differs from canonical persisted fields.
    with Session(engine) as db, db.begin():
        m = db.get(ProviderModel, mid)
        snapshot = dict(m.tts_voice_snapshot)
        snapshot["voices"] = [{**v, "preset": "true"} for v in snapshot["voices"]]
        m.tts_voice_snapshot = snapshot
    with patch.object(tts_catalog, "voice_directory", wraps=tts_catalog.voice_directory) as fallback:
        with Session(engine) as db:
            assert tts_catalog.managed_tts_config(db, cfg, descriptor, compact=True)
        assert fallback.call_count == 1
    original = tts_catalog.settings_from_config
    def change(env):
        result = original(env)
        with Session(engine) as writer, writer.begin():
            writer.get(ProviderVoice, (mid, "fixture-manual")).hidden = True
            writer.get(ProviderModel, mid).version += 1
        return result
    monkeypatch.setattr(tts_catalog, "settings_from_config", change)
    with Session(engine) as db:
        assert tts_catalog.managed_tts_config(db, cfg, descriptor, compact=True,
                                              requested_voice="fixture-manual") is None


@pytest.mark.parametrize("kind", ["llm", "batch", "stream"])
def test_private_resolvers_single_row_pair_and_fresh_revision(resolver_store, kind, monkeypatch):
    engine, config = resolver_store
    cfg = config()
    is_asr = kind != "llm"
    preset = "volcengine" if kind == "stream" else "vllm"
    root = "https://openspeech.bytedance.com" if kind == "stream" else "http://fixture/v1"
    mid, pid = add(engine, cfg, preset, root, STREAM_ASR if kind == "stream" else "fixture-model",
                   kind="asr" if is_asr else "llm", model_key="fixture-override")
    module = asr_binding if is_asr else api_binding
    if is_asr:
        desc = asr_descriptor(engine, cfg, mid, kind == "stream")
        lookup = asr_binding.managed_asr_config
    else:
        with Session(engine) as db:
            desc = describe(next(api_binding.available(db, cfg, mid)))
        lookup = api_binding.managed_route_config
    reads = []
    def observe(conn, cursor, sql, params, context, executemany):
        if sql.lstrip().lower().startswith("select"):
            reads.append(sql)
    event.listen(engine, "before_cursor_execute", observe)
    try:
        with patch.object(module, "decrypt", wraps=module.decrypt) as decrypt:
            with Session(engine) as db:
                result = lookup(db, cfg, desc)
            assert result["api_key"] == "fixture-override"
            assert decrypt.call_count == 1
            assert len(reads) == 2  # one authoritative joined row, one latest-version scalar
            with Session(engine) as db:
                assert lookup(db, cfg, {**desc, "route":desc["route"][:4]+"0"*60}) is None
            assert decrypt.call_count == 1  # rejected signed route before decrypt
    finally:
        event.remove(engine, "before_cursor_execute", observe)
    actual = module.decrypt
    def rotate(*args, **kwargs):
        key = actual(*args, **kwargs)
        with Session(engine) as writer, writer.begin():
            model = writer.get(ProviderModel, mid)
            model.credential_ciphertext = encrypt(cfg.provider_key_dir, cfg.oidc_issuer,
                                                   model_identity(pid, mid), "rotated")
            model.version += 1
        return key
    monkeypatch.setattr(module, "decrypt", rotate)
    with Session(engine) as db:
        assert lookup(db, cfg, desc) is None
