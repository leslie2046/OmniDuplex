"""Browser observations are scoped to finished audio responses, not upstream input."""
import json
from threading import Thread

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app.main import create_app
from app.models import RealtimeSession
from app.performance import BROWSER_FIELDS, Collector, PLAYBACK_EVENT
from app.protocol import NATIVE_MODELS, to_native
from tests.test_access import setup, signin, legacy_app

FIELDS = dict(zip(BROWSER_FIELDS, (40, 250, 320)))


def test_browser_sample_requires_audio_and_explicit_input_anchor():
    rows, tick = [], [0.0]
    c = Collector("session", rows.append, clock=lambda: tick[0], browser=True)
    ref = c.ref("response", "private-response")
    report = {"type": PLAYBACK_EVENT, "response_ref": ref, **FIELDS}
    assert not c.report_playback(report)
    c.observe({"type":"response.created","response":{"id":"private-response"}})
    tick[0] = 1
    c.observe({"type":"response.output_audio.delta","response_id":"private-response","delta":"AAAAAA=="})
    assert not c.report_playback(report)  # No terminal observation yet.
    tick[0] = 2
    c.observe({"type":"response.done","response":{"id":"private-response","status":"completed"}})
    for bad in ({**report, BROWSER_FIELDS[0]: True},
                {**report, BROWSER_FIELDS[0]: -1},
                {**report, BROWSER_FIELDS[0]: 120001},
                {**report, BROWSER_FIELDS[1]: 1},
                {**report, "arbitrary":"private"}):
        assert not c.report_playback(bad)
    assert c.report_playback(report)
    assert not c.report_playback(report)
    assert rows[-1] == ("playback", {"id":ref,"session_id":"session",
        BROWSER_FIELDS[0]:40,BROWSER_FIELDS[1]:None,BROWSER_FIELDS[2]:None})
    assert "private-response" not in str(rows)
    c.observe({"type":"response.created","response":{"id":"text-only"}})
    c.observe({"type":"response.done","response":{"id":"text-only","status":"completed"}})
    assert not c.report_playback({**report,"response_ref":c.ref("response","text-only")})
    with pytest.raises(ValueError,match="unsupported_event"):
        to_native(json.dumps(report))


