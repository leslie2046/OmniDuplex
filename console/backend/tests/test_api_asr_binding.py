import json
from contextlib import ExitStack
from threading import Thread

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from pydantic import ValidationError
from websockets.sync.server import serve

from app.api_asr_resolver import PATH as ASR_PATH
from app.api_llm_resolver import PATH as LLM_PATH
from app.api_route_proof import ASR_ACK_FIELD, ASR_ROUTE_FIELD, ROUTE_FIELD
from app.protocol import LLM_ACK_FIELD
from app.config import Settings
from app.main import create_app
from tests.test_access import change, profile, setup, signin, legacy_app
from tests.test_gateway import assert_closed
from tests.test_managed_api_routes import descriptor, settings, ASR_TOKEN, SIGNING, TOKEN, AUTH

ASR_KEY = "fixture-asr-model-api-key"
PROVIDER_KEY = "fixture-provider-key"
ROTATED = "fixture-asr-model-key-rotated"
ASR_AUTH = {"Authorization": "Bearer " + ASR_TOKEN}
PROVIDERS = "/api/admin/providers"
APPS = "/api/me/apps"
SESSION = {"type": "session.update", "session": {}}
AUDIO = {"type": "input_audio_buffer.append", "audio": "AAAAAA=="}


def asr_settings(setup, upstream):
    cfg = settings(setup, upstream)
    return Settings(_env_file=None, **{**cfg.model_dump(), "shared_cascade": True, "cascade_upstream": upstream})


def test_asr_requires_managed_upstream_and_separate_token(setup):
    cfg = asr_settings(setup, "ws://api-head:8090/v1/realtime")
    for fields in ({"api_asr_resolve_token": TOKEN}, {"api_asr_resolve_token": SIGNING},
                   {"api_asr_resolve_token": ""}, {"cascade_managed_upstream": None}):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **{**cfg.model_dump(), **fields})


