"""Request-local resolver regression with real SQLAlchemy rows and synthetic credentials."""
from concurrent.futures import ThreadPoolExecutor
import json
from statistics import median
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from pydantic import SecretStr
from sqlalchemy import JSON, MetaData, create_engine
from sqlalchemy.orm import Session

from app import asr_binding, tts_catalog
from app.asr_parameters import validated_asr
from app.models import ModelProvider, ProviderModel, ProviderVoice
from app.provider_credentials import encrypt, model_identity

SEED3 = "doubao-seed-tts-3.0"
STREAM_ASR = "seed-asr-realtime-2.0"


@pytest.fixture
def resolver_store(tmp_path):
    # Only the three relevant tables, with the SQLite JSON equivalent in the
    # test-local metadata (production JSONB metadata is untouched).
    engine = create_engine(f"sqlite:///{tmp_path / 'resolver.db'}", hide_parameters=True)
    metadata = MetaData()
    ModelProvider.__table__.to_metadata(metadata)
    model_table = ProviderModel.__table__.to_metadata(metadata)
    model_table.c.tts_voice_snapshot.type = JSON()
    ProviderVoice.__table__.to_metadata(metadata)
    metadata.create_all(engine)
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA journal_mode=WAL")
    def config(tenant="a"):
        return SimpleNamespace(oidc_issuer="fixture-issuer-" + tenant,
            cascade_managed_upstream="ws://fixture/v1/realtime",
            cascade_route_secret=SecretStr("fixture-signing-secret"),
            provider_key_dir=tmp_path / "keys")
    yield engine, config
    engine.dispose()


def add(engine, cfg, preset, base, model, *, kind="tts", provider_key="fixture-provider",
        model_key=None, suffix="a", directory_size=0):
    pid, mid = "p-" + suffix, "m-" + suffix
    provider_ciphertext = (encrypt(cfg.provider_key_dir, cfg.oidc_issuer, pid, provider_key, create=True)
                           if provider_key is not None else None)
    model_ciphertext = (encrypt(cfg.provider_key_dir, cfg.oidc_issuer, model_identity(pid, mid),
                               model_key, create=True) if model_key is not None else None)
    p = ModelProvider(id=pid, issuer=cfg.oidc_issuer, name=preset, preset_id=preset,
                      base_url=base, credential_ciphertext=provider_ciphertext)
    m = ProviderModel(id=mid, provider_id=pid, model_id=model, kind=kind, alias=model,
                      credential_ciphertext=model_ciphertext)
    if directory_size:
        m.tts_voice_snapshot = {"scope": tts_catalog.voice_sync_scope(p, m),
            "default": "fixture-voice-0000",
            "voices": [{"id": f"fixture-voice-{i:04d}", "name": f"Fixture {i}",
                        "preset": True, "source": "system"} for i in range(directory_size)]}
    with Session(engine) as db, db.begin():
        db.add(p)
        db.flush()
        db.add(m)
        db.flush()
        if kind == "tts":
            db.add(ProviderVoice(model_id=mid, voice_id="fixture-manual", name="Manual"))
            if directory_size:
                db.add(ProviderVoice(model_id=mid, voice_id="fixture-voice-0001", name="Hidden", hidden=True))
    return mid, pid


def describe(binding):
    return {"route": binding.worker_route, "connection_ref": binding.connection_ref,
            "model_id": binding.model_id}


def tts_descriptor(engine, cfg, mid):
    with Session(engine) as db:
        m, p = next(tts_catalog.available_tts(db, cfg, mid))
        return describe(tts_catalog.binding_for(cfg, m, p))


def asr_descriptor(engine, cfg, mid, streaming=True):
    with Session(engine) as db:
        binding = next(asr_binding.available_asr(db, cfg, mid))
    descriptor = describe(binding)
    if streaming:
        descriptor["parameters"] = validated_asr("volcengine", STREAM_ASR, {})
    return descriptor


