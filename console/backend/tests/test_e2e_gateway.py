"""Exercise the actual public Gateway WS entrypoint against a loopback Native fixture."""
import base64
import json
import os
from threading import Thread
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, WebSocketDisconnect
from fastapi.testclient import TestClient
from websockets.sync.server import serve
from app import gateway
from app.e2e_session import MODEL, NATIVE_MODEL


def readback(request):
    # The actual pinned Native realtime_session_payload includes formats and
    # effective fields, not the client-only extra_body used by the adapter.
    s=request["session"]
    return {**{k:v for k,v in s.items() if k!="extra_body"},
            "type":"realtime","object":"realtime.session","id":"native-session",
            "audio":{"input":{"format":{"type":"audio/pcm","rate":16000},"sample_rate_hz":16000},
                     "output":{"format":{"type":"audio/pcm","rate":24000},"sample_rate_hz":24000}},
            "capabilities":{"requires_video_input":False}}


class Trace:
    def __init__(self, *args, **kwargs): pass
    def observe(self, event): pass
    def drain_latency(self): return []
    def drain(self): return []
    async def close(self): pass


@pytest.fixture
def fixture(monkeypatch):
    observed=[]
    finished=[]
    def native(ws):
        assert "authorization" not in ws.request.headers and "cookie" not in ws.request.headers
        initial=json.loads(ws.recv())
        observed.append(initial)
        assert initial["session"]["model"]==NATIVE_MODEL
        assert initial["session"]["turn_detection"] is None
        assert initial["session"]["extra_body"]["auto_response"] is True
        for kind in ("session.created","session.updated"):
            ws.send(json.dumps({"type":kind,"session":readback(initial),"resume_token":"private"}))
        counter=0
        for raw in ws:
            event=json.loads(raw)
            observed.append(event)
            kind=event["type"]
            if kind=="input_audio_buffer.append":
                counter+=1
                rid="r"+str(counter)
                item="i"+str(counter)
                ws.send(json.dumps({"type":"response.created","response":{"id":rid}}))
                ws.send(json.dumps({"type":"response.output_audio.delta","response_id":rid,"item_id":item,
                                    "sample_rate_hz":24000,"format":"pcm16",
                                    "delta":base64.b64encode(bytes(48)).decode()}))
            elif kind=="response.cancel":
                rid=event["response_id"]
                ws.send(json.dumps({"type":"response.output_audio.delta","response_id":rid,"item_id":"i1",
                                    "sample_rate_hz":24000,"delta":base64.b64encode(bytes(48)).decode()}))
                ws.send(json.dumps({"type":"response.done","response":{"id":rid,"status":"cancelled"}}))
            elif kind=="output_audio_buffer.clear":
                ws.send(json.dumps({"type":"output_audio_buffer.cleared","response_id":event["response_id"]}))
            elif kind=="playback.ack" and event["response_id"]=="r2":
                ws.send(json.dumps({"type":"response.done","response":{"id":"r2","status":"completed"}}))
            elif kind=="session.close":
                ws.send(json.dumps({"type":"session.closed","reason":"client_closed"}))
                return
    with serve(native,"127.0.0.1",0) as server:
        port=server.socket.getsockname()[1]
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        cfg=SimpleNamespace()
        grant=SimpleNamespace(model=MODEL,id="fixture",key_id="fixture-key",defaults={"instructions":"hello"},
                              upstream=f"ws://127.0.0.1:{port}/v1/realtime")
        monkeypatch.setattr(gateway,"authorize",lambda *_:grant)
        monkeypatch.setattr(gateway,"still_authorized",lambda *_,**kw:True)
        monkeypatch.setattr(gateway,"renew",lambda *_:True)
        monkeypatch.setattr(gateway,"finish",lambda *args:finished.append(args[-1]))
        monkeypatch.setattr(gateway,"TraceWriter",Trace)
        app=FastAPI();app.include_router(gateway.gateway_router(cfg,None))
        try:
            with TestClient(app) as client:
                yield client,observed,finished
        finally:
            server.shutdown();thread.join(timeout=3)