def test_managed_asr_binding_ack_rotation_and_scope(setup, monkeypatch):
    monkeypatch.setattr("app.gateway.CHECK_INTERVAL", .1)
    monkeypatch.setenv("OD_API_ASR_ENABLED", "false")
    received = []
    # Simulates an old Head or a Head which acknowledged the wrong route.
    ack_mode = ["correct"]

    def head(ws):
        remote_bound = False
        for raw in ws:
            event = json.loads(raw)
            received.append(event)
            if event["type"] == "session.update":
                session = event["session"]
                extra = session["extra_body"]
                session[LLM_ACK_FIELD] = descriptor(extra[ROUTE_FIELD])["route"] if ROUTE_FIELD in extra else "local"
                remote_bound = ASR_ROUTE_FIELD in extra
                if ASR_ROUTE_FIELD in extra and ack_mode[0] != "missing":
                    session[ASR_ACK_FIELD] = (descriptor(extra[ASR_ROUTE_FIELD])["route"]
                                               if ack_mode[0] == "correct" else "oda_" + "0"*60)
                ws.send(json.dumps({"type": "session.updated", "session": session}))
            else:
                if remote_bound:
                    for status, duration in (("unknown",None),("failed",50)):
                        ws.send(json.dumps({"type":"duplex.omniduplex.api_asr.observed","event":{
                            "type":"omniduplex.api_asr.observed","attempt_id":"a"*32,
                            "input_item_id":"item_private","status":status,"total_ms":duration}}))
                ws.send(json.dumps({"type": "input_audio_buffer.committed"}))

    with ExitStack() as stack:
        server = stack.enter_context(serve(head, "127.0.0.1", 0))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(server.shutdown)
        cfg = asr_settings(setup, f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime")
        admin, member = signin(cfg, "owner"), signin(cfg, "member")
        assert change(admin, profile(member), "approve").is_success
        response = admin.post(PROVIDERS, json={"name":"vllm", "base_url":"http://router:8099/v1",
                                               "api_key":PROVIDER_KEY})
        assert response.is_success, response.text
        p = response.json()
        models = PROVIDERS + "/" + p["id"] + "/models"
        def add(name, kind, **extra):
            result = admin.post(models, json={"model_id":name,"kind":kind,**extra})
            assert result.is_success, result.text
            return result.json()
        llm = add("chat-model","llm")
        asr = add("audio-model","asr",api_key=ASR_KEY)
        inherited = add("audio-inherited","asr")
        ds = admin.post(PROVIDERS,json={"name":"DeepSeek","base_url":"https://api.deepseek.com",
                                       "api_key":"fixture-deepseek"}).json()
        unsupported = admin.post(PROVIDERS+"/"+ds["id"]+"/models",
                                 json={"model_id":"unsupported","kind":"asr"}).json()
        assert {x["id"] for x in member.get(APPS+"/available-api-asr-models").json()} == {asr["id"],inherited["id"]}
        assert {x["id"] for x in member.get(APPS+"/available-api-models").json()} == {llm["id"], "local-llm"}
        spec = {"name":"remote","model":"cascade","provider_model_id":llm["id"],"asr_model_id":asr["id"]}
        for wrong in ({"model":"aura","provider_model_id":None}, {"asr_model_id":llm["id"]},
                      {"asr_model_id":unsupported["id"]}):
            assert member.post(APPS,json={**spec,**wrong}).status_code == 422
        for selected in (None, asr["id"]):
            local = member.post(APPS, json={**spec, "name": "local-" + str(bool(selected)),
                                "provider_model_id": "local-llm", "asr_model_id": selected})
            assert local.is_success, local.text
            assert local.json()["provider_model_id"] == "local-llm"
            assert local.json()["asr_model_id"] == selected
            local_path = APPS+"/"+local.json()["id"]
            defaults = member.get(local_path+"/defaults").json()
            # Both the local and standard API ASR routes qualify for the new
            # default. Switching to AURA requires explicitly changing it.
            assert defaults["defaults"]["overlap_policy"] == "semantic_interrupt"
            requested = {"name": local.json()["name"], "version": defaults["version"],
                         "model": "aura", "enabled": True}
            rejected = member.patch(local_path, json=requested)
            assert rejected.status_code == 422
            assert rejected.json()["detail"] == "semantic_interrupt_route_unsupported"
            saved = member.patch(local_path+"/configuration", json={"version": defaults["version"],
                                  "defaults":{"overlap_policy":"barge_in_on_speech"}})
            assert saved.is_success, saved.text
            requested["version"] = member.get(local_path+"/defaults").json()["version"]
            changed = member.patch(local_path, json=requested)
            assert changed.is_success, changed.text
            assert changed.json()["asr_model_id"] is None
        split = member.post(APPS,json={**spec, "name": "local LLM remote ASR", "provider_model_id": None})
        assert split.is_success, split.text
        assert split.json()["provider_model_id"] is None and split.json()["asr_model_id"] == asr["id"]
        assert member.delete(APPS+"/"+split.json()["id"]+"?version=1").is_success
        response = legacy_app(cfg, member, spec)
        assert response.is_success,response.text
        app = response.json()
        assert app["asr_model_id"] == asr["id"]
        app_path = APPS + "/" + app["id"]
        # Old clients omit the new field; preserve it on an ordinary edit.
        result = member.patch(app_path,json={"name":"remote","model":"cascade","enabled":True,
                                             "version":app["version"],"provider_model_id":llm["id"]})
        assert result.is_success and result.json()["asr_model_id"] == asr["id"]
        app = result.json()
        local = legacy_app(cfg, member, {"name":"local-asr","model":"cascade",
                                       "provider_model_id":llm["id"]}).json()
        remote_key = member.post(app_path+"/keys",json={"name":"sdk"}).json()["secret"]
        local_key = member.post(APPS+"/"+local["id"]+"/keys",json={"name":"sdk"}).json()["secret"]
        catalog = next(x for x in admin.get(PROVIDERS).json()["providers"] if x["id"] == p["id"])
        assert catalog["app_count"] == 2
        assert {m["id"]:m["app_count"] for m in catalog["models"] if m["kind"] in {"llm", "asr"}} == {
            llm["id"]:2, asr["id"]:1, inherited["id"]:0}
        model_path = models+"/"+asr["id"]
        assert admin.delete(model_path,params={"version":asr["version"]}).status_code == 409
        assert admin.patch(model_path,json={"version":asr["version"],"model_id":"audio-model",
                                          "kind":"llm","api_key":ASR_KEY}).status_code == 409
        proxy = stack.enter_context(TestClient(create_app(cfg)))
        assert ASR_PATH not in proxy.get("/openapi.json").json()["paths"]
        sdk = {"Authorization":"Bearer "+remote_key}
        local_sdk = {"Authorization":"Bearer "+local_key}

        def check(ws, remote):
            ws.send_json(SESSION)
            event = ws.receive_json()
            assert event["type"] == "session.updated"
            public = json.dumps(event)
            for private in (ASR_ROUTE_FIELD, ASR_ACK_FIELD, ROUTE_FIELD,"odr1_",ASR_KEY,PROVIDER_KEY,ASR_TOKEN):
                assert private not in public
            extra = received[-1]["session"]["extra_body"]
            assert ROUTE_FIELD in extra and (ASR_ROUTE_FIELD in extra) == remote
            return descriptor(extra[ROUTE_FIELD]), descriptor(extra[ASR_ROUTE_FIELD]) if remote else None

        def reject(code):
            with proxy.websocket_connect("/v1/realtime",headers=sdk) as ws:
                ws.send_json(SESSION)
                with pytest.raises(WebSocketDisconnect) as closed:
                    ws.receive_json()
                assert closed.value.code == code

        for mode in ("missing","wrong"):
            ack_mode[0] = mode
            reject(1011)
        ack_mode[0] = "correct"
        with proxy.websocket_connect("/v1/realtime",headers=sdk) as ws:
            ws.send_json(AUDIO)
            assert_closed(ws)
        with proxy.websocket_connect("/v1/realtime",headers=sdk) as ws:
            ws.send_json({"type":"session.update","session":{"extra_body":{ASR_ROUTE_FIELD:"forged"}}})
            assert_closed(ws)
        with proxy.websocket_connect("/v1/realtime",headers=sdk) as remote:
            llm_route, asr_route = check(remote,True)
            assert asr_route["route"].startswith("oda_") and asr_route["model_id"] == "audio-model"
            assert proxy.post(ASR_PATH,json=asr_route,headers=sdk).status_code == 401
            assert proxy.post(ASR_PATH,json=asr_route,headers=AUTH).status_code == 401
            assert proxy.post(LLM_PATH,json=asr_route,headers=AUTH).status_code == 409
            assert proxy.post(ASR_PATH,json=llm_route,headers=ASR_AUTH).status_code == 409
            assert proxy.post(ASR_PATH,json=asr_route,headers={**ASR_AUTH,"Origin":cfg.origin}).status_code == 401
            resolved = proxy.post(ASR_PATH,json=asr_route,headers=ASR_AUTH)
            assert resolved.is_success and resolved.headers["cache-control"] == "no-store"
            assert resolved.json()["config"] == {"provider":"vllm","base_url":"http://router:8099/v1",
                                                   "model":"audio-model","api_key":ASR_KEY}
            remote.send_json(AUDIO)
            assert remote.receive_json()["type"] == "input_audio_buffer.committed"
            with proxy.websocket_connect("/v1/realtime",headers=local_sdk) as local_ws:
                check(local_ws,False)
                update = {"version":asr["version"],"model_id":"audio-model","kind":"asr","api_key":ROTATED}
                response = admin.patch(model_path,json=update)
                assert response.is_success,response.text
                asr = response.json()
                assert ROTATED not in response.text
                assert_closed(remote)
                assert proxy.post(ASR_PATH,json=asr_route,headers=ASR_AUTH).status_code == 409
                check(local_ws,False)
                with proxy.websocket_connect("/v1/realtime",headers=sdk) as fresh:
                    same_llm, new_route = check(fresh,True)
                    assert same_llm == llm_route and new_route != asr_route
                    assert proxy.post(ASR_PATH,json=new_route,headers=ASR_AUTH).json()["config"]["api_key"] == ROTATED
                    response = admin.patch(model_path,json={**update,"version":asr["version"],"enabled":False})
                    assert response.is_success
                    asr = response.json()
                    assert_closed(fresh)
                check(local_ws,False)
        usage = admin.get(PROVIDERS+"/"+p["id"]+"/asr-usage")
        assert usage.is_success, usage.text
        assert usage.json()["failed_requests"] == 1
        assert usage.json()["observed_requests"] == 1
        assert member.post("/v1/realtime/tickets",json={"app_id":app["id"]}).status_code == 409
        with pytest.raises(WebSocketDisconnect):
            with proxy.websocket_connect("/v1/realtime",headers=sdk):
                pytest.fail("Disabled ASR was silently bypassed")
        # Explicit unbinding is permitted even if the former ASR is disabled.
        response = member.patch(app_path,json={**spec,"asr_model_id":None,"enabled":True,
                                              "version":app["version"]})
        assert response.is_success,response.text
        assert response.json()["asr_model_id"] is None
        with proxy.websocket_connect("/v1/realtime",headers=sdk) as ws:
            check(ws,False)
        assert admin.delete(model_path,params={"version":asr["version"]}).status_code == 204
