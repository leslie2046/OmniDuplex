import base64
import json
from contextlib import ExitStack
from threading import Thread

import pytest
from fastapi.testclient import TestClient
from fastapi import WebSocketDisconnect
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app.config import Settings
from app.main import create_app
from app.api_llm_resolver import PATH
from app.api_route_proof import ROUTE_FIELD
from app.models import Application, ModelProvider, ProviderModel
from app.protocol import LLM_ACK_FIELD, NATIVE_MODEL, to_native, to_public
from tests.test_access import setup, signin, change, profile, legacy_app
from tests.test_gateway import assert_closed

SIGNING = "fixture-route-signing-key-of-at-least-32-bytes"
TOKEN = "fixture_private_resolver_token_of_32_bytes"
ASR_TOKEN = "fixture_private_asr_resolver_token_32bytes"
TTS_TOKEN = "fixture_private_tts_resolver_token_32bytes"
SECRET = "fixture-upstream-key"
MODEL_SECRET = "fixture-model-specific-key"
AUTH = {"Authorization": "Bearer " + TOKEN}


def settings(setup, upstream):
    data = setup.model_dump()
    data.update(cascade_managed_upstream=upstream, cascade_route_secret=SIGNING,
                api_llm_resolve_token=TOKEN, api_asr_resolve_token=ASR_TOKEN,
                api_tts_resolve_token=TTS_TOKEN)
    return Settings(_env_file=None, **data)


@pytest.mark.parametrize("topology, expected", [
    ("none", []),
    ("local", [(None, [None], False)]),
    ("managed", [("local-llm", ["local-llm"], True)]),
    ("shared", [(None, [None, "local-llm"], True)]),
    ("split", [(None, [None], False), ("local-llm", ["local-llm"], True)]),
])
def test_app_llm_catalog_tracks_deployed_heads(setup, topology, expected):
    managed = "ws://localhost:8030/v1/realtime"
    default = "ws://localhost:8031/v1/realtime"
    data = (settings(setup, managed) if topology in {"managed", "shared", "split"} else setup).model_dump()
    if topology in {"local", "split", "shared"}:
        data.update(cascade_upstream=managed if topology == "shared" else default, shared_cascade=topology == "shared")
    cfg = Settings(_env_file=None, **data)
    client = signin(cfg, "owner")
    response = client.get("/api/me/apps/available-api-models")
    assert response.is_success, response.text
    choices = response.json()
    assert [(m["binding_id"], m["binding_ids"], m["default_for_api_speech"]) for m in choices] == expected
    assert len({m["id"] for m in choices}) == len({m["label"] for m in choices}) == len(expected)


def descriptor(token):
    encoded = token.removeprefix("odr1_").split(".")[0]
    value = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
    return {k: value[k] for k in ("route", "connection_ref", "model_id")}


def create_model(admin, slot, url, model, kind="llm"):
    root = "/api/admin/providers"
    response = admin.post(root, json={"name": slot, "base_url": url,
                                     "api_key": SECRET if slot == "deepseek" else ""})
    assert response.status_code == 201, response.text
    assert SECRET not in response.text
    p = response.json()
    assert p["configured"] and p["has_api_key"] == (slot == "deepseek")
    path = root + "/" + p["id"] + "/models"
    response = admin.post(path, json={"model_id": model, "kind": kind})
    assert response.is_success
    return path, response.json()


def test_edit_app_can_replace_llm_and_resets_its_parameter_overrides(setup):
    cfg = settings(setup, "ws://api-head:8090/v1/realtime")
    admin = signin(cfg, "owner")
    _, model = create_model(admin, "deepseek", "https://api.deepseek.com", "first")
    apps = "/api/me/apps"
    item = admin.post(apps, json={"name": "服务", "model": "cascade", "provider_model_id": "local-llm"}).json()
    path = f'{apps}/{item["id"]}'
    configured = admin.patch(path + "/configuration", json={"version": item["version"],
                            "defaults": {"temperature": 0.5, "history_turns": 10}})
    assert configured.is_success, configured.text
    edited = admin.patch(path, json={"name": item["name"], "model": "cascade", "enabled": True,
                                     "version": configured.json()["version"], "provider_model_id": model["id"]})
    assert edited.is_success, edited.text
    assert edited.json()["provider_model_id"] == model["id"]
    defaults = admin.get(path + "/defaults").json()["defaults"]
    assert defaults["temperature"] is None and defaults["history_turns"] == 10


def test_dynamic_route_requires_dedicated_head_and_separate_token(setup):
    cfg = settings(setup, "ws://api-head:8090/v1/realtime")
    for patch in ({"api_llm_resolve_token": ""}, {"api_llm_resolve_token": SIGNING},
                  {"api_asr_resolve_token": ""}, {"api_tts_resolve_token": ""},
                  {"api_tts_resolve_token": ASR_TOKEN},
                  {"cascade_route_secret": "short"}, {"cascade_upstream": cfg.cascade_managed_upstream},
                  {"cascade_managed_upstream": "ws://user:pass@api-head:8090/v1/realtime"}):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{**cfg.model_dump(), **patch})