def legacy_tts(db, cfg, mid):
    # Previously used UI model choice and a second directory/decrypt; its
    # ordinary valid-route output is the compatibility oracle.
    m, p = next(tts_catalog.available_tts(db, cfg, mid))
    choice = tts_catalog.choice(db, m, p)
    env = tts_catalog.upstream_env(cfg, m, p, choice)
    tts_catalog.settings_from_config(env)
    return {"env": env, "voices": [v.id for v in choice.voices]}


@pytest.mark.parametrize("preset,base,model,key", [
    ("volcengine", "https://openspeech.bytedance.com", SEED3, "fixture-seed3"),
    ("volcengine", "https://openspeech.bytedance.com", "seed-icl-2.0", '{"app_id":"fixture-app","key":"fixture-key"}'),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3-tts-flash-realtime", "fixture-key"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-audio-3.1-tts-flash", "fixture-key"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "cosyvoice-v3.5-flash", "fixture-key"),
    ("minimax", "https://api.minimaxi.com/v1", "speech-2.8-turbo", "fixture-key"),
    ("xfyun", "https://cn-huabei-1.xf-yun.com", "x5_clone", '{"app_id":"fixture-app","key":"fixture-key","secret":"fixture-secret"}'),
    ("xfyun", "https://cn-huabei-1.xf-yun.com", "x6_clone", '{"app_id":"fixture-app","key":"fixture-key","secret":"fixture-secret"}'),
    ("vllm", "http://fixture/v1", "fixture-model", None),
])
def test_tts_all_adapter_results_unchanged(resolver_store, preset, base, model, key):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, preset, base, model, provider_key=key,
                 directory_size=3050 if model == SEED3 else 0)
    desc = tts_descriptor(engine, cfg, mid)
    with patch.object(tts_catalog, "voice_directory", wraps=tts_catalog.voice_directory) as directories, \
         patch.object(tts_catalog, "decrypt", wraps=tts_catalog.decrypt) as decrypt:
        with Session(engine) as db:
            old = legacy_tts(db, cfg, mid)
        assert directories.call_count == 2
        assert decrypt.call_count == (2 if model == SEED3 else int(key is not None))
        directories.reset_mock()
        decrypt.reset_mock()
        with Session(engine) as db:
            result = tts_catalog.managed_tts_config(db, cfg, desc)
        assert result == old
        assert directories.call_count == 1
        assert decrypt.call_count == int(key is not None)
        assert "fixture-manual" in result["voices"]
        assert "fixture-voice-0001" not in result["voices"]
        assert result["env"]["OMNI_TTS_API_VOICE"] in result["voices"]
        # The next request re-reads/re-decrypts rather than a shared cache hit.
        with Session(engine) as db:
            assert tts_catalog.managed_tts_config(db, cfg, desc) == old
        assert directories.call_count == 2
        assert decrypt.call_count == 2 * int(key is not None)


@pytest.mark.parametrize("change", ["voice_revision", "provider_disabled", "model_disabled", "rotation"])
def test_tts_rejects_commit_during_resolver_before_exit(resolver_store, monkeypatch, change):
    engine, config = resolver_store
    cfg = config()
    mid, pid = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com", SEED3,
                   directory_size=8)
    desc = tts_descriptor(engine, cfg, mid)
    original = tts_catalog.settings_from_config
    def validate(env):
        result = original(env)
        with Session(engine) as writer, writer.begin():
            m, p = writer.get(ProviderModel, mid), writer.get(ModelProvider, pid)
            if change == "voice_revision":
                writer.get(ProviderVoice, (mid, "fixture-manual")).hidden = True
                m.version += 1
            elif change == "provider_disabled":
                p.enabled = False
                p.version += 1
            elif change == "model_disabled":
                m.enabled = False
                m.version += 1
            elif change == "rotation":
                m.credential_ciphertext = encrypt(cfg.provider_key_dir, p.issuer, model_identity(pid, mid),
                                                  "fixture-new-model-key")
                m.version += 1
        return result
    monkeypatch.setattr(tts_catalog, "settings_from_config", validate)
    with Session(engine) as db:
        assert tts_catalog.managed_tts_config(db, cfg, desc) is None
    monkeypatch.setattr(tts_catalog, "settings_from_config", original)
    with Session(engine) as db:
        assert tts_catalog.managed_tts_config(db, cfg, desc) is None
    if change in {"voice_revision", "rotation"}:
        current = tts_descriptor(engine, cfg, mid)
        with Session(engine) as db:
            result = tts_catalog.managed_tts_config(db, cfg, current)
        if change == "voice_revision":
            assert "fixture-manual" not in result["voices"]
        else:
            assert result["env"]["OMNI_TTS_API_KEY"] == "fixture-new-model-key"


