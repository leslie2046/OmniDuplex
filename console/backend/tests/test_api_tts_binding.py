import json
from contextlib import ExitStack
from threading import Thread
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from websockets.sync.server import serve

from app.api_route_proof import TTS_ACK_FIELD, TTS_ROUTE_FIELD
from app.config import Settings
from app.main import create_app
from app.protocol import LLM_ACK_FIELD
from app.tts_catalog import upstream_env
from tests.test_access import change, profile, setup, signin
from tests.test_managed_api_routes import descriptor, settings

TOKEN = "fixture_private_tts_resolver_token_32bytes"
APP_ROOT = "/api/me/apps"
PROVIDER_ROOT = "/api/admin/providers"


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


@pytest.mark.parametrize("shared", [False, True])
def test_tts_voice_catalog_and_managed_gateway(setup, shared):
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
        config = {**cfg.model_dump(), "api_tts_enabled": True, "api_tts_resolve_token": TOKEN}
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
        assert [m["id"] for m in available] == [mid]
        assert any(v["id"] == custom["id"] and not v["preset"] for v in available[0]["voices"])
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
        resolved = proxy.post(resolver, json=route, headers={"Authorization":"Bearer "+TOKEN})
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
