"""Exercise the admitted Gateway grant, fresh DB checks, and legacy fallback."""
from concurrent.futures import ThreadPoolExecutor
import os
from uuid import uuid4
from dataclasses import replace
from datetime import timedelta
from statistics import median
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from sqlalchemy import JSON, MetaData, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import JSONB
from starlette.datastructures import Headers, QueryParams

from app import gateway, api_binding, asr_binding, tts_catalog, provider_credentials
from app.access import digest, now
from app.models import (ApiKey, Application, LoginSession, ModelProvider, ProviderModel,
                        ProviderVoice, RealtimeSession, User)
from tests.test_resolver_request_dedup import add, resolver_store, SEED3, STREAM_ASR


@pytest.fixture(params=["sqlite", "postgresql"])
def monitor_store(request, tmp_path):
    if request.param == "sqlite":
        yield request.getfixturevalue("resolver_store")
        return
    url = os.environ.get("OD_TEST_DATABASE_URL")
    if not url:
        pytest.skip("PostgreSQL integration database not configured")
    schema = "test_gateway_light_" + uuid4().hex
    admin = create_engine(url)
    with admin.begin() as connection:
        connection.execute(text("CREATE SCHEMA " + schema))
    engine = create_engine(make_url(url).update_query_dict({"options": "-csearch_path=" + schema}),
                           hide_parameters=True)
    try:
        metadata = MetaData()
        for model in (ModelProvider, ProviderModel, ProviderVoice):
            model.__table__.to_metadata(metadata)
        metadata.create_all(engine)
        from pydantic import SecretStr
        def config(tenant="a"):
            return SimpleNamespace(oidc_issuer="fixture-issuer-" + tenant,
                cascade_managed_upstream="ws://fixture/v1/realtime",
                cascade_route_secret=SecretStr("fixture-signing-secret"),
                provider_key_dir=tmp_path / "keys")
        yield engine, config
    finally:
        engine.dispose()
        with admin.begin() as connection:
            connection.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        admin.dispose()


@pytest.fixture
def grant_store(monitor_store, monkeypatch):
    engine, config = monitor_store
    cfg = config()
    cfg.shared_cascade = False
    cfg.mcp_executor_enabled = False
    metadata = MetaData()
    for model in (User, Application, ApiKey, LoginSession, RealtimeSession):
        table = model.__table__.to_metadata(metadata)
        for column in table.columns:
            if engine.dialect.name == "sqlite" and isinstance(column.type, JSONB):
                column.type = JSON()
    metadata.create_all(engine)
    tts_id, provider_id = add(engine, cfg, "volcengine", "https://openspeech.bytedance.com",
                              SEED3, suffix="seed", directory_size=3050)
    asr_id = "m-stream"
    with Session(engine) as db, db.begin():
        db.add(ProviderModel(id=asr_id, provider_id=provider_id, model_id=STREAM_ASR,
                             kind="asr", alias=STREAM_ASR))
    # Only unsupported infrastructure is substituted (PG lock, live head
    # selection and lease reservation); auth, grant creation, DB reads, real
    # encrypted credentials, and monitor checks exercise production code.
    if engine.dialect.name == "sqlite":
        monkeypatch.setattr(gateway, "lock_access", lambda db: None)
    monkeypatch.setattr(gateway, "paused", lambda *args: False)
    monkeypatch.setattr(gateway, "choose", lambda *args: (cfg.cascade_managed_upstream, None))
    monkeypatch.setattr(gateway, "reserve", lambda *args: now() + timedelta(minutes=1))
    monkeypatch.setattr(gateway, "configured_defaults", lambda *args: {})
    secret = "od_sk_fixture"
    with Session(engine) as db, db.begin():
        db.add(User(id=1, issuer=cfg.oidc_issuer, subject="owner", name="owner", status="active"))
        db.add(User(id=2, issuer=cfg.oidc_issuer, subject="actor", name="actor", status="active"))
        db.flush()
        db.add(Application(id="app", owner_id=1, name="fixture", description="", model="cascade",
                           asr_model_id=asr_id, tts_model_id=tts_id))
        db.flush()
        db.add(ApiKey(id="key", app_id="app", name="fixture", prefix="fixture", digest=digest(secret)))
        db.add(LoginSession(digest=digest("fixture-session"), user_id=2, expires=now()+timedelta(hours=1)))
    socket = SimpleNamespace(query_params=QueryParams("model=cascade"),
                             headers=Headers({"authorization": "Bearer "+secret}))
    grant = gateway.authorize(engine, cfg, socket)
    assert grant and grant.asr_validation and grant.tts_validation
    assert grant.asr_validation.key_digest and grant.tts_validation.key_digest
    return engine, cfg, grant


def legacy(engine, cfg, grant):
    # Grants lacking proof (e.g. hand-constructed) keep original full behavior.
    return gateway.still_authorized(engine, cfg, replace(grant, asr_validation=None, tts_validation=None))