@pytest.mark.parametrize("model",["cascade","aura"])
def test_browser_gateway_report_is_private_persistent_and_idempotent(setup,model):
    forwarded = []
    def worker(ws):
        for raw in ws:
            e = json.loads(raw)
            forwarded.append(e["type"])
            assert e["type"] in {"session.update","response.create","session.heartbeat"}
            if e["type"] == "session.update":
                assert e["session"]["model"] == NATIVE_MODELS[model]
                ws.send(json.dumps({"type":"session.updated","session":e["session"]}))
            elif e["type"] == "response.create":
                events = [
                    {"type":"input_audio_buffer.speech_stopped","item_id":"private-input"},
                    {"type":"conversation.item.input_audio_transcription.completed","item_id":"private-input","transcript":"secret-text"},
                    {"type":"response.created","response":{"id":"private-response",
                       "metadata":{"duplex_event":{"input_item_id":"private-input"}}}},
                    {"type":"response.output_text.delta","response_id":"private-response","delta":"private-reply"},
                    {"type":"response.output_audio.delta","response_id":"private-response","delta":"AAAAAA=="},
                    {"type":"response.done","response":{"id":"private-response","status":"completed"}},
                ]
                for event in events:
                    ws.send(json.dumps(event))
            else:
                ws.send(raw)
                return  # Let the gateway flush and close before history assertions.
    with serve(worker,"127.0.0.1",0) as server:
        upstream=f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime"
        if model=="aura":
            setup.aura_upstream=upstream
        else:
            setup.cascade_upstream=upstream
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            admin=signin(setup,"owner")
            app=legacy_app(setup, admin, {"name":"playback","model":model}).json()
            assert admin.post("/v1/realtime/tickets",json={"app_id":app["id"]}).is_success
            browser={"origin":setup.origin,"cookie":"; ".join(f"{k}={v}" for k,v in admin.cookies.items())}
            sdk={"authorization":"Bearer "+admin.post("/api/me/apps/"+app["id"]+"/keys",json={"name":"sdk"}).json()["secret"]}
            def reply(ws, live=False):
                measurements = []
                ws.send_json({"type":"session.update","session":{"model":model}})
                assert ws.receive_json()["type"]=="session.updated"
                ws.send_json({"type":"response.create"})
                for kind in ("input_audio_buffer.speech_stopped","conversation.item.input_audio_transcription.completed",
                             "response.created","response.output_text.delta","response.output_audio.delta","response.done"):
                    assert ws.receive_json()["type"]==kind
                    if live and kind in ("response.output_text.delta", "response.output_audio.delta"):
                        sample=ws.receive_json()
                        assert set(sample)=={"type", "response_id", "ttft_ms", "ttfa_ms"}
                        assert sample["type"]=="console.performance.first_packet"
                        assert sample["response_id"]=="private-response"
                        measurements.append(sample)
                event=ws.receive_json()
                if live:
                    first, final=measurements
                    assert first["ttft_ms"] >= 0 and first["ttfa_ms"] is None
                    assert final["ttfa_ms"] >= 0 and final["ttft_ms"]==first["ttft_ms"]
                    assert final["ttfa_ms"]==event["trace"]["ttfa_ms"] and final["ttft_ms"]==event["trace"]["ttft_ms"]
                assert event["type"]=="console.performance.response"
                assert "private-reply" not in str(event) and "secret-text" not in str(event)
                return event
            with TestClient(create_app(setup)) as proxy:
                with proxy.websocket_connect("/v1/realtime?diagnostics=performance",headers=browser) as ws:
                    event=reply(ws,live=True)
                    assert event["playback_response_id"]=="private-response"
                    ref=event["trace"]["id"]
                    report={"type":PLAYBACK_EVENT,"response_ref":ref,**FIELDS}
                    ws.send_json({**report,"response_ref":"f"*64})
                    ws.send_json({**report,BROWSER_FIELDS[0]:-1})
                    ws.send_json(report)
                    ws.send_json({**report,BROWSER_FIELDS[0]:41})
                    ws.send_json({"type":"session.heartbeat"})
                    assert ws.receive_json()["type"]=="session.heartbeat"
                    with pytest.raises(WebSocketDisconnect) as closed:
                        ws.receive_text()
                    assert closed.value.code==1000
                with proxy.websocket_connect("/v1/realtime?diagnostics=performance",headers=sdk) as ws:
                    event=reply(ws)
                    assert "playback_response_id" not in event
                    ws.send_json({**report,"response_ref":event["trace"]["id"]})
                    with pytest.raises(WebSocketDisconnect) as closed:
                        ws.receive_text()
                    assert closed.value.code==1008
            engine=create_engine(setup.database_url.get_secret_value())
            try:
                with Session(engine) as db:
                    ids=dict(db.execute(select(RealtimeSession.source,RealtimeSession.id)).all())
                for source,sid in ids.items():
                    response=admin.get("/api/me/sessions/"+sid+"/responses")
                    assert response.is_success,response.text
                    row=response.json()["items"][0]
                    assert {f:row[f] for f in BROWSER_FIELDS}==(FIELDS if source=="browser" else dict.fromkeys(BROWSER_FIELDS))
                    assert "private-response" not in response.text and "private-input" not in response.text
                    assert "private-reply" not in response.text and "secret-text" not in response.text
                    messages=admin.get("/api/me/sessions/"+sid+"/messages").json()["items"]
                    assert [(m["id"],m["content"]) for m in messages] == [
                        (row["input_ref"],"secret-text"),(row["id"],"private-reply")]
            finally:
                engine.dispose()
            assert forwarded==["session.update","response.create","session.heartbeat","session.update","response.create"]
        finally:
            server.shutdown()
            thread.join(timeout=3)
