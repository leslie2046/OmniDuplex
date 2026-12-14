import json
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
from app.models import RealtimeSession
from app.protocol import NATIVE_MODEL
from tests.test_access import change, profile, setup, signin
from tests.test_gateway import assert_closed


def test_api_cascade_model_binding_routes_and_revocation(setup, monkeypatch):
    monkeypatch.setattr("app.gateway.CHECK_INTERVAL", .1)
    setup.provider_connections = {"internal": ProviderConnection(
        base_url="http://provider.internal/v1", api_key="fixture-secret")}
    seen = []

    def worker(name):
        def handle(ws):
            seen.append(name)
            assert parse_qs(urlsplit(ws.request.path).query) == {
                "model":[NATIVE_MODEL],"duplex":["1"],"autostart":["0"]}
            assert "authorization" not in ws.request.headers and "cookie" not in ws.request.headers
            for raw in ws:
                event = json.loads(raw)
                assert event["session"]["model"] == NATIVE_MODEL
                assert "provider_model_id" not in event["session"]
                ws.send(json.dumps({"type":"session.updated","session":{"model":NATIVE_MODEL},
                                    "deployment":name}))
        return handle

    with ExitStack() as stack:
        for name in ("first","second"):
            server = stack.enter_context(serve(worker(name),"127.0.0.1",0))
            thread = Thread(target=server.serve_forever,daemon=True)
            thread.start()
            stack.callback(thread.join,3)
            stack.callback(server.shutdown)
            setup.cascade_api_routes[name] = CascadeApiRoute(connection_ref="internal",model_id=name,
                upstream=f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime")
        admin = signin(setup,"owner")
        member = signin(setup,"member")
        assert change(admin,profile(member),"approve").is_success
        providers = "/api/admin/providers"
        p = admin.post(providers,json={"name":"Internal","base_url":"http://provider.internal/v1",
                                        "connection_ref":"internal"}).json()
        models = providers+"/"+p["id"]+"/models"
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
        assert admin.patch(root+"/"+apps[0]["id"],json={"name":"foreign","model":"cascade-api",
            "enabled":True,"version":1,"provider_model_id":b["id"]}).status_code == 404
        headers = [{"authorization":"Bearer "+member.post(root+"/"+app["id"]+"/keys",
                    json={"name":"sdk"}).json()["secret"]} for app in apps]
        proxy = stack.enter_context(TestClient(create_app(setup)))
        url = "/v1/realtime?model=cascade-api"
        def check(ws,name):
            ws.send_json({"type":"session.update","session":{"model":"cascade-api"}})
            event = ws.receive_json()
            assert event["session"]["model"] == "cascade-api" and event["deployment"] == name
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
