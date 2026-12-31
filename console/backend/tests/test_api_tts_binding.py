import asyncio
import base64
from io import BytesIO
import json
from contextlib import ExitStack
import re
import socket
import ssl
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock
import wave

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app.api_route_proof import TTS_ACK_FIELD, TTS_ROUTE_FIELD, TTS_WIRE_PARAMETERS
from app.config import Settings
from app.main import create_app
from app.models import Application, ProviderModel, ProviderVoice
from app.protocol import LLM_ACK_FIELD
from app.provider_credentials import encrypt, model_identity
from app.tts_catalog import upstream_env
from omniduplex_native.api_tts_routes import TTS_INFO, TTS_PARAMETERS, tts_route_for_update
from tests.test_access import change, profile, setup, signin, legacy_app
from tests.test_managed_api_routes import SIGNING, settings, TTS_TOKEN

APP_ROOT = "/api/me/apps"
PROVIDER_ROOT = "/api/admin/providers"


def test_private_resolver_http_timing_only_after_authorized_lookup():
    from app.api_llm_resolver import resolver_router
    service = FastAPI()
    engine = create_engine("sqlite://")
    cfg = SimpleNamespace(cascade_managed_upstream="fixture")
    token = "fixture-test"
    samples = []
    def tts_lookup(db, cfg, descriptor, *, timings):
        samples.append(descriptor)
        timings["resolver_config_ms"] = 5
        return {"env": {}, "voices": ["fixture"]}
    def llm_lookup(db, cfg, descriptor):
        return {"model": "fixture"}
    service.include_router(resolver_router(cfg, engine, path="/tts", lookup_config=tts_lookup,
                                           token=token, tts_timing=True))
    service.include_router(resolver_router(cfg, engine, path="/llm", lookup_config=llm_lookup,
                                           token=token))
    try:
        with TestClient(service) as client:
            denied = client.post("/tts", json={"model": "fixture"})
            assert denied.status_code == 401
            assert "X-OD-Resolver-Encode-Ms" not in denied.headers
            assert not samples
            auth = {"Authorization": "Bearer " + token}
            result = client.post("/tts", json={"model": "fixture"}, headers=auth)
            assert result.is_success
            assert result.headers["Cache-Control"] == "no-store"
            assert result.json()["timings"]["resolver_config_ms"] == 5
            for field in ("resolver_queue_ms", "resolver_lookup_ms",
                          "resolver_server_input_ms", "resolver_server_return_ms"):
                assert type(result.json()["timings"][field]) is int
                assert result.json()["timings"][field] >= 0
            for field in ("X-OD-Resolver-Encode-Ms", "X-OD-Resolver-Handler-Ms"):
                assert int(result.headers[field]) >= 0
            other = client.post("/llm", json={"model": "fixture"}, headers=auth)
            assert other.json() == {"descriptor": {"model": "fixture"}, "config": {"model": "fixture"}}
            for phase in ("Queue", "Lookup", "Input", "Return", "Encode", "Handler"):
                assert other.headers["X-OD-Resolver-"+phase+"-Ms"].isdigit()
    finally:
        engine.dispose()


def test_tts_presets_are_visible_before_setup_and_seeded_without_overwriting_existing_models(setup):
    cfg = settings(setup, "ws://localhost:8030/v1/realtime")
    admin, member = signin(cfg, "owner"), signin(cfg, "member")
    assert change(admin, profile(member), "approve").is_success
    catalog = admin.get(PROVIDER_ROOT).json()
    assert not catalog["providers"]
    assert {"x5_clone", "x6_clone"} == set(catalog["tts_presets"]["xfyun"])
    preview = PROVIDER_ROOT + "/tts-presets/minimax/voices"
    model_id = "speech-2.8-turbo"
    official = admin.get(preview, params={"model_id": model_id}).json()
    assert len(official) == catalog["tts_presets"]["minimax"][model_id]["official_voices"] > 0
    assert all(voice["preset"] for voice in official)
    assert member.get(preview, params={"model_id": model_id}).status_code == 403
    assert admin.get(preview, params={"model_id": "wrong-model"}).status_code == 404
    assert not member.get(APP_ROOT + "/available-api-tts-models").json()

    created = admin.post(PROVIDER_ROOT, json={"name": "MiniMax", "base_url": "https://api.minimaxi.com/v1",
                                            "api_key": "fixture-key"})
    assert created.status_code == 201, created.text
    provider = created.json()
    models = {m["model_id"]: m for m in provider["models"]}
    assert set(models) == set(catalog["tts_presets"]["minimax"])
    row = models[model_id]
    path = f'{PROVIDER_ROOT}/{provider["id"]}/models/{row["id"]}'
    clone = {"id": "cloned-voice", "name": "客服"}
    added = admin.post(path + "/voices", json={"voices": [clone]})
    assert added.is_success, added.text
    updated = admin.patch(path, json={"kind": "tts", "model_id": model_id, "alias": "Existing alias",
                                      "version": row["version"] + 1, "enabled": False})
    assert updated.is_success, updated.text
    assert admin.delete(path, params={"version": updated.json()["version"]}).status_code == 409

    # Recreate the directory shape of an installation with a pre-existing model and clone voice.
    engine = create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            for other in set(models) - {model_id}:
                db.delete(db.get(ProviderModel, models[other]["id"]))
        for _ in range(2):
            with TestClient(create_app(cfg)):
                snapshot = admin.get(PROVIDER_ROOT).json()["providers"][0]["models"]
                current = {model["model_id"]: model for model in snapshot}
                assert set(current) == set(models)
                assert current[model_id] == updated.json()
            if _ == 0:
                first = current
            else:
                assert current == first
    finally:
        engine.dispose()
    assert any(v["id"] == clone["id"] and v["name"] == clone["name"] and not v["preset"]
               for v in admin.get(path + "/voices").json())


