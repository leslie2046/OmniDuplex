import json
import base64
import hashlib
import hmac
from pydantic import SecretStr
from contextlib import ExitStack
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app.config import CascadeApiRoute, ProviderConnection, Settings
from app.main import create_app
from app.models import ModelProvider, RealtimeSession
from app.protocol import NATIVE_MODEL, to_native, to_public
from app.api_route_proof import ROUTE_FIELD, DOMAIN

SIGNING_KEY = 'test-only-shared-worker-key-32-bytes-minimum'
from tests.test_access import change, profile, setup, signin
from tests.test_gateway import assert_closed


@pytest.mark.parametrize('shared', [False, True])
def test_api_cascade_model_binding_routes_and_revocation(setup, monkeypatch, shared):
    monkeypatch.setattr("app.gateway.CHECK_INTERVAL", .1)
    setup.provider_connections = {"internal": ProviderConnection(
        base_url="http://provider.internal/v1", api_key="fixture-secret")}
    seen = []

    setup.cascade_api_route_secret = SecretStr(SIGNING_KEY if shared else "")

    def worker(name):
        def handle(ws):
            selected = None
            assert parse_qs(urlsplit(ws.request.path).query) == {
                "model":[NATIVE_MODEL],"duplex":["1"],"autostart":["0"]}
            assert "authorization" not in ws.request.headers and "cookie" not in ws.request.headers
            for raw in ws:
                event = json.loads(raw)
                assert event["session"]["model"] == NATIVE_MODEL
                assert "provider_model_id" not in event["session"]
                if shared:
                    token = event["session"]["extra_body"][ROUTE_FIELD]
                    encoded, signature = token.removeprefix("odr1_").split(".")
                    assert hmac.compare_digest(signature, hmac.new(SIGNING_KEY.encode(),
                        DOMAIN+encoded.encode(), hashlib.sha256).hexdigest())
                    route = json.loads(base64.urlsafe_b64decode(encoded+"="*(-len(encoded)%4)))
                    chosen = route["model_id"]
                    assert route["route"] == chosen and route["connection_ref"] == "internal"
                else:
                    chosen = name
                if selected is None:
                    selected = chosen
                    seen.append(chosen)
                assert selected == chosen
                # Simulate native echo, including the internal proof, which must be removed.
                ws.send(json.dumps({"type":"session.updated","session":event["session"],
                                    "deployment":selected}))
        return handle

    with ExitStack() as stack:
        for name in ("first","second"):
            if not shared or name == "first":
                server = stack.enter_context(serve(worker(name),"127.0.0.1",0))
                thread = Thread(target=server.serve_forever,daemon=True)
                thread.start()
                stack.callback(thread.join,3)
                stack.callback(server.shutdown)
            setup.cascade_api_routes[name] = CascadeApiRoute(connection_ref="internal",model_id=name,
                upstream=f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime",
                worker_route=name if shared else None)
        # Validate the same settings object as production startup, not only mutated fixtures.
        setup = Settings(_env_file=None,**setup.model_dump())
        admin = signin(setup,"owner")
        member = signin(setup,"member")
        assert change(admin,profile(member),"approve").is_success
        providers = "/api/admin/providers"
        # Existing static routes are a legacy deployment path, not a public
        # provider-creation API. Seed the row that survives migration 0030.
        engine = create_engine(setup.database_url.get_secret_value())
        try:
            with Session(engine) as db, db.begin():
                db.add(ModelProvider(id="pv_legacy_vllm", issuer=setup.oidc_issuer,
                    name="vLLM", preset_id="vllm", base_url="http://provider.internal/v1",
                    connection_ref="internal", enabled=True))
        finally:
            engine.dispose()
        models = providers+"/pv_legacy_vllm/models"
        assert admin.post(models, json={"model_id":"first","kind":"llm","api_key":"fixture-override"}).status_code == 409
        assert admin.post(models, json={"model_id":"first","kind":"llm","enable_thinking":True}).status_code == 422
        a = admin.post(models,json={"model_id":"first","alias":"First","kind":"llm"}).json()
        b = admin.post(models,json={"model_id":"second","alias":"Second","kind":"llm"}).json()
        missing = admin.post(models,json={"model_id":"missing","kind":"llm"}).json()
        asr = admin.post(models,json={"model_id":"first","alias":"ASR","kind":"asr"}).json()
        choices = member.get("/api/me/apps/available-api-models")
        assert choices.is_success
        assert {r["id"] for r in choices.json()} == {a["id"],b["id"]}
        assert "fixture-secret" not in choices.text and "internal/v1" not in choices.text
        assert member.get(providers).status_code == 403
        root = "/api/me/apps"
        for invalid in (missing["id"],asr["id"],"unknown"):
            assert member.post(root,json={"name":"invalid","model":"cascade-api",
                                           "provider_model_id":invalid}).status_code == 422
        assert member.post(root,json={"name":"invalid","model":"cascade-local",
                                     "provider_model_id":a["id"]}).status_code == 422
        apps = [member.post(root,json={"name":m["alias"],"model":"cascade-api",
                                      "provider_model_id":m["id"]}).json() for m in (a,b)]
        # A different user may rebind the application. Restore its original route for the proxy checks.
        version = apps[0]["version"]
        for target in (b, a):
            edited = admin.patch(root+"/"+apps[0]["id"],json={"name":apps[0]["name"],"model":"cascade-api",
                "enabled":True,"version":version,"provider_model_id":target["id"]})
            assert edited.status_code == 200, edited.text
            assert edited.json()["provider_model_id"] == target["id"]
            version = edited.json()["version"]
        headers = [{"authorization":"Bearer "+member.post(root+"/"+app["id"]+"/keys",
                    json={"name":"sdk"}).json()["secret"]} for app in apps]
        proxy = stack.enter_context(TestClient(create_app(setup)))
        url = "/v1/realtime?model=cascade-api"
        def check(ws,name):
            ws.send_json({"type":"session.update","session":{"model":"cascade-api"}})
            event = ws.receive_json()
            assert event["session"]["model"] == "cascade-api" and event["deployment"] == name
            assert ROUTE_FIELD not in json.dumps(event) and "odr1_" not in json.dumps(event)
        with proxy.websocket_connect(url,headers=headers[0]) as first:
            check(first,"first")
            with proxy.websocket_connect(url,headers=headers[1]) as second:
                check(second,"second")
                updated = admin.patch(models+"/"+a["id"],json={"version":a["version"],"model_id":"first",
                    "alias":"First","kind":"llm","enabled":False})
                assert updated.is_success
                assert_closed(first)
                check(second,"second")
        assert seen == ["first","second"]
        with pytest.raises(WebSocketDisconnect), proxy.websocket_connect(url,headers=headers[0]):
            pytest.fail("Disabled model reached upstream")
        assert member.post("/v1/realtime/tickets",json={"app_id":apps[0]["id"]}).status_code == 409
        engine = create_engine(setup.database_url.get_secret_value())
        try:
            with Session(engine) as db:
                records = db.scalars(select(RealtimeSession).order_by(RealtimeSession.started_at)).all()
                assert [r.llm_model for r in records] == ["first","second"]
        finally:
            engine.dispose()