def test_actual_public_voice_cancel_and_next_turn(fixture):
    client,observed,finished=fixture
    with client.websocket_connect("/v1/realtime?model=minicpm-o&protocol=od-v2") as ws:
        ws.send_json({"type":"session.update","session":{"model":MODEL,"type":"realtime","output_modalities":["audio"],
            "audio":{"input":{"format":{"type":"audio/pcm","rate":16000},"turn_detection":None},
                     "output":{"format":{"type":"audio/pcm","rate":24000}}}}})
        for kind in ("session.created","session.updated"):
            event=ws.receive_json()
            assert event["type"]==kind and event["session"]["model"]==MODEL
            assert "resume_token" not in event
        audio={"type":"input_audio_buffer.append","audio":"AAAAAA==","sample_rate_hz":16000}
        ws.send_json(audio)
        assert ws.receive_json()["type"]=="response.created"
        assert ws.receive_json()["type"]=="response.output_audio.delta"
        ws.send_json({"type":"response.cancel","response_id":"r1"})
        ws.send_json({"type":"output_audio_buffer.clear","response_id":"r1"})
        assert ws.receive_json()["response"]["status"]=="cancelled"
        assert ws.receive_json()["type"]=="output_audio_buffer.cleared"
        ws.send_json(audio)
        assert ws.receive_json()["response"]["id"]=="r2"
        assert ws.receive_json()["response_id"]=="r2"
        ws.send_json({"type":"playback.ack","response_id":"r2","item_id":"i2","played_ms":1,"committed_ms":1})
        assert ws.receive_json()["response"]["status"]=="completed"
        ws.send_json({"type":"session.close"})
        assert ws.receive_json()["type"]=="session.closed"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert observed[0]["session"]["instructions"]=="hello"
    assert [e["type"] for e in observed].count("input_audio_buffer.append")==2
    assert finished


def test_unsupported_cascade_input_never_reaches_native(fixture):
    client,observed,_=fixture
    with client.websocket_connect("/v1/realtime?model=minicpm-o&protocol=od-v2") as ws:
        ws.send_json({"type":"session.update","session":{}})
        assert ws.receive_json()["type"]=="session.created"
        assert ws.receive_json()["type"]=="session.updated"
        ws.send_json({"type":"response.create"})
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
        assert exc.value.code==1008
    assert not any(e["type"]=="response.create" for e in observed)


# The normal CI job provides an isolated ephemeral PostgreSQL server. Do not
# invent a passing DB authorization result on environments without one.
from tests.test_access import setup, signin


@pytest.mark.skipif(not os.environ.get("OD_TEST_DATABASE_URL"), reason="requires isolated test PostgreSQL")
def test_e2e_application_defaults_capacity_auth_and_recovery(setup, monkeypatch):
    from app.main import create_app
    monkeypatch.setattr(gateway,"CHECK_INTERVAL",.05)
    def native(ws):
        event=json.loads(ws.recv())
        assert event["session"]["model"]==NATIVE_MODEL
        assert event["session"]["instructions"]=="app prompt"
        for kind in ("session.created","session.updated"):
            ws.send(json.dumps({"type":kind,"session":readback(event)}))
        for raw in ws:
            if json.loads(raw)["type"]=="session.close":
                ws.send(json.dumps({"type":"session.closed","reason":"client_closed"}))
                return
    with serve(native,"127.0.0.1",0) as server:
        setup.e2e_upstream=f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime"
        thread=Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            owner=signin(setup,"owner")
            app=owner.post("/api/me/apps",json={"model":MODEL,"name":"e2e"}).json()
            root="/api/me/apps/"+app["id"]
            assert owner.patch(root+"/defaults",json={"version":app["version"],"defaults":{"temperature":.2}}).status_code==422
            saved=owner.patch(root+"/defaults",json={"version":app["version"],"defaults":{"instructions":"app prompt","allow_override":False}})
            assert saved.status_code==200,saved.text
            assert saved.json()["defaults"]["instructions"]=="app prompt"
            issued=owner.post(root+"/keys",json={"name":"e2e-test"}).json()
            headers={"authorization":"Bearer "+issued["secret"]}
            with TestClient(create_app(setup)) as client:
                with pytest.raises(WebSocketDisconnect):
                    with client.websocket_connect("/v1/realtime?model=cascade&protocol=od-v2",headers=headers): pass
                with client.websocket_connect("/v1/realtime?model=minicpm-o&protocol=od-v2",headers=headers) as ws:
                    ws.send_json({"type":"session.update","session":{"model":MODEL}})
                    assert ws.receive_json()["type"]=="session.created"
                    assert ws.receive_json()["type"]=="session.updated"
                    with client.websocket_connect("/v1/realtime?model=minicpm-o&protocol=od-v2",headers=headers) as excess:
                        assert excess.receive_json()["error"]["code"]=="capacity_exhausted"
                    ws.send_json({"type":"session.close"})
                    assert ws.receive_json()["type"]=="session.closed"
                    with pytest.raises(WebSocketDisconnect):
                        ws.receive_text()
                # The first lease has been released; a new connection is ready.
                with client.websocket_connect("/v1/realtime?model=minicpm-o&protocol=od-v2",headers=headers) as ws:
                    ws.send_json({"type":"session.update","session":{"model":MODEL}})
                    assert ws.receive_json()["type"]=="session.created"
                    assert ws.receive_json()["type"]=="session.updated"
                    assert owner.post(root+"/keys/"+issued["key"]["id"]+"/revoke").status_code==200
                    with pytest.raises(WebSocketDisconnect) as closed:
                        ws.receive_text()
                    assert closed.value.code==1008
        finally:
            server.shutdown();thread.join(timeout=3)