def test_volcengine_legacy_auth_uses_console_credentials(monkeypatch):
    monkeypatch.setattr("app.tts_catalog.decrypt", lambda *_: '{"app_id":"legacy-app","key":"legacy-key"}')
    cfg = SimpleNamespace(provider_key_dir=None)
    provider = SimpleNamespace(preset_id="volcengine", connection_ref=None, base_url="https://openspeech.bytedance.com",
                               credential_ciphertext="stored", issuer="issuer", id="provider")
    model = SimpleNamespace(model_id="seed-icl-2.0", credential_ciphertext=None)
    selected = SimpleNamespace(default_voice="zh_female_vv_uranus_bigtts")
    config = upstream_env(cfg, model, provider, selected)
    assert config["OMNI_TTS_API_APP_ID"] == "legacy-app"
    assert config["OMNI_TTS_API_KEY"] == "legacy-key"


@pytest.mark.parametrize(("provider", "url", "key"), [
    ("MiniMax", "https://api.minimaxi.com/v1", "fixture-key"),
    ("火山引擎", "https://openspeech.bytedance.com", '{"app_id":"fixture-app","key":"fixture-key"}'),
])
def test_hosted_tts_catalog_rejects_custom_model_ids(setup, provider, url, key):
    admin = signin(setup, "owner")
    added = admin.post(PROVIDER_ROOT, json={"name": provider, "base_url": url, "api_key": key})
    assert added.status_code == 201, added.text
    saved = added.json()
    assert saved["models"]
    if provider == "火山引擎":
        assert saved["credential_mode"] == "app_access"
        assert saved["api_key_preview"] is None
    path = f'{PROVIDER_ROOT}/{saved["id"]}/models'
    rejected = admin.post(path, json={"model_id": "custom-id", "kind": "tts"})
    assert rejected.status_code == 422
    assert rejected.json() == {"detail": "unsupported_tts_model"}


def test_retired_openai_tts_preserves_legacy_data_and_denies_routes(setup):
    cfg = settings(setup, "ws://localhost:8030/v1/realtime")
    admin, member = signin(cfg, "owner"), signin(cfg, "member")
    assert change(admin, profile(member), "approve").is_success
    assert "openai" not in admin.get(PROVIDER_ROOT).json()["tts_presets"]
    added = admin.post(PROVIDER_ROOT, json={"name": "OpenAI",
                       "base_url": "https://api.openai.com/v1", "api_key": "fixture-key"})
    assert added.status_code == 201
    saved = added.json()
    assert not saved["models"]
    path = f'{PROVIDER_ROOT}/{saved["id"]}/models'
    for mid in ("gpt-4o-mini-tts", "tts-1", "tts-1-hd"):
        rejected = admin.post(path, json={"model_id": mid, "kind": "tts"})
        assert rejected.status_code == 422
        assert rejected.json() == {"detail": "unsupported_tts_model"}
    app = member.post(APP_ROOT, json={"name":"Historical HTTP TTS", "model":"cascade"}).json()
    legacy = "pm_legacy_http"
    engine = create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.add(ProviderModel(id=legacy, provider_id=saved["id"], model_id="tts-1",
                                 alias="legacy", kind="tts"))
            db.flush()
            db.add(ProviderVoice(model_id=legacy, voice_id="alloy", name="Legacy voice"))
            db.get(Application, app["id"]).tts_model_id = legacy
        assert all(m["id"] != legacy for m in member.get(APP_ROOT + "/available-api-tts-models",
                       params={"app_id":app["id"]}).json())
        assert admin.get(path + "/" + legacy + "/voices").status_code == 404
        assert member.post("/v1/realtime/tickets", json={"app_id":app["id"]}).json() == {
            "detail":"api_tts_model_unavailable"}
        result = member.patch(APP_ROOT+"/"+app["id"]+"/configuration",
                              json={"version":app["version"],"tts_model_id":None,"tts_parameters":{},"defaults":{}})
        assert result.is_success, result.text
        with Session(engine) as db:
            assert db.get(ProviderModel, legacy) is not None
            assert db.get(ProviderVoice, (legacy, "alloy")) is not None
            assert db.get(Application, app["id"]).tts_model_id is None
    finally:
        engine.dispose()