@pytest.mark.parametrize("override", [None, "fixture-asr-model"])
def test_stream_asr_decrypts_once_per_request(resolver_store, override):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com", STREAM_ASR,
                 kind="asr", model_key=override)
    desc = asr_descriptor(engine, cfg, mid)
    with patch.object(asr_binding, "decrypt", wraps=asr_binding.decrypt) as decrypt:
        for i in range(2):
            with Session(engine) as db:
                result = asr_binding.managed_asr_config(db, cfg, desc)
            assert result == {"provider": "volcengine", "base_url": "https://openspeech.bytedance.com",
                "model": STREAM_ASR, "api_key": override or "fixture-provider", "parameters": desc["parameters"]}
            assert decrypt.call_count == i + 1
    for wrong in ({**desc, "route": "oda_"+"0"*60}, {**desc, "parameters": {"invalid": True}}):
        with Session(engine) as db:
            assert asr_binding.managed_asr_config(db, cfg, wrong) is None


def test_stream_asr_rejects_rotation_during_validation(resolver_store, monkeypatch):
    engine, config = resolver_store
    cfg = config()
    mid, pid = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com", STREAM_ASR, kind="asr")
    old = asr_descriptor(engine, cfg, mid)
    validate = asr_binding.validated_asr
    def rotate(*args):
        result = validate(*args)
        with Session(engine) as writer, writer.begin():
            p = writer.get(ModelProvider, pid)
            p.credential_ciphertext = encrypt(cfg.provider_key_dir, p.issuer, pid, "fixture-new-key")
            p.version += 1
        return result
    monkeypatch.setattr(asr_binding, "validated_asr", rotate)
    with Session(engine) as db:
        assert asr_binding.managed_asr_config(db, cfg, old) is None
    monkeypatch.setattr(asr_binding, "validated_asr", validate)
    with Session(engine) as db:
        assert asr_binding.managed_asr_config(db, cfg, old) is None
    new = asr_descriptor(engine, cfg, mid)
    with Session(engine) as db:
        assert asr_binding.managed_asr_config(db, cfg, new)["api_key"] == "fixture-new-key"


def test_batch_asr_unchanged(resolver_store):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, "vllm", "http://fixture/v1", "fixture-batch", kind="asr")
    desc = asr_descriptor(engine, cfg, mid, False)
    with patch.object(asr_binding, "decrypt", wraps=asr_binding.decrypt) as decrypt:
        with Session(engine) as db:
            assert asr_binding.managed_asr_config(db, cfg, desc) == {
                "provider": "vllm", "base_url": "http://fixture/v1", "model": "fixture-batch",
                "api_key": "fixture-provider"}
        assert decrypt.call_count == 1


@pytest.mark.parametrize("kind", ["tts", "asr"])
@pytest.mark.parametrize("bad_key", ["corrupt", '{"app_id":"legacy","key":"fixture"}'])
def test_bad_explicit_override_does_not_fallback(resolver_store, kind, bad_key):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com",
                 SEED3 if kind == "tts" else STREAM_ASR, kind=kind, model_key="fixture-good")
    tts = kind == "tts"
    desc = tts_descriptor(engine, cfg, mid) if tts else asr_descriptor(engine, cfg, mid)
    with Session(engine) as db, db.begin():
        m = db.get(ProviderModel, mid)
        m.credential_ciphertext = ("not-valid-ciphertext" if bad_key == "corrupt" else
            encrypt(cfg.provider_key_dir, cfg.oidc_issuer, model_identity(m.provider_id, mid), bad_key))
        m.version += 1
    resolver, available = ((tts_catalog.managed_tts_config, tts_catalog.available_tts) if tts else
                           (asr_binding.managed_asr_config, asr_binding.available_asr))
    with Session(engine) as db:
        assert list(available(db, cfg, mid)) == []
        assert resolver(db, cfg, desc) is None