def test_admitted_gateway_skips_directory_and_decrypt(grant_store):
    engine, cfg, grant = grant_store
    assert legacy(engine, cfg, grant)
    statements = []
    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.lower())
    event.listen(engine, "before_cursor_execute", capture)
    try:
        with patch.object(tts_catalog, "voice_directory", side_effect=AssertionError("directory rebuilt")), \
             patch.object(tts_catalog, "decrypt", side_effect=AssertionError("TTS decrypted")), \
             patch.object(asr_binding, "decrypt", side_effect=AssertionError("ASR decrypted")):
            for _ in range(3):
                assert gateway.still_authorized(engine, cfg, grant)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert not any("provider_voices" in sql or "tts_voice_snapshot" in sql for sql in statements)
    assert "fixture-provider" not in repr(grant)
    assert repr(grant.asr_validation) == "RouteValidation()"


@pytest.mark.parametrize("mutation", [
    "key_revoked", "key_expired", "key_disabled", "key_generation",
    "owner_issuer", "app_disabled", "app_version", "app_asr_binding", "app_tts_binding",
    "asr_disabled", "tts_disabled", "provider_disabled", "provider_version", "provider_issuer",
    "asr_version", "tts_voice_revision", "tts_deleted", "asr_credential_corrupt",
    "tts_credential_corrupt", "route_secret", "key_file_deleted", "key_file_corrupt", "key_file_permissions",
])
def test_monitor_revokes_on_authoritative_change(grant_store, mutation):
    engine, cfg, grant = grant_store
    assert gateway.still_authorized(engine, cfg, grant)
    with Session(engine) as db, db.begin():
        key = db.get(ApiKey, "key")
        app = db.get(Application, "app")
        owner = db.get(User, 1)
        asr = db.get(ProviderModel, grant.asr_binding.id)
        tts = db.get(ProviderModel, grant.tts_binding.id)
        p = db.get(ModelProvider, grant.tts_binding.provider_id)
        if mutation == "key_revoked": key.revoked_at = now()
        elif mutation == "key_expired": key.expires_at = now()-timedelta(seconds=1)
        elif mutation == "key_disabled": key.enabled = False
        elif mutation == "key_generation": key.generation += 1
        elif mutation == "owner_issuer": owner.issuer = "other"
        elif mutation == "app_disabled": app.enabled = False
        elif mutation == "app_version": app.version += 1
        elif mutation == "app_asr_binding": app.asr_model_id = None
        elif mutation == "app_tts_binding": app.tts_model_id = None
        elif mutation == "asr_disabled": asr.enabled = False
        elif mutation == "tts_disabled": tts.enabled = False
        elif mutation == "provider_disabled": p.enabled = False
        elif mutation == "provider_version": p.version += 1
        elif mutation == "provider_issuer": p.issuer = "other"
        elif mutation == "asr_version": asr.version += 1
        elif mutation == "tts_voice_revision":
            tts.version += 1
            db.get(ProviderVoice, (tts.id, "fixture-manual")).hidden = True
        elif mutation == "tts_deleted": db.delete(tts)
        elif mutation == "asr_credential_corrupt": asr.credential_ciphertext = "invalid"
        elif mutation == "tts_credential_corrupt": tts.credential_ciphertext = "invalid"
    if mutation == "route_secret":
        from pydantic import SecretStr
        cfg.cascade_route_secret = SecretStr("changed-signing-secret")
    path = provider_credentials._path(cfg.provider_key_dir, cfg.oidc_issuer)
    if mutation == "key_file_deleted": path.unlink()
    elif mutation == "key_file_corrupt": path.write_bytes(b"invalid")
    elif mutation == "key_file_permissions": path.chmod(0o644)
    assert not legacy(engine, cfg, grant)
    assert not gateway.still_authorized(engine, cfg, grant)


def test_browser_actor_and_tenant_revocation(grant_store):
    engine, cfg, grant = grant_store
    browser = replace(grant, key_id=None, browser_user_id=2, session_digest=digest("fixture-session"))
    assert gateway.still_authorized(engine, cfg, browser)
    with Session(engine) as db, db.begin():
        db.get(User, 1).status = "disabled"
    assert gateway.still_authorized(engine, cfg, browser)
    assert gateway.still_authorized(engine, cfg, grant)
    assert legacy(engine, cfg, grant)
    with Session(engine) as db, db.begin():
        db.get(User, 2).status = "disabled"
    assert not gateway.still_authorized(engine, cfg, browser)
    assert gateway.still_authorized(engine, cfg, grant)
    with Session(engine) as db, db.begin():
        db.get(User, 2).status = "active"
        db.delete(db.get(LoginSession, browser.session_digest))
    assert not gateway.still_authorized(engine, cfg, browser)
    cfg.oidc_issuer = "foreign"
    assert not gateway.still_authorized(engine, cfg, grant)