@pytest.mark.parametrize("model_id", ["x5_clone", "x6_clone"])
def test_xfyun_voice_preview_validates_credentials_and_returns_wav(setup, monkeypatch, model_id):
    admin = signin(setup, "owner")
    spec = {"name": "讯飞开放平台", "base_url": "https://cn-huabei-1.xf-yun.com"}
    bad_key = "fixture-api-key-only"
    result = admin.post(PROVIDER_ROOT, json={**spec, "api_key": bad_key})
    assert result.status_code == 422
    assert result.json() == {"detail": "invalid_xfyun_credentials"}
    key = '{"app_id":"fixture-app","key":"fixture-key","secret":"fixture-secret"}'
    created = admin.post(PROVIDER_ROOT, json={**spec, "api_key": key})
    assert created.status_code == 201, created.text
    provider = created.json()
    model = next(item for item in provider["models"] if item["model_id"] == model_id)
    path = f'{PROVIDER_ROOT}/{provider["id"]}/models/{model["id"]}'
    edit = {"kind": "tts", "model_id": model_id, "version": model["version"]}
    result = admin.patch(path, json={**edit, "api_key": '{"app_id":"app","key":"key","secret":1}'})
    assert result.status_code == 422
    assert result.json() == {"detail": "invalid_xfyun_credentials"}
    result = admin.post(path + "/voices", json={"voices": [{"id": "fixture-voice", "name": "试听"}]})
    assert result.is_success, result.text

    # Simulate a malformed model override saved before credential validation.
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            row = db.get(ProviderModel, model["id"])
            row.credential_ciphertext = encrypt(setup.provider_key_dir, setup.oidc_issuer,
                                                model_identity(provider["id"], row.id), bad_key)
    finally:
        engine.dispose()

    pcm = b"\x01\x00\x02\x00"

    async def connect(*args, **kwargs):
        finished = asyncio.Event()

        async def send(raw):
            frame = json.loads(raw)
            assert frame["header"]["app_id"] == "fixture-app"
            assert frame["header"]["res_id"] == "fixture-voice"
            if "parameter" in frame:
                assert frame["parameter"]["tts"]["vcn"] == model_id
            if frame["header"]["status"] == 2:
                finished.set()

        async def recv():
            await finished.wait()
            return json.dumps({"header": {"code": 0, "sid": "fixture", "status": 2},
                               "payload": {"audio": {"audio": base64.b64encode(pcm).decode()}}})

        return SimpleNamespace(send=send, recv=recv, close=AsyncMock())

    dial = AsyncMock(side_effect=connect)
    monkeypatch.setattr("omniduplex_native.api_tts.connect", dial)
    url = path + "/voices/preview"
    payload = {"voice": "fixture-voice"}
    failed = admin.post(url, json=payload)
    assert failed.status_code == 409
    assert failed.json() == {"detail": "invalid_xfyun_credentials"}
    dial.assert_not_called()

    cleared = admin.patch(path, json={**edit, "version": model["version"] + 1, "api_key": ""})
    assert cleared.is_success, cleared.text
    preview = admin.post(url, json=payload)
    assert preview.status_code == 200, preview.text
    assert preview.headers["content-type"] == "audio/wav"
    dial.assert_awaited_once()
    with wave.open(BytesIO(preview.content)) as wav:
        assert (wav.getnchannels(), wav.getsampwidth(), wav.getframerate()) == (1, 2, 24000)
        assert wav.readframes(wav.getnframes()) == pcm


@pytest.mark.parametrize("shared", [False, True])
def test_tts_voice_catalog_and_managed_gateway(setup, shared, monkeypatch):
    monkeypatch.setenv("OD_API_TTS_ENABLED", "false")
    submitted = []

    def head(ws):
        for raw in ws:
            request = json.loads(raw)
            extra = request["session"]["extra_body"]
            # Verify the real signed boundary before simulating the Head ACK.
            assert TTS_PARAMETERS not in extra
            runtime = (tts_route_for_update(extra[TTS_ROUTE_FIELD], extra[TTS_WIRE_PARAMETERS], {}, SIGNING)
                       if TTS_ROUTE_FIELD in extra else {})
            route = runtime.get(TTS_INFO)
            submitted.append((route, runtime.get(TTS_PARAMETERS)))
            snapshot = {LLM_ACK_FIELD: "local", "extra_body": extra}
            if route:
                snapshot[TTS_ACK_FIELD] = route["route"]
            ws.send(json.dumps({"type": "session.updated", "session": snapshot}))

    with ExitStack() as stack:
        server = stack.enter_context(serve(head, "127.0.0.1", 0))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(server.shutdown)
        upstream = f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime"
        cfg = settings(setup, upstream)
        config = cfg.model_dump()
        if shared:
            config.update(shared_cascade=True, cascade_upstream=upstream)
        cfg = Settings(_env_file=None, **config)
        admin, member = signin(cfg, "owner"), signin(cfg, "member")
        assert change(admin, profile(member), "approve").is_success
        p = admin.post(PROVIDER_ROOT, json={"name":"千问","base_url":"https://dashscope.aliyuncs.com/compatible-mode/v1",
                                            "api_key":"fixture-tts-key"}).json()
        path = PROVIDER_ROOT + "/" + p["id"] + "/models"
        created = admin.post(path, json={"kind":"tts","model_id":"qwen-audio-3.1-tts-flash"})
        assert created.status_code == 201, created.text
        mid = created.json()["id"]
        voices = path + "/" + mid + "/voices"
        assert member.get(voices).status_code == 403
        assert any(row["preset"] for row in admin.get(voices).json())
        custom = {"id":"account-guest","name":"访客音色"}
        assert admin.post(voices, json={"voices":[custom,{"id":"account-test","name":"测试"}]}).is_success
        assert admin.post(voices, json={"voices":[custom]}).status_code == 409
        available = member.get(APP_ROOT+"/available-api-tts-models").json()
        by_id = {m["id"]: m for m in available}
        assert mid in by_id and "cosyvoice-v3.5-flash" not in {m["model_id"] for m in available}
        assert any(v["id"] == custom["id"] and not v["preset"] for v in by_id[mid]["voices"])
        app = legacy_app(cfg, member, {"name":"讲话","model":"cascade"}).json()
        url = APP_ROOT+"/"+app["id"]
        settings_payload = {"version":app["version"], "tts_model_id":mid,
            "tts_parameters":{"voice":custom["id"], "volume":0, "instructions":""}, "defaults":{"allow_override":False}}
        invalid = member.patch(url+"/configuration", json={**settings_payload,"tts_parameters":{"volume":101}})
        assert invalid.status_code == 422, invalid.text
        result = member.patch(url+"/configuration", json=settings_payload)
        assert result.is_success, result.text
        assert result.json()["provider_model_id"] is None
        assert result.json()["tts_parameters"] == settings_payload["tts_parameters"]
        reference = admin.get(PROVIDER_ROOT + "/referenced-apps/" + app["id"])
        assert reference.json()["tts_model"] == "千问 / qwen-audio-3.1-tts-flash"
        assert admin.post(voices+"/delete", json={"ids":[custom["id"],"account-test"]}).status_code == 409
        assert admin.post(voices+"/delete", json={"ids":["account-test"]}).is_success

        proxy = stack.enter_context(TestClient(create_app(cfg)))
        key = member.post(url+"/keys",json={"name":"sdk"}).json()["secret"]
        with proxy.websocket_connect("/v1/realtime", headers={"Authorization":"Bearer "+key}) as socket:
            socket.send_json({"type":"session.update","session":{"extra_body":{"tts_parameters":{"volume":65}}}})
            reply = socket.receive_json()
            assert all(field not in json.dumps(reply) for field in
                       (TTS_ACK_FIELD, TTS_ROUTE_FIELD, TTS_WIRE_PARAMETERS))
        route, values = submitted[0]
        assert values == settings_payload["tts_parameters"]
        resolver = "/internal/omniduplex/api-tts/resolve"
        assert proxy.post(resolver, json=route).status_code == 401
        resolved = proxy.post(resolver, json=route, headers={"Authorization":"Bearer " + TTS_TOKEN})
        assert resolved.is_success, resolved.text
        assert resolved.json()["config"]["env"]["OMNI_TTS_API_KEY"] == "fixture-tts-key"
        assert custom["id"] in resolved.json()["config"]["voices"]
        timings = resolved.json()["timings"]
        assert set(timings) == {"resolver_queue_ms", "resolver_available_ms", "resolver_choice_ms",
                                "resolver_config_ms", "resolver_lookup_ms",
                                "resolver_server_input_ms", "resolver_server_return_ms"}
        assert all(type(v) is int and v >= 0 for v in timings.values())
        assert int(resolved.headers["X-OD-Resolver-Encode-Ms"]) >= 0
        assert int(resolved.headers["X-OD-Resolver-Handler-Ms"]) >= int(resolved.headers["X-OD-Resolver-Encode-Ms"])
        assert "account-test" not in resolved.json()["config"]["voices"]

        if shared:
            local = member.patch(url + "/configuration", json={"version": result.json()["version"],
                                                                 "defaults": settings_payload["defaults"],
                                                                 "tts_model_id": None})
            assert local.is_success, local.text
            with proxy.websocket_connect("/v1/realtime", headers={"Authorization": "Bearer " + key}) as socket:
                socket.send_json({"type": "session.update", "session": {"extra_body": {}}})
                assert socket.receive_json()["type"] == "session.updated"
            assert submitted[-1] == (None, None)


