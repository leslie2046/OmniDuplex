import asyncio
import base64
from io import BytesIO
import json
from contextlib import ExitStack
from threading import Thread
from types import SimpleNamespace
from unittest.mock import AsyncMock
import wave

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app.api_route_proof import TTS_ACK_FIELD, TTS_ROUTE_FIELD
from app.config import Settings
from app.main import create_app
from app.models import ProviderModel
from app.protocol import LLM_ACK_FIELD
from app.provider_credentials import encrypt, model_identity
from app.tts_catalog import upstream_env
from tests.test_access import change, profile, setup, signin
from tests.test_managed_api_routes import descriptor, settings, TTS_TOKEN

APP_ROOT = "/api/me/apps"
PROVIDER_ROOT = "/api/admin/providers"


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
    model = SimpleNamespace(model_id="seed-tts-2.0", credential_ciphertext=None)
    selected = SimpleNamespace(default_voice="zh_female_vv_uranus_bigtts")
    config = upstream_env(cfg, model, provider, selected)
    assert config["OMNI_TTS_API_APP_ID"] == "legacy-app"
    assert config["OMNI_TTS_API_KEY"] == "legacy-key"


@pytest.mark.parametrize(("provider", "url", "key"), [
    ("MiniMax", "https://api.minimaxi.com/v1", "fixture-key"),
    ("OpenAI", "https://api.openai.com/v1", "fixture-key"),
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
            route = descriptor(extra[TTS_ROUTE_FIELD]) if TTS_ROUTE_FIELD in extra else None
            submitted.append((route, extra.get("tts_parameters")))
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
        app = member.post(APP_ROOT, json={"name":"讲话","model":"cascade"}).json()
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
            assert TTS_ACK_FIELD not in json.dumps(reply) and TTS_ROUTE_FIELD not in json.dumps(reply)
        route, values = submitted[0]
        assert values == settings_payload["tts_parameters"]
        resolver = "/internal/omniduplex/api-tts/resolve"
        assert proxy.post(resolver, json=route).status_code == 401
        resolved = proxy.post(resolver, json=route, headers={"Authorization":"Bearer " + TTS_TOKEN})
        assert resolved.is_success, resolved.text
        assert resolved.json()["config"]["env"]["OMNI_TTS_API_KEY"] == "fixture-tts-key"
        assert custom["id"] in resolved.json()["config"]["voices"]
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