def test_api_routes_require_server_slots(setup):
    data = setup.model_dump()
    data["cascade_api_routes"] = {"invalid":{"connection_ref":"missing","model_id":"x",
                                             "upstream":"ws://localhost:9000/v1/realtime"}}
    with pytest.raises(ValidationError):
        Settings(_env_file=None,**data)
    with pytest.raises(ValidationError):
        CascadeApiRoute(connection_ref="internal",model_id="x",upstream="ws://u:p@localhost/v1/realtime")


def test_shared_route_config_validation_and_public_proof_rejection(setup):
    data = setup.model_dump()
    data["provider_connections"] = {"internal":{"base_url":"http://router/v1"}}
    target = "ws://localhost:9000/v1/realtime"
    data["cascade_api_routes"] = {
        "a":{"connection_ref":"internal","model_id":"a","upstream":target,"worker_route":"a"},
        "b":{"connection_ref":"internal","model_id":"b","upstream":target,"worker_route":"b"},
    }
    with pytest.raises(ValidationError):
        Settings(_env_file=None,**data)
    data["cascade_api_route_secret"] = SIGNING_KEY
    assert len(Settings(_env_file=None,**data).cascade_api_routes) == 2
    data["cascade_api_routes"]["b"]["worker_route"] = "a"
    with pytest.raises(ValidationError):
        Settings(_env_file=None,**data)
    data["cascade_api_routes"]["b"]["worker_route"] = None
    with pytest.raises(ValidationError):
        Settings(_env_file=None,**data)
    with pytest.raises(ValueError,match="unsupported_options"):
        to_native(json.dumps({"type":"session.update","session":{"model":"cascade-api",
            "extra_body":{ROUTE_FIELD:"fake-proof"}}}),"cascade-api")
    token = "odr1_abc." + "a"*64
    result = to_public(json.dumps({"type":"error","error":{"message":"invalid "+token}}),"cascade-api")
    assert token not in result