@pytest.mark.parametrize(("preset", "name", "base_url", "model_id", "expected_models"), [
    ("minimax", "MiniMax", "https://api.minimax.io/v1", "speech-2.8-hd",
     {"speech-2.8-hd", "speech-2.8-turbo"}),
    ("qwen", "千问", "https://ws-test.cn-beijing.maas.aliyuncs.com/compatible-mode/v1", "qwen-audio-3.1-tts-flash",
     {"qwen-audio-3.1-tts-flash", "cosyvoice-v3.5-flash", "cosyvoice-v3.5-plus", "qwen3-tts-flash-realtime"}),
])
def test_remote_tts_voice_refresh(setup, monkeypatch, caplog, preset, name, base_url, model_id, expected_models):
    import httpx

    cfg = settings(setup, "ws://localhost:8030/v1/realtime")
    admin, member = signin(cfg, "owner"), signin(cfg, "member")
    assert change(admin, profile(member), "approve").is_success
    # Before configuration all platforms are previewable. A saved Alibaba
    # Cloud workspace cannot use Qianwen AI Platform credentials or endpoints.
    preview = expected_models | ({"qwen-audio-4-tts"} if preset == "qwen" else set())
    assert set(admin.get(PROVIDER_ROOT).json()["tts_presets"][preset]) == preview
    spec = {"name": name, "base_url": base_url, "api_key": "fixture-key"}
    created = admin.post(PROVIDER_ROOT, json=spec)
    assert created.is_success, created.text
    provider = created.json()
    assert {row["model_id"] for row in provider["models"]} == expected_models
    legacy = "speech-2.6-turbo" if preset == "minimax" else "qwen-audio-3.0-tts-flash"
    app = member.post(APP_ROOT, json={"name": "现有应用", "model": "cascade"}).json()
    engine = create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.add(ProviderModel(id="pm_legacy", provider_id=provider["id"], model_id=legacy, alias=legacy, kind="tts"))
            db.flush()
            db.get(Application, app["id"]).tts_model_id = "pm_legacy"
    finally:
        engine.dispose()
    assert {row["model_id"] for row in admin.get(PROVIDER_ROOT).json()["providers"][0]["models"]} == expected_models
    choices_url = APP_ROOT + "/available-api-tts-models"
    assert legacy not in {row["model_id"] for row in member.get(choices_url).json()}
    assert legacy in {row["model_id"] for row in member.get(choices_url, params={"app_id": app["id"]}).json()}
    model = next(row for row in provider["models"] if row["model_id"] == model_id)
    provider_path = f'{PROVIDER_ROOT}/{provider["id"]}'
    path = f'{provider_path}/models/{model["id"]}/voices'
    assert admin.post(path, json={"voices": [{"id": "local-test", "name": "手工音色"}]}).is_success
    assert member.post(path + "/refresh").status_code == 403

    requests = []
    failure = False

    def upstream(req):
        assert req.headers["authorization"] == "Bearer fixture-key"
        data = json.loads(req.content)
        requests.append(data)
        if preset == "minimax":
            assert str(req.url) == "https://api.minimax.io/v1/get_voice"
            if data["voice_type"] == "system":
                second = data["cursor"] == "system-next"
                return httpx.Response(200, json={"base_resp": {"status_code": 0}, "has_more": not second,
                    **({} if second else {"next_cursor": "system-next"}), "system_voice": [{
                        "voice_id": "system-extra" if second else "female-shaonv", "voice_name": "官方音色"}]})
            assert data["voice_type"] == "voice_cloning"
            second = data["cursor"] == "clone-next"
            if failure and second:
                return httpx.Response(200, json={"base_resp": {"status_code": 1004}})
            voice_id = "must-not-cache" if failure else ("clone-extra" if second else "clone-test")
            return httpx.Response(200, json={"base_resp": {"status_code": 0}, "has_more": not second,
                **({} if second else {"next_cursor": "clone-next"}),
                "voice_cloning": [{"voice_id": voice_id}]})

        origin = base_url.removesuffix("/compatible-mode/v1")
        assert str(req.url) == origin + "/api/v1/services/audio/tts/customization"
        assert data == {"model": "voice-enrollment",
                        "input": {"action": "list_voice", "page_index": 0, "page_size": 10}}
        if failure:
            return httpx.Response(503)
        return httpx.Response(200, json={"output": {"voice_list": [
            {"voice_id": "clone-test", "target_model": model_id, "status": "OK"},
            {"voice_id": model_id + "-vd-demo-001", "status": "OK"},
            {"voice_id": model_id + "-clone-legacy", "status": "OK"},
            {"voice_id": "wrong-model", "target_model": "cosyvoice-v3.5-plus", "status": "OK"},
            {"voice_id": "pending", "target_model": model_id, "status": "DEPLOYING"},
        ]}})

    monkeypatch.setattr("app.tts_voice_sync.httpx", SimpleNamespace(
        AsyncClient=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(upstream), **kw)))
    refreshed = admin.post(path + "/refresh")
    assert refreshed.is_success, refreshed.text
    assert "minimax_voice_sync_failed" not in caplog.text
    voices = {v["id"]: v for v in refreshed.json()}
    assert voices["clone-test"]["source"] == ("clone" if preset == "minimax" else "account")
    assert voices["local-test"]["name"] == "手工音色"
    if preset == "minimax":
        assert requests == [{"voice_type": kind, "page_size": 100, "cursor": cursor} for kind, cursor in (
            ("system", ""), ("system", "system-next"), ("voice_cloning", ""), ("voice_cloning", "clone-next"),
        )]
        assert voices["female-shaonv"]["source"] == voices["system-extra"]["source"] == "system"
        assert voices["clone-extra"]["source"] == "clone"
        assert "male-qn-qingse" not in voices
    else:
        assert voices[model_id + "-vd-demo-001"]["source"] == "account"
        assert voices[model_id + "-clone-legacy"]["source"] == "account"
        assert voices["longanhuan_v3.1"]["preset"]
        assert not {"pending", "wrong-model"} & voices.keys()
    available = member.get(APP_ROOT + "/available-api-tts-models").json()
    assert "clone-test" in {voice["id"] for row in available if row["id"] == model["id"] for voice in row["voices"]}
    failure = True
    failed = admin.post(path + "/refresh")
    assert failed.status_code == 502 and failed.json() == {"detail": "voice_sync_failed"}
    events = [row for row in caplog.records if row.name == "app.tts_voice_sync"]
    if preset == "minimax":
        assert len(events) == 1
        assert "phase=voice_cloning reason=provider_status upstream_http_status=200 provider_status_code=1004" in events[0].getMessage()
    else:
        assert not events
    assert admin.get(path).json() == refreshed.json()

    changed = admin.patch(provider_path, json={**spec, "api_key": "different-key", "version": provider["version"]})
    assert changed.is_success, changed.text
    assert "clone-test" not in {voice["id"] for voice in admin.get(path).json()}