def test_fresh_reads_after_concurrent_commit_and_fail_closed(grant_store):
    engine, cfg, grant = grant_store
    with ThreadPoolExecutor(max_workers=5) as pool:
        assert all(pool.map(lambda _: gateway.still_authorized(engine, cfg, grant), range(15)))
        def revoke():
            with Session(engine) as db, db.begin():
                db.get(ProviderModel, grant.asr_binding.id).version += 1
        pool.submit(revoke).result()
        assert not any(pool.map(lambda _: gateway.still_authorized(engine, cfg, grant), range(15)))
    # DB failure must propagate to the existing monitor authorization_error
    # branch, never use a remembered successful result.
    from sqlalchemy.exc import OperationalError
    with patch.object(gateway, "Session", side_effect=OperationalError("fixture", {}, Exception())):
        with pytest.raises(OperationalError):
            gateway.still_authorized(engine, cfg, grant)


def test_large_directory_monitor_benchmark(grant_store):
    engine, cfg, grant = grant_store
    samples = {"full": [], "light": []}
    for _ in range(5):
        for name, check in (("full", legacy), ("light", gateway.still_authorized)):
            start = perf_counter()
            assert check(engine, cfg, grant)
            samples[name].append((perf_counter()-start)*1000)
    print("synthetic 3050-voice authorization ms:", {k: round(median(v), 2) for k,v in samples.items()})
    # No timing pass/fail threshold; the deterministic no-directory/no-decrypt
    # assertion is the regression gate and timings are diagnostic only.


@pytest.mark.parametrize("preset,base,model", [
    ("volcengine", "https://openspeech.bytedance.com", SEED3),
    ("volcengine", "https://openspeech.bytedance.com", "seed-icl-2.0"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3-tts-flash-realtime"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-audio-3.1-tts-flash"),
    ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1", "cosyvoice-v3.5-flash"),
    ("minimax", "https://api.minimaxi.com/v1", "speech-2.8-turbo"),
    ("xfyun", "https://cn-huabei-1.xf-yun.com", "x5_clone"),
    ("xfyun", "https://cn-huabei-1.xf-yun.com", "x6_clone"),
    ("vllm", "http://fixture/v1", "fixture-tts"),
])
def test_all_tts_adapters_match_full_check(resolver_store, preset, base, model):
    engine, config = resolver_store
    cfg = config()
    mid, _ = add(engine, cfg, preset, base, model)
    model_app = SimpleNamespace(model="cascade", tts_model_id=mid)
    llm = api_binding.local_llm(cfg)
    proof = []
    with Session(engine) as db:
        binding = tts_catalog.resolve_tts(db, cfg, model_app, llm, observe_validation=proof.append)
        assert binding is not None and len(proof) == 1
    with patch.object(tts_catalog, "voice_directory", side_effect=AssertionError("directory rebuilt")):
        with Session(engine) as db:
            assert tts_catalog.recheck_tts(db, cfg, model_app, llm, binding, proof[0])
        with Session(engine) as db:
            assert not tts_catalog.recheck_tts(db, config("other"), model_app, llm, binding, proof[0])
    with Session(engine) as db, db.begin():
        db.get(ProviderModel, mid).version += 1
    with Session(engine) as db:
        assert not tts_catalog.recheck_tts(db, cfg, model_app, llm, binding, proof[0])
        assert tts_catalog.resolve_tts(db, cfg, model_app, llm) != binding


def test_batch_asr_and_llm_checks_keep_existing_semantics(resolver_store):
    engine, config = resolver_store
    cfg = config()
    mid, pid = add(engine, cfg, "vllm", "http://fixture/v1", "fixture-batch", kind="asr")
    with Session(engine) as db, db.begin():
        db.add(ProviderModel(id="fixture-llm", provider_id=pid, model_id="fixture-llm",
                             kind="llm", alias="fixture-llm"))
    model_app = SimpleNamespace(model="cascade", provider_model_id="fixture-llm",
                                asr_model_id=mid, tts_model_id=None)
    proof = []
    with Session(engine) as db:
        llm = api_binding.resolve(db, cfg, model_app)
        binding = asr_binding.resolve_asr(db, cfg, model_app, llm, observe_validation=proof.append)
        assert llm and binding and proof[0].key_digest is None
    with patch.object(asr_binding, "decrypt", side_effect=AssertionError("batch decrypt")):
        with Session(engine) as db:
            assert api_binding.resolve(db, cfg, model_app) == llm
            assert asr_binding.recheck_asr(db, cfg, model_app, llm, binding, proof[0])
    with Session(engine) as db, db.begin():
        db.get(ProviderModel, "fixture-llm").version += 1
    with Session(engine) as db:
        assert api_binding.resolve(db, cfg, model_app) != llm


def test_valid_key_file_change_falls_back_to_full_validation(grant_store):
    engine, cfg, grant = grant_store
    path = provider_credentials._path(cfg.provider_key_dir, cfg.oidc_issuer)
    path.write_bytes(path.read_bytes() + b"\n")
    assert legacy(engine, cfg, grant)
    with patch.object(asr_binding, "decrypt", wraps=asr_binding.decrypt) as a, \
         patch.object(tts_catalog, "decrypt", wraps=tts_catalog.decrypt) as t:
        assert gateway.still_authorized(engine, cfg, grant)
        assert a.call_count == t.call_count == 1