def test_managed_application_keys_route_and_pin_versions(setup, monkeypatch, tmp_path):
    setup.provider_key_dir = str(tmp_path / "keys")
    monkeypatch.setattr("app.gateway.CHECK_INTERVAL", .1)
    observed = []

    def head(ws):
        for raw in ws:
            event = json.loads(raw)
            assert event["session"]["model"] == NATIVE_MODEL
            d = descriptor(event["session"]["extra_body"][ROUTE_FIELD])
            assert SECRET not in raw and TOKEN not in raw and MODEL_SECRET not in raw
            observed.append((d, event["session"]))
            event["session"][LLM_ACK_FIELD] = d["route"]
            ws.send(json.dumps({"type":"session.updated","session":event["session"]}))

    with ExitStack() as stack:
        server = stack.enter_context(serve(head, "127.0.0.1", 0))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(server.shutdown)
        cfg = settings(setup, f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime")
        admin = signin(cfg, "owner")
        member = signin(cfg, "member")
        assert change(admin, profile(member), "approve").is_success
        path, first = create_model(admin, "deepseek", "https://api.deepseek.com", "first")
        _, second = create_model(admin, "vllm", "http://router:8099/v1", "second")
        choices = member.get("/api/me/apps/available-api-models")
        assert {m["id"] for m in choices.json()} == {first["id"], second["id"], "local-llm"}
        assert SECRET not in choices.text and TOKEN not in choices.text
        assert SECRET not in admin.get("/api/admin/providers").text
        root = "/api/me/apps"
        apps = [legacy_app(cfg, member, {"name": m["model_id"], "model": "cascade",
                 "provider_model_id": m["id"]}).json() for m in (first, second)]
        response = member.patch(root+"/"+apps[0]["id"]+"/defaults", json={"version": apps[0]["version"],
            "defaults": {"temperature": .25, "top_p": .8, "max_tokens": 64, "allow_override": False}})
        assert response.is_success
        keys = [member.post(root+"/"+a["id"]+"/keys", json={"name":"sdk"}).json()["secret"] for a in apps]
        proxy = stack.enter_context(TestClient(create_app(cfg)))
        assert PATH not in proxy.get("/openapi.json").json()["paths"]
        assert proxy.post(PATH, json={}, headers={"Authorization":"Bearer "+keys[0]}).status_code == 401

        def check(ws, expected):
            # Neither connection nor session supplies a model.
            ws.send_json({"type":"session.update","session":{"temperature":1.0}})
            event = ws.receive_json()
            assert event["session"]["model"] == "cascade"
            assert ROUTE_FIELD not in json.dumps(event) and "odr1_" not in json.dumps(event)
            d, forwarded = observed[-1]
            assert d["model_id"] == expected and d["route"].startswith("odm_")
            return d, forwarded

        with proxy.websocket_connect("/v1/realtime", headers={"Authorization":"Bearer "+keys[0]}) as ws1:
            d1, forwarded = check(ws1, "first")
            assert forwarded["temperature"] == .25 and forwarded["max_tokens"] == 64
            assert forwarded["extra_body"]["top_p"] == .8
            assert proxy.post(PATH, json=d1).status_code == 401
            assert proxy.post(PATH, json=d1, headers={**AUTH, "Origin":"https://console.test"}).status_code == 401
            resolved = proxy.post(PATH, json=d1, headers=AUTH)
            assert resolved.is_success and resolved.headers["cache-control"] == "no-store"
            assert resolved.json()["config"] == {"provider":"deepseek", "model":"first",
                  "base_url":"https://api.deepseek.com","api_key":SECRET,"enable_thinking":None}
            assert proxy.post(PATH, json={**d1,"model_id":"second"}, headers=AUTH).status_code == 409
            assert proxy.post(PATH, json={**d1,"base_url":"http://arbitrary"}, headers=AUTH).status_code == 409
            assert proxy.post(PATH, content="x"*4097, headers=AUTH).status_code == 413
            with proxy.websocket_connect("/v1/realtime", headers={"Authorization":"Bearer "+keys[1]}) as ws2:
                d2, _ = check(ws2, "second")
                resolved = proxy.post(PATH, json=d2, headers=AUTH).json()["config"]
                assert resolved["provider"] == "vllm" and resolved["enable_thinking"] is None
                assert resolved["api_key"] == ""
                updated = admin.patch(path+"/"+first["id"], json={"version":first["version"],
                    "model_id":"first","alias":"First","kind":"llm","enabled":True,"api_key":MODEL_SECRET})
                assert updated.is_success and MODEL_SECRET not in updated.text
                assert_closed(ws1)
                assert proxy.post(PATH, json=d1, headers=AUTH).status_code == 409
                check(ws2, "second")
                with proxy.websocket_connect("/v1/realtime", headers={"Authorization":"Bearer "+keys[0]}) as rotated:
                    d3, _ = check(rotated, "first")
                    assert d3 != d1
                    resolved = proxy.post(PATH, json=d3, headers=AUTH)
                    assert resolved.is_success and resolved.json()["config"]["api_key"] == MODEL_SECRET
                    disabled = admin.patch(path+"/"+first["id"], json={"version":updated.json()["version"],
                        "model_id":"first","alias":"First","kind":"llm","enabled":False})
                    assert disabled.is_success
                    assert_closed(rotated)
                    assert proxy.post(PATH, json=d3, headers=AUTH).status_code == 409
                check(ws2, "second")
        with pytest.raises(WebSocketDisconnect):
            with proxy.websocket_connect("/v1/realtime", headers={"Authorization":"Bearer "+keys[0]}):
                pytest.fail("Disabled model accepted")


def test_legacy_provider_reconfiguration_preserves_application_binding(setup):
    cfg = settings(setup, "ws://api-head:8090/v1/realtime")
    admin = signin(cfg, "owner")
    apps = "/api/me/apps"
    app = admin.post(apps, json={"name": "Legacy app", "model": "cascade"}).json()
    provider_id, model_id = "pv_legacy_vllm", "pm_legacy_vllm"
    base_url = "http://router.internal/v1"
    engine = create_engine(cfg.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.add(ModelProvider(id=provider_id, issuer=cfg.oidc_issuer, preset_id="vllm",
                                 name="vLLM", base_url=base_url, connection_ref="internal"))
            db.flush()
            db.add(ProviderModel(id=model_id, provider_id=provider_id, model_id="first",
                                 alias="First", kind="llm"))
            db.flush()
            db.get(Application, app["id"]).provider_model_id = model_id
    finally:
        engine.dispose()

    ticket = {"app_id": app["id"]}
    assert admin.post("/v1/realtime/tickets", json=ticket).json()["detail"] == "api_model_unavailable"
    assert model_id not in {m["id"] for m in admin.get(apps + "/available-api-models").json()}
    response = admin.patch("/api/admin/providers/" + provider_id, json={
        "name": "vLLM", "base_url": base_url, "version": 1, "api_key": SECRET,
    })
    assert response.is_success, response.text
    provider = response.json()
    assert provider["configured"] and provider["connection_ref"] is None
    assert provider["models"][0]["id"] == model_id
    assert provider["models"][0]["credential_source"] == "provider"
    assert model_id in {m["id"] for m in admin.get(apps + "/available-api-models").json()}
    assert admin.post("/v1/realtime/tickets", json=ticket).status_code == 204


def test_reject_and_redact_public_route_proof():
    with pytest.raises(ValueError, match="unsupported_options"):
        to_native(json.dumps({"type": "session.update", "session": {"model": "cascade",
            "extra_body": {ROUTE_FIELD: "fake-proof"}}}), "cascade")
    token = "odr1_abc." + "a" * 64
    result = to_public(json.dumps({"type": "error", "error": {"message": "invalid " + token}}), "cascade")
    assert token not in result


def test_application_thinking_override_save_clear_and_signed_route(setup, monkeypatch):
    async def fixture_catalog(*args):
        return {"deepseek-flash": "llm"}
    monkeypatch.setattr("app.providers.discover_models", fixture_catalog)
    observed = []
    def head(ws):
        for raw in ws:
            event = json.loads(raw)
            token = event["session"]["extra_body"][ROUTE_FIELD]
            encoded = token.removeprefix("odr1_").split(".")[0]
            claim = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
            observed.append(claim)
            event["session"][LLM_ACK_FIELD] = claim["route"]
            ws.send(json.dumps({"type": "session.updated", "session": event["session"]}))
    with ExitStack() as stack:
        server = stack.enter_context(serve(head, "127.0.0.1", 0))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(server.shutdown)
        cfg = settings(setup, f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime")
        admin = signin(cfg, "owner")
        _, model = create_model(admin, "deepseek", "https://api.deepseek.com", "deepseek-flash")
        root = "/api/me/apps"
        created = admin.post(root, json={"name":"thinking", "model":"cascade", "provider_model_id":model["id"]})
        assert created.is_success, created.text
        app = created.json()
        path = root + "/" + app["id"]
        def save(version, values):
            return admin.patch(path+"/configuration", json={"version":version, "defaults":{"llm_thinking_parameters":values}})
        assert save(app["version"], {"enable_thinking": 1}).status_code == 422
        assert save(app["version"], {"enable_thinking":False,"reasoning_effort":"high"}).status_code == 422
        configured = save(app["version"], {"enable_thinking":True, "reasoning_effort":"high"})
        assert configured.is_success, configured.text
        key = admin.post(path+"/keys", json={"name":"sdk"}).json()["secret"]
        proxy = stack.enter_context(TestClient(create_app(cfg)))
        for values in ({"enable_thinking":True,"reasoning_effort":"high"}, {"enable_thinking":False}, {}):
            if values != {"enable_thinking":True,"reasoning_effort":"high"}:
                configured = save(configured.json()["version"], values)
                assert configured.is_success, configured.text
            with proxy.websocket_connect("/v1/realtime",headers={"Authorization":"Bearer "+key}) as ws:
                ws.send_json({"type":"session.update","session":{}})
                event=ws.receive_json()
                assert event["type"]=="session.updated", event
                assert ROUTE_FIELD not in json.dumps(event)
                assert observed[-1].get("llm_thinking_parameters", {})==values