def test_minimax_voice_refresh_diagnostics_do_not_leak_untrusted_values(setup, monkeypatch, caplog):
    import httpx
    from app.provider_credentials import CredentialError

    sentinel = "SYNTHETIC-DO-NOT-LOG-879d2"
    admin = signin(settings(setup, "ws://localhost:8030/v1/realtime"), "owner")
    created = admin.post(PROVIDER_ROOT, json={"name": "MiniMax", "base_url": "https://api.minimax.io/v1",
                                             "api_key": sentinel}).json()
    model = next(row for row in created["models"] if row["model_id"] == "speech-2.8-hd")
    path = f'{PROVIDER_ROOT}/{created["id"]}/models/{model["id"]}/voices/refresh'
    failure = ""
    sent = []

    def upstream(req):
        data = json.loads(req.content)
        sent.append(data["voice_type"])
        assert req.headers["authorization"] == "Bearer " + sentinel
        headers = {"Set-Cookie": "vendor=" + sentinel}
        if failure == "auth":
            return httpx.Response(403, headers=headers, content=sentinel)
        if failure == "timeout":
            raise httpx.ReadTimeout(sentinel, request=req)
        if failure == "network":
            raise httpx.ConnectError(sentinel, request=req)
        if failure == "tls":
            raise httpx.ConnectError(sentinel, request=req) from ssl.SSLError(sentinel)
        if failure == "dns":
            raise httpx.ConnectError(sentinel, request=req) from socket.gaierror(sentinel)
        if failure == "json":
            return httpx.Response(200, headers=headers, content=sentinel)
        if failure in ("fake-code", "bool-code", "oversized-code"):
            code = {"fake-code": sentinel, "bool-code": True, "oversized-code": 2**400}[failure]
            return httpx.Response(200, headers=headers, json={"base_resp": {"status_code": code, "status_msg": sentinel}})
        if failure == "bad-schema":
            # A broken canonical field must not be masked by a valid compatibility field.
            return httpx.Response(200, headers=headers, json={"base_resp": {"status_code": 0},
                "system_voice": sentinel, "system": [{"voice_id": "fixture-legacy"}]})
        if failure == "bad-cursor":
            return httpx.Response(200, headers=headers, json={"base_resp": {"status_code": 0},
                "system_voice": [{"voice_id": sentinel, "voice_name": sentinel}], "has_more": True, "next_cursor": {"detail": sentinel}})
        return httpx.Response(200, headers=headers, json={"base_resp": {"status_code": 0},
            "system": [{"voice_id": "fixture-system", "voice_name": sentinel}], "voice_cloning": []})

    monkeypatch.setattr("app.tts_voice_sync.httpx", SimpleNamespace(
        AsyncClient=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(upstream), **kw)))

    def expect_log(phase, reason, status="-", code="-"):
        rows = [row for row in caplog.records if row.name == "app.tts_voice_sync"]
        assert len(rows) == 1
        assert rows[0].exc_info is None and rows[0].stack_info is None
        assert re.fullmatch(f"minimax_voice_sync_failed phase={phase} reason={reason} "
                            f"upstream_http_status={status} provider_status_code={code} elapsed_ms=[0-9]+",
                            rows[0].getMessage())
        assert sentinel not in caplog.text
        assert "api.minimax.io" not in rows[0].getMessage()

    for failure, reason, status, code in (
        ("auth", "http_status", 403, "-"), ("timeout", "request_timeout", "-", "-"),
        ("network", "network", "-", "-"), ("tls", "tls", "-", "-"), ("dns", "dns", "-", "-"),
        ("json", "invalid_json", 200, "-"), ("fake-code", "invalid_schema", 200, "-"),
        ("bool-code", "invalid_schema", 200, "-"), ("oversized-code", "invalid_schema", 200, "-"),
        ("bad-schema", "invalid_schema", 200, 0), ("bad-cursor", "invalid_schema", 200, 0),
    ):
        caplog.clear()
        sent.clear()
        result = admin.post(path, headers={"x-fixture-unused": sentinel})
        assert result.status_code == 502 and result.json() == {"detail": "voice_sync_failed"}
        assert sent == ["system"]
        expect_log("system", reason, status, code)

    def unavailable(*_):
        raise CredentialError(sentinel)

    caplog.clear()
    sent.clear()
    with monkeypatch.context() as preflight:
        preflight.setattr("app.tts_admin.tts_api_key", unavailable)
        result = admin.post(path)
        assert result.status_code == 409 and result.json() == {"detail": "voice_sync_unconfigured"}
        assert not sent
        expect_log("configuration", "credential_unavailable")

    caplog.clear()
    sent.clear()
    failure = ""
    legacy = admin.post(path)   # Responses with only the legacy "system" key remain supported.
    assert legacy.is_success
    assert any(v["id"] == "fixture-system" and v["source"] == "system" for v in legacy.json())
    assert sent == ["system", "voice_cloning"]
    assert "minimax_voice_sync_failed" not in caplog.text

    async def stall_on_clone(req):
        response = upstream(req)
        if sent[-1] == "voice_cloning":
            await asyncio.sleep(10)
        return response

    caplog.clear()
    sent.clear()
    with monkeypatch.context() as deadline:
        deadline.setattr("app.tts_admin.asyncio", SimpleNamespace(timeout=lambda _: asyncio.timeout(0.05)))
        deadline.setattr("app.tts_voice_sync.httpx", SimpleNamespace(
            AsyncClient=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(stall_on_clone), **kw)))
        result = admin.post(path)
        assert result.status_code == 502 and result.json() == {"detail": "voice_sync_failed"}
        assert sent == ["system", "voice_cloning"]
        expect_log("voice_cloning", "deadline_exceeded")