def test_tts_wrong_route_and_hidden_voice_remain_denied(resolver_store):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com", SEED3, directory_size=8)
    desc = tts_descriptor(engine, cfg, mid)
    with Session(engine) as db:
        assert tts_catalog.managed_tts_config(db, cfg, {**desc, "route": "odt_" + "0"*60}) is None
        assert tts_catalog.managed_tts_config(db, cfg, {**desc, "model_id": "wrong"}) is None
        resolved = tts_catalog.managed_tts_config(db, cfg, desc)
        m, provider = next(tts_catalog.available_tts(db, cfg, mid))
        choice = tts_catalog.choice(db, m, provider)
        assert {v.id for v in choice.voices} == set(resolved["voices"])
        with pytest.raises(ValueError, match="Unsupported TTS voice"):
            tts_catalog.validate_choice(choice, "volcengine_seed3", {"voice": "fixture-voice-0001"})
        assert tts_catalog.validate_choice(choice, "volcengine_seed3", {"voice": "fixture-manual"}) == {
            "voice": "fixture-manual"}


def test_parallel_stream_asr_tenant_isolation(resolver_store):
    engine, config = resolver_store
    items = []
    for tenant in ("a", "b"):
        cfg = config(tenant)
        mid, _ = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com", STREAM_ASR,
                     kind="asr", suffix=tenant, model_key="fixture-key-"+tenant)
        desc = asr_descriptor(engine, cfg, mid)
        items.append((cfg, desc, "fixture-key-"+tenant))
    def resolve(i):
        cfg, desc, expected = items[i%2]
        with Session(engine) as db:
            assert asr_binding.managed_asr_config(db, cfg, items[(i+1)%2][1]) is None
            assert asr_binding.managed_asr_config(db, cfg, desc)["api_key"] == expected
    with ThreadPoolExecutor(4) as executor:
        list(executor.map(resolve, range(12)))


def test_parallel_tenant_isolation(resolver_store):
    engine, config = resolver_store
    items = []
    for tenant in ("a", "b"):
        cfg = config(tenant)
        mid, _ = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com", SEED3,
                     suffix=tenant, model_key="fixture-key-"+tenant, directory_size=8)
        desc = tts_descriptor(engine, cfg, mid)
        items.append((cfg, desc, "fixture-key-"+tenant))
    def resolve(i):
        cfg, desc, expected = items[i%2]
        with Session(engine) as db:
            assert tts_catalog.managed_tts_config(db, cfg, items[(i+1)%2][1]) is None
            assert tts_catalog.managed_tts_config(db, cfg, desc)["env"]["OMNI_TTS_API_KEY"] == expected
    with ThreadPoolExecutor(4) as executor:
        list(executor.map(resolve, range(12)))


def test_seed3_large_catalog_profile(resolver_store):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com", SEED3,
                 directory_size=3050)
    desc = tts_descriptor(engine, cfg, mid)
    old_times, new_times = [], []
    for _ in range(5):
        with Session(engine) as db:
            start = perf_counter()
            old = legacy_tts(db, cfg, mid)
            old_times.append((perf_counter()-start)*1000)
        with Session(engine) as db:
            start = perf_counter()
            new = tts_catalog.managed_tts_config(db, cfg, desc)
            new_times.append((perf_counter()-start)*1000)
        assert old == new
    print(json.dumps({"fixture_voices": 3050, "iterations": 5,
        "legacy_median_ms": round(median(old_times),2), "dedup_median_ms": round(median(new_times),2)}))
    # Deterministic correctness/call-count tests above, not machine-dependent timing gates.