def test_seed3_existing_key_catalog_scope_preview_and_retirement(setup, monkeypatch):
    import httpx
    cfg = settings(setup, "ws://localhost:8030/v1/realtime")
    admin, member = signin(cfg,"owner"), signin(cfg,"member")
    assert change(admin, profile(member), "approve").is_success
    catalog = admin.get(PROVIDER_ROOT).json()["tts_presets"]["volcengine"]
    assert set(catalog) == {"doubao-seed-tts-3.0","seed-icl-2.0"}
    assert catalog["doubao-seed-tts-3.0"]["official_voices"] == 69
    provider = admin.post(PROVIDER_ROOT, json={"name":"火山引擎","base_url":"https://openspeech.bytedance.com",
                                                "api_key":"fixture-key"}).json()
    p = f'{PROVIDER_ROOT}/{provider["id"]}'
    rows = {m["model_id"]:m for m in provider["models"]}
    path = p + '/models/' + rows["doubao-seed-tts-3.0"]["id"] + '/voices'
    icl_path = p + '/models/' + rows["seed-icl-2.0"]["id"] + '/voices'
    assert admin.post(p + "/models",json={"kind":"tts","model_id":"seed-tts-2.0"}).status_code == 422
    # Existing installations retain bundled presets and manual IDs, but do not
    # export a speech key as directory authorization.
    assert admin.post(path+"/refresh").status_code == 409
    assert len(admin.get(path).json()) == 69
    assert not admin.get(icl_path).json()
    catalog_config = {"project":"fixture-project","access_key_id":"fixture-ak","secret_access_key":"fixture-sk.!:@#%"}
    saved = admin.patch(p,json={"name":"火山引擎","base_url":provider["base_url"],"version":provider["version"],
                                "voice_catalog":catalog_config})
    assert saved.is_success, saved.text
    assert saved.json()["voice_catalog_project"] == "fixture-project"
    # Reject invalid SK without leaking its value or replacing the saved key.
    invalid = admin.patch(p, json={"name":"火山引擎","base_url":provider["base_url"],
        "version":saved.json()["version"],"voice_catalog":{**catalog_config,
        "secret_access_key":"invalid fixture private value"}})
    assert invalid.status_code == 422
    assert invalid.json() == {"detail":"invalid_provider_request"}
    assert "invalid fixture private value" not in invalid.text
    assert "fixture-ak" not in saved.text and "fixture-sk.!:@#%" not in saved.text
    from app.models import ModelProvider
    from app.provider_credentials import decrypt
    engine = create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db:
            actual_provider = db.get(ModelProvider, provider["id"])
            assert actual_provider.voice_catalog_ciphertext != actual_provider.credential_ciphertext
            assert "fixture-sk.!:@#%" not in actual_provider.voice_catalog_ciphertext
            assert decrypt(cfg.provider_key_dir, actual_provider.issuer, actual_provider.id,
                           actual_provider.credential_ciphertext) == "fixture-key"
            assert json.loads(decrypt(cfg.provider_key_dir, actual_provider.issuer, "voice-catalog:"+actual_provider.id,
                                      actual_provider.voice_catalog_ciphertext)) == {
                "ak":"fixture-ak","sk":"fixture-sk.!:@#%","project":"fixture-project"}
    finally:
        engine.dispose()
    assert member.patch(p,json={"name":"火山引擎","base_url":provider["base_url"],"version":saved.json()["version"],
                                "voice_catalog":catalog_config}).status_code == 403
    provider = saved.json()
    failure = False
    system_mode = "old_only"
    clone_invalid = False
    calls = []
    def upstream(req):
        nonlocal failure
        data = json.loads(req.content)
        calls.append((req.url.host,data))
        if req.url.host == "open.volcengineapi.com":
            assert "fixture-ak/" in req.headers["Authorization"]
            assert "fixture-sk.!:@#%" not in str(req.headers)
            assert "X-Api-Key" not in req.headers
            if failure:
                return httpx.Response(403)
            if req.url.params["Action"] == "ListSpeakers":
                assert data["ResourceIDs"] == []
                if system_mode == "large":
                    assert data["Limit"] == 30
                    page = data["Page"]
                    rows = [{"ResourceID":"seed-tts-3.0" if i == 1502 else "volc.seedtts3.default" if i < 3000 else "seed-tts-2.0",
                             "VoiceType":f"fixture_{1499 if i in (1500,1501,1502) else i}","Name":f"Fixture {i}"}
                            for i in range((page-1)*30,min(page*30,3050))]
                    return httpx.Response(200,json={"ResponseMetadata":{},"Result":{"Total":3050,"Speakers":rows}})
                rows = [{"VoiceType":"old-system","Name":"旧","ResourceID":"seed-tts-2.0"}]
                if system_mode == "mixed":
                    rows.append({"VoiceType":"multi_female_tuanzi_v3_uranus_bigtts","Name":"团子 3.0","ResourceID":"volc.seedtts3.default"})
                return httpx.Response(200,json={"ResponseMetadata":{},"Result":{"Total":len(rows),"Speakers":rows}})
            assert data["ProjectName"] == "fixture-project"
            state = data["State"]
            seed3 = {"ModelType":5,"ResourceID":"volc.seedtts3.default","SupportedModels":[{"Model":"doubao-seed-tts-3.0"}]}
            icl2 = {"ModelType":5,"ResourceID":"seed-icl-2.0","SupportedModels":[{"Model":"seed-tts-2.0-standard"}]}
            rows = [{"SpeakerID":"S_clone","Alias":"复刻","State":state,"ModelTypeDetails":[seed3,icl2]},
                    {"SpeakerID":"S_old","State":state,"ModelTypeDetails":[icl2]}] if state == "Success" else []
            # Actual user's success payload in page mode omits NextToken.
            return httpx.Response(200,json={"ResponseMetadata":{},"Result":{"Statuses":None if state == "Active" else rows,
                                  "PageNumber":1,"PageSize":100,"TotalCount":len(rows)+(1 if clone_invalid and state == "Active" else 0)}})
        assert req.url.host in {"voice.cn-beijing.volces.com","openspeech.bytedance.com"}
        assert req.headers["X-Api-Key"] == "fixture-key"
        assert "Authorization" not in req.headers
        vid = data["speaker_id"]
        return httpx.Response(200,json={"speaker_id":vid,"status":2,"speaker_status":[{"model_type":4 if vid=="S_old" and req.url.host=="voice.cn-beijing.volces.com" else 5}]})
    monkeypatch.setattr("app.tts_admin.httpx",SimpleNamespace(HTTPError=httpx.HTTPError,
        AsyncClient=lambda **kw:httpx.AsyncClient(transport=httpx.MockTransport(upstream),**kw)))
    assert member.post(path+"/refresh").status_code == 403
    assert not calls
    # The complete older public catalog must not gate compatible clone refresh.
    fallback = admin.post(path+"/refresh")
    assert fallback.is_success, fallback.text
    assert len(fallback.json()) == 70 and "S_clone" in {v["id"] for v in fallback.json()}
    assert "old-system" not in {v["id"] for v in fallback.json()}
    # Exercise the user's observed 3,050-row public catalog through the actual
    # save/read route, not just the page helper.
    system_mode = "large"
    large = admin.post(path+"/refresh")
    assert large.is_success, large.text
    actual_ids = {v["id"] for v in large.json()}
    assert actual_ids == {f"fixture_{i}" for i in range(3000) if i not in (1500,1501,1502)} | {"S_clone"}
    assert {v["id"] for v in admin.get(path).json()} == actual_ids
    system_mode = "mixed"
    result = admin.post(path+"/refresh")
    assert result.is_success, result.text
    by_id = {v["id"]:v for v in result.json()}
    assert by_id["S_clone"]["source"] == "clone"
    assert "S_old" not in by_id and len(by_id) == 2
    assert "old-system" not in by_id
    icl = admin.post(icl_path+"/refresh")
    assert icl.is_success, icl.text
    assert {v["id"] for v in icl.json()} == {"S_clone","S_old"}
    assert by_id["multi_female_tuanzi_v3_uranus_bigtts"]["name"] == "团子 3.0"
    system_mode = "old_only"
    fallback = admin.post(path+"/refresh")
    assert fallback.is_success and {v["id"] for v in fallback.json()} == set(by_id)
    # Invalid clone pages are real errors, never replace a previously valid directory.
    clone_invalid = True
    assert admin.post(path+"/refresh").status_code == 502
    assert {v["id"] for v in admin.get(path).json()} == set(by_id)
    clone_invalid = False
    failure = True
    assert admin.post(path+"/refresh").status_code == 502
    assert {v["id"] for v in admin.get(path).json()} == set(by_id)
    assert admin.post(path,json={"voices":[{"id":"S_old","name":"不可用于3.0"}]}).status_code == 422
    assert admin.post(path,json={"voices":[{"id":"S_manual","name":"手动验证"}]}).is_success
    # Only the model-scoped selected key and clone ID enter synthesis, not the catalog.
    actual = []
    class Socket:
        def __init__(self): self.events = []
        async def send(self, data): self.events.append(json.loads(data))
        async def recv(self):
            if not any(e["event"] == "text" for e in self.events):
                return '{"event":"ready","session_id":"mock"}'
            if not getattr(self,"audio_sent",False):
                self.audio_sent = True
                return '{"event":"audio","audio":"AQI="}'
            while not any(e["event"] == "close" for e in self.events):
                await asyncio.sleep(0)
            return '{"event":"final","is_final":true,"reason":"TTS_STREAM_FINAL_REASON_CLOSED"}'
        async def close(self): pass
    async def connect(url, **kwargs):
        sock = Socket()
        actual.append((url,kwargs,sock))
        return sock
    monkeypatch.setattr("omniduplex_native.api_tts.connect",connect)
    preview = admin.post(path+"/preview",json={"voice":"S_clone"})
    assert preview.is_success, preview.text
    assert actual[0][0] == "wss://voice.cn-beijing.volces.com/api/v3/text-to-speech/S_clone/streaming-input"
    assert actual[0][1]["additional_headers"]["X-Api-Key"] == "fixture-key"
    assert actual[0][2].events[0]["model_id"] == "doubao-seed-tts-3.0"
    with wave.open(BytesIO(preview.content)) as audio:
        assert audio.getframerate() == 24000 and audio.readframes(audio.getnframes()) == b"\x01\x02"
    # ICL2 uses the existing legacy binary WebSocket, not the 3.0 JSON path.
    import struct
    from websockets.protocol import State
    class BinarySocket:
        state = State.OPEN
        def __init__(self):
            self.events = []
            self.session_id = b""
            self.audio_sent = False
        async def send(self, packet):
            assert packet[:4] == b"\x11\x14\x10\x00"
            event = struct.unpack_from(">I",packet,4)[0]
            self.events.append(event)
            if event == 100:
                size = struct.unpack_from(">I",packet,8)[0]
                self.session_id = packet[12:12+size]
                offset = 12+size
                length = struct.unpack_from(">I",packet,offset)[0]
                params = json.loads(packet[offset+4:offset+4+length])
                assert params["req_params"]["speaker"] == "S_clone"
        def frame(self,event,payload=b"{}",audio=False):
            sid = self.session_id if event != 50 else b"connection-id"
            header = b"\x11\xb4\x00\x00" if audio else b"\x11\x94\x10\x00"
            return header + struct.pack(">II",event,len(sid)) + sid + struct.pack(">I",len(payload)) + payload
        async def recv(self):
            if 100 not in self.events:
                return self.frame(50)
            if not getattr(self,"started",False):
                self.started=True
                return self.frame(150)
            if not self.audio_sent:
                while 200 not in self.events:
                    await asyncio.sleep(0)
                self.audio_sent=True
                return self.frame(352,b"\x01\x02",audio=True)
            while 102 not in self.events:
                await asyncio.sleep(0)
            return self.frame(152)
        async def close(self):
            self.state = State.CLOSED
    async def connect_binary(url, **kwargs):
        assert url == "wss://openspeech.bytedance.com/api/v3/tts/bidirection"
        assert kwargs["additional_headers"]["X-Api-Resource-Id"] == "seed-icl-2.0"
        assert kwargs["additional_headers"]["X-Api-Key"] == "fixture-key"
        assert "Authorization" not in kwargs["additional_headers"]
        return BinarySocket()
    monkeypatch.setattr("omniduplex_native.api_tts.connect",connect_binary)
    icl_preview = admin.post(icl_path+"/preview",json={"voice":"S_clone"})
    assert icl_preview.is_success, icl_preview.text
    with wave.open(BytesIO(icl_preview.content)) as audio:
        assert audio.getframerate() == 24000 and audio.readframes(audio.getnframes()) == b"\x01\x02"
    # Unrelated edits preserve directory secrets; changing project explicitly
    # invalidates snapshots for both models, without sending AK/SK back.
    current = next(x for x in admin.get(PROVIDER_ROOT).json()["providers"] if x["id"]==provider["id"])
    retained = admin.patch(p,json={"name":"火山引擎","base_url":current["base_url"],"version":current["version"]})
    assert retained.is_success and retained.json()["voice_catalog_project"] == "fixture-project"
    assert "S_clone" in {v["id"] for v in admin.get(path).json()}
    changed = admin.patch(p,json={"name":"火山引擎","base_url":current["base_url"],"version":retained.json()["version"],
                                 "voice_catalog":{"project":"fixture-other"}})
    assert changed.is_success and changed.json()["voice_catalog_project"] == "fixture-other"
    assert "S_clone" not in {v["id"] for v in admin.get(path).json()}
    assert "S_clone" not in {v["id"] for v in admin.get(icl_path).json()}
    # Replacing the synthesis credential invalidates the old account snapshot.
    current = next(x for x in admin.get(PROVIDER_ROOT).json()["providers"] if x["id"]==provider["id"])
    assert admin.patch(p,json={"name":"火山引擎","base_url":current["base_url"],"version":current["version"],
                              "api_key":"replacement-key"}).is_success
    assert "S_clone" not in {v["id"] for v in admin.get(path).json()}

    current = next(x for x in admin.get(PROVIDER_ROOT).json()["providers"] if x["id"]==provider["id"])
    clear = admin.patch(p,json={"name":"火山引擎","base_url":current["base_url"],"version":current["version"],
                               "voice_catalog":None})
    assert clear.is_success and clear.json()["voice_catalog_project"] is None
    assert clear.json()["has_api_key"] is True
    assert admin.post(path+"/refresh").status_code == 409
    assert "S_manual" in {v["id"] for v in admin.get(path).json()}
