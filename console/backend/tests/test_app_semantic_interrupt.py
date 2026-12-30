from contextlib import ExitStack
import json
from threading import Thread
from time import monotonic, sleep

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from websockets.sync.server import serve

from app.api_route_proof import ASR_ACK_FIELD, ASR_ROUTE_FIELD
from app.main import create_app
from app.performance import Collector
from app.playground_modes import NATIVE_CAPABLE, OPEN_ACK, START
from app.protocol import LLM_ACK_FIELD, SEMANTIC_INTERRUPT, native_event
from app.session_defaults import SessionPolicy
from tests.test_access import setup, signin
from tests.test_api_asr_binding import asr_settings
from tests.test_managed_api_routes import descriptor

APP_POLICY = "semantic_interrupt"
OPEN = {"type": "session.update", "session": {"modalities": ["text", "audio"]}}
PG_ID = "pg-12345678-1234-1234-1234-123456789123"


@pytest.mark.parametrize("remote", [False, True])
def test_persisted_app_strategy_reaches_real_gateway_without_private_client_fields(setup, remote):
    received = []
    supported = [True]

    def head(ws):
        current = None
        for raw in ws:
            event = json.loads(raw)
            received.append(event)
            if event["type"] == "session.update":
                session = dict(event["session"])
                session[LLM_ACK_FIELD] = "local"
                session[NATIVE_CAPABLE] = True
                extras = session.get("extra_body", {})
                route = extras.get(ASR_ROUTE_FIELD)
                if route:
                    session[ASR_ACK_FIELD] = descriptor(route)["route"]
                if extras.get("omniduplex_text_overlap") and supported[0]:
                    session["text_overlap_policy"] = extras["omniduplex_text_overlap"]
                if extras.get(SEMANTIC_INTERRUPT) and supported[0]:
                    session[SEMANTIC_INTERRUPT] = True
                ws.send(json.dumps({"type": "session.updated", "session": session}))
            elif event["type"] == "conversation.item.create":
                current = event["item"]["id"]
                ws.send(json.dumps(event))
            elif event["type"] == "response.create":
                reply = current == "question"
                probe_ref = ("d" if reply else "b") * 64
                ws.send(json.dumps({"type":"duplex.omniduplex.semantic_preflight.observed", "event":{
                    "type":"omniduplex.semantic_preflight.observed", "input_item_id":current,
                    "text_outcome":"reply" if reply else "ignore",
                    "metadata":{"vllm_omni":{"omniduplex_stage_io":[
                        {"request_ref":ref, "stage_id":"1", "status":"recorded",
                         "fields":[{"label":"输入","value":"private judge input"}]} for ref in (probe_ref, "c"*64)
                    ]}},
                    "requests":[{"request_ref":probe_ref, "stages":{"1":{"omni_observed_submit_ms":0,
                        "omni_observed_finish_ms":0.1}}, "submit_age_ms":0.1}]}}))
                if reply:
                    ws.send(json.dumps({"type":"response.created", "response":{"id":"answer"}}))
                    ws.send(json.dumps({"type":"response.output_text.delta", "response_id":"answer", "delta":"你好",
                        "metadata":{"vllm_omni":{"omniduplex_input_item_id":current,
                            "omniduplex_request_trace":{"request_ref":"a"*64,"stages":{"2":{
                                "omni_observed_submit_ms":0,"omni_observed_finish_ms":1}}}}}}))
                    ws.send(json.dumps({"type":"response.done","response":{"id":"answer","status":"completed"}}))
                    continue
                ws.send(json.dumps({"type":"overlap.decision", "policy":"listen_only", "reason":"text_listen",
                                    "metadata":{"input_item_id":"typed", "policy":"listen_only"}}))
            else:
                ws.send(json.dumps(event))

    with ExitStack() as stack:
        listener = stack.enter_context(serve(head, "127.0.0.1", 0))
        thread = Thread(target=listener.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(listener.shutdown)
        cfg = asr_settings(setup, f"ws://127.0.0.1:{listener.socket.getsockname()[1]}/v1/realtime")
        cfg.shared_cascade_max_sessions = 16  # These independent fixture connections test policy, not capacity.
        client = signin(cfg, "owner")
        asr = {}
        if remote:
            p = client.post("/api/admin/providers", json={
                "name": "vllm", "base_url": "http://router:8099/v1", "api_key": "fake-asr-key",
            })
            assert p.is_success, p.text
            m = client.post(f"/api/admin/providers/{p.json()['id']}/models", json={
                "model_id": "audio-model", "kind": "asr",
            })
            assert m.is_success, m.text
            asr = {"asr_model_id": m.json()["id"]}
        created = client.post("/api/me/apps", json={"name": "semantic-app", "model": "cascade", **asr})
        assert created.is_success, created.text
        root = "/api/me/apps/" + created.json()["id"]
        view = client.get(root + "/defaults").json()
        assert view["semantic_interrupt_supported"]
        assert view["defaults"]["overlap_policy"] == APP_POLICY
        assert view["defaults"]["allow_override"] is True
        key = client.post(root+"/keys", json={"name": "fixture-sdk"}).json()["secret"]
        proxy = stack.enter_context(TestClient(create_app(cfg)))
        auth = {"authorization": "Bearer " + key}
        with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
            ws.send_json(OPEN)
            assert ws.receive_json()["session"][SEMANTIC_INTERRUPT] is True
        with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
            ws.send_json({"type":"session.update","session":{"modalities":["text"],"turn_detection":None}})
            ack = ws.receive_json()["session"]
            assert ack.get(SEMANTIC_INTERRUPT) is not True
            assert received[-1]["session"]["turn_detection"] is None
        sdk = {"type": "session.update", "session": {
            "input_modalities": ["text", "audio"], "modalities": ["text", "audio"],
            "overlap_policy": APP_POLICY, "playback_commit_policy": "ack_only",
        }}
        pcm = {"type": "audio/pcm", "rate": 16000}
        with proxy.websocket_connect("/v1/realtime?model=cascade&protocol=od-v2", headers=auth) as ws:
            ws.send_json({"type": "session.update", "session": {
                "type": "realtime", "input_modalities": ["text", "audio"], "output_modalities": ["audio"],
                "audio": {"input": {"format": pcm}, "output": {"format": {"type": "audio/pcm", "rate": 24000}}},
                "overlap_policy": APP_POLICY, "playback_commit_policy": "ack_only",
            }})
            ack = ws.receive_json()["session"]
            assert ack["output_modalities"] == ["audio"]
            assert ack["audio"]["input"]["format"] == pcm
            assert ack["input_modalities"] == ["text", "audio"]
            assert ack["overlap_policy"] == APP_POLICY
            assert ack[SEMANTIC_INTERRUPT] is True
            assert "input_modalities" not in received[-1]["session"]
            assert received[-1]["session"]["overlap_policy"] == "listen_only"
            ws.send_json({"type": "input_audio_buffer.append", "audio": "AAAA"})
            assert ws.receive_json()["type"] == "input_audio_buffer.append"
        with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
            ws.send_json({"type":"session.update","session":{"input_modalities":["text"],"modalities":["text","audio"]}})
            ack = ws.receive_json()["session"]
            assert ack["input_modalities"] == ["text"] and "audio" in ack["modalities"]
            assert ack["text_overlap_policy"] == ack["overlap_policy"] == APP_POLICY
            assert ack.get(SEMANTIC_INTERRUPT) is not True
            assert "omniduplex_text_overlap" not in json.dumps(ack)
            ws.send_json({"type":"conversation.item.create", "item":{"type":"message", "role":"user",
                          "id":"typed", "content":[{"type":"input_text", "text":"嗯嗯"}]}})
            assert ws.receive_json()["item"]["id"] == "typed"
            ws.send_json({"type":"response.create"})
            decision = ws.receive_json()
            assert decision["reason"] == "text_listen"
            assert decision["metadata"]["input_item_id"] == "typed"
            assert decision["policy"] == decision["metadata"]["policy"] == APP_POLICY
            ws.send_json({"type":"input_audio_buffer.append","audio":"AAAA"})
            with pytest.raises(WebSocketDisconnect) as close:
                ws.receive_json()
            assert close.value.code == 1008

        saved = client.patch(root+"/configuration", json={"version": view["version"], "defaults":{
            "overlap_policy": APP_POLICY, "allow_override": False, "vad_mode": "server_vad",
        }})
        assert saved.is_success, saved.text
        view = client.get(root+"/defaults").json()
        assert view["defaults"]["overlap_policy"] == APP_POLICY
        assert view["defaults"]["allow_override"] is False
        assert "duck_volume" not in view["defaults"]
        assert client.patch(root+"/configuration", json={"version": view["version"], "defaults":{
            "overlap_policy": APP_POLICY, "output_audio": False,
        }}).status_code == 422
        model_change = client.patch(root, json={"name":"semantic-app","model":"aura","enabled":True,
            "version":view["version"]})
        assert model_change.status_code == 422
        unchanged = client.get(root+"/defaults").json()
        assert unchanged["version"] == view["version"]
        assert unchanged["defaults"]["overlap_policy"] == APP_POLICY

        for forbidden in ({"input_modalities": ["text"]}, {"overlap_policy": APP_POLICY}):
            count = len(received)
            with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
                ws.send_json({"type": "session.update", "session": forbidden})
                with pytest.raises(WebSocketDisconnect) as close:
                    ws.receive_json()
                assert close.value.code == 1008
            assert len(received) == count

        def browser():
            assert client.post("/v1/realtime/tickets", json={"app_id": created.json()["id"]}).status_code == 204
            return {"origin":cfg.origin, "cookie":"; ".join(f"{k}={v}" for k,v in client.cookies.items())}

        with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
            ws.send_json({**OPEN, "session": {**OPEN["session"], "overlap_policy": "barge_in_on_speech"}})
            ack = ws.receive_json()
            assert ack["session"][SEMANTIC_INTERRUPT] is True
            native = received[-1]["session"]
            assert native["overlap_policy"] == "listen_only" and native["playback_commit_policy"] == "ack_only"
            assert native["turn_detection"]["create_response"] is True
            assert native["turn_detection"]["interrupt_response"] is False
            assert (ASR_ROUTE_FIELD in native["extra_body"]) == remote
            assert ASR_ROUTE_FIELD not in json.dumps(ack)
            ws.send_json({"type": "session.update", "session":{"instructions":"followup"}})
            assert ws.receive_json()["session"][SEMANTIC_INTERRUPT] is True

        for mode in ("voice", "text"):
            with proxy.websocket_connect("/v1/realtime?protocol=od-v2&diagnostics=performance", headers=browser()) as ws:
                session = {**OPEN["session"], "extra_body": {START: {"id":PG_ID, "input":mode,"audio":True}}}
                if mode == "text":
                    session["turn_detection"] = None
                ws.send_json({**OPEN,"session":session})
                ack = ws.receive_json()
                assert ack[OPEN_ACK] == {"request_id":PG_ID,"audio":True,"can_update":False}
                assert (ack["session"].get(SEMANTIC_INTERRUPT) is True) == (mode=="voice")
                if mode == "text":
                    assert ack["session"]["text_overlap_policy"] == APP_POLICY
                    assert received[-1]["session"]["turn_detection"] is None
                    ws.send_json({"type":"conversation.item.create", "item":{"type":"message", "role":"user",
                                  "id":"typed", "content":[{"type":"input_text", "text":"嗯"}]}})
                    assert ws.receive_json()["item"]["id"] == "typed"
                    ws.send_json({"type":"response.create"})
                    ignored = ws.receive_json()
                    assert ignored["type"] == "console.performance.ignored"
                    assert ignored["input_item_id"] == "typed"
                    assert ignored["native_request"]["stages"]["1"]["omni_observed_finish_ms"] == 0.1
                    assert ignored["native_request"]["preflight_offset_ms"] >= 0
                    assert "b"*64 not in str(ignored) and "private judge input" not in str(ignored)
                    assert ws.receive_json()["reason"] == "text_listen"
                    ws.send_json({"type":"conversation.item.create", "item":{"type":"message", "role":"user",
                                  "id":"question", "content":[{"type":"input_text", "text":"你好"}]}})
                    assert ws.receive_json()["item"]["id"] == "question"
                    ws.send_json({"type":"response.create"})
                    assert ws.receive_json()["type"] == "response.created"
                    assert ws.receive_json()["type"] == "response.output_text.delta"
                    first = ws.receive_json()
                    assert first["type"] == "console.performance.first_packet"
                    assert ws.receive_json()["type"] == "response.done"
                    result = ws.receive_json()
                    assert result["type"] == "console.performance.response"
                    assert result["trace"]["ttft_ms"] == first["ttft_ms"]
                    judge, generation = result["trace"]["trace_detail"]["native_requests"]
                    assert list(judge["stages"]) == ["1"] and list(generation["stages"]) == ["2"]
                    assert judge["request_ref"] != ignored["native_request"]["request_ref"]
                    assert "private judge input" not in str(result)

        sid = ignored["session_id"]
        ref = ignored["native_request"]["request_ref"]
        other = Collector(sid, lambda _:None).ref("native_request", "c"*64)
        # The separate encrypted Stage writer flushes asynchronously.
        deadline = monotonic() + 5
        while True:
            detail = client.get(f"/api/me/sessions/{sid}/stage-io/{ref}/1").json()
            if detail["status"] != "unavailable" or monotonic() >= deadline:
                break
            sleep(.05)
        assert detail["fields"] == [{"label":"输入","value":"private judge input","truncated":False}]
        assert client.get(f"/api/me/sessions/{sid}/stage-io/{other}/1").json()["status"] == "unavailable"

        with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
            ws.send_json({**OPEN,"session":{"modalities":["text"],"turn_detection":None}})
            assert ws.receive_json()["session"].get(SEMANTIC_INTERRUPT) is not True
            ws.send_json(OPEN)
            with pytest.raises(WebSocketDisconnect) as close:
                ws.receive_json()
            assert close.value.code == 1008

        supported[0] = False
        with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
            ws.send_json({**OPEN, "session":{"modalities":["text"], "turn_detection":None}})
            with pytest.raises(WebSocketDisconnect) as close:
                ws.receive_json()
            assert close.value.code == 1011
        with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
            count = len(received)
            ws.send_json(OPEN)
            with pytest.raises(WebSocketDisconnect) as close:
                ws.receive_json()
            assert close.value.code == 1011
            assert [row["type"] for row in received[count:]] == ["session.update"]

        view = client.get(root+"/defaults").json()
        assert client.patch(root+"/configuration",json={"version":view["version"],"defaults":{
            "overlap_policy":APP_POLICY,"allow_override":True,
        }}).is_success
        for override, interrupt in (("barge_in_on_speech", True), ("listen_only", False)):
            with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
                ws.send_json({**OPEN,"session":{**OPEN["session"],"overlap_policy":override,
                    "turn_detection":{"type":"server_vad", "interrupt_response":not interrupt, "create_response":False}}})
                ack = ws.receive_json()["session"]
                assert ack.get(SEMANTIC_INTERRUPT) is not True
                assert ack["overlap_policy"] == override
                assert ack["turn_detection"] == {"type":"server_vad", "interrupt_response":interrupt, "create_response":False}
                assert received[-1]["session"]["turn_detection"] == ack["turn_detection"]
                assert received[-1]["session"]["overlap_policy"] == override

        for policy in ("barge_in_on_speech","listen_only"):
            view = client.get(root+"/defaults").json()
            saved = client.patch(root+"/configuration", json={"version":view["version"],"defaults":{
                "overlap_policy":policy, "allow_override":False,
            }})
            assert saved.is_success
            with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
                ws.send_json(OPEN)
                ack = ws.receive_json()
                assert ack["type"] == "session.updated", ack
                assert ack["session"].get(SEMANTIC_INTERRUPT) is not True
                assert received[-1]["session"]["overlap_policy"] == policy

        view = client.get(root+"/defaults").json()
        assert client.patch(root+"/configuration", json={"version": view["version"], "defaults": {
            "overlap_policy": "barge_in_on_speech", "allow_override": True,
        }}).is_success
        supported[0] = True
        for temporary in (APP_POLICY, "listen_only", "barge_in_on_speech"):
            with proxy.websocket_connect("/v1/realtime", headers=browser()) as ws:
                ws.send_json({**OPEN, "session": {
                    **OPEN["session"], "turn_detection": None, "overlap_policy": temporary,
                    "extra_body": {START: {"id": PG_ID, "input": "text", "audio": True}},
                }})
                ack = ws.receive_json()["session"]
                assert ack["overlap_policy"] == ack["text_overlap_policy"] == temporary
                native = received[-1]["session"]
                assert native["turn_detection"] is None
                assert native["extra_body"]["omniduplex_text_overlap"] == temporary
                assert SEMANTIC_INTERRUPT not in native["extra_body"]
        assert client.get(root+"/defaults").json()["defaults"]["overlap_policy"] == "barge_in_on_speech"
        for capable in (False, True):
            supported[0] = capable
            with proxy.websocket_connect("/v1/realtime", headers=auth) as ws:
                count = len(received)
                ws.send_json(sdk)
                ws.send_json({"type": "input_audio_buffer.append", "audio": "AAAA"})
                if supported[0]:
                    ack = ws.receive_json()["session"]
                    assert ack["overlap_policy"] == APP_POLICY and ack[SEMANTIC_INTERRUPT] is True
                    assert ws.receive_json()["type"] == "input_audio_buffer.append"
                else:
                    with pytest.raises(WebSocketDisconnect) as close:
                        ws.receive_json()
                    assert close.value.code == 1011
                    assert [row["type"] for row in received[count:]] == ["session.update"]


@pytest.mark.parametrize("text,route,allowed", [(False, True, True), (True, False, True), (True, True, False)])
def test_browser_semantic_override_requires_negotiated_text_and_permission(text, route, allowed):
    policy = SessionPolicy("cascade", {"allow_override": allowed})
    event = {**OPEN, "session": {"turn_detection": None, "overlap_policy": APP_POLICY}}
    with pytest.raises(ValueError, match="unsupported_options"):
        native_event(event, policy=policy, playground_text_input=text, semantic_route=route)


def test_unsupported_apps_cannot_save_semantic_interruption(setup):
    client = signin(setup, "owner")
    for model in ("minicpm-o","cascade"):
        app = client.post("/api/me/apps", json={"name":"unsupported-"+model,"model":model}).json()
        root = "/api/me/apps/"+app["id"]
        view = client.get(root+"/defaults").json()
        assert view["semantic_interrupt_supported"] is False
        assert view["defaults"]["overlap_policy"] is None
        rejected = client.patch(root+"/configuration", json={"version":view["version"],"defaults":{
            "overlap_policy":APP_POLICY,
        }})
        assert rejected.status_code == 422
        assert rejected.json()["detail"] == ("unsupported_session_defaults" if model == "minicpm-o" else "semantic_interrupt_route_unsupported")

@pytest.mark.parametrize("policy", [None, "barge_in_on_speech", "listen_only"])
def test_existing_app_policy_is_preserved_on_edit_and_reset(setup, policy):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.models import Application
    from tests.test_access import legacy_app

    setup.cascade_upstream = "ws://127.0.0.1:19000/v1/realtime"
    client = signin(setup, "owner")
    app = legacy_app(setup, client, {"name":"existing", "model":"cascade"}).json()
    root = "/api/me/apps/" + app["id"]
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            row = db.get(Application, app["id"])
            if policy is not None:
                row.session_defaults = {**row.session_defaults, "overlap_policy": policy}
    finally:
        engine.dispose()
    before = client.get(root + "/defaults").json()
    assert before["defaults"]["overlap_policy"] == policy
    assert before["service_defaults"]["overlap_policy"] == "barge_in_on_speech"
    result = client.patch(root, json={"name":"renamed","model":"cascade","enabled":True,"version":before["version"]})
    assert result.is_success, result.text
    view = client.get(root + "/defaults").json()
    assert view["defaults"]["overlap_policy"] == policy
    reset = client.patch(root + "/configuration", json={"version":view["version"],"defaults":{}})
    assert reset.is_success, reset.text
    assert client.get(root + "/defaults").json()["defaults"]["overlap_policy"] is None

def test_new_app_respects_text_only_service_default(setup):
    from app.session_defaults import ServiceSessionDefaults
    setup.cascade_upstream = "ws://127.0.0.1:19000/v1/realtime"
    setup.session_defaults = {"cascade":ServiceSessionDefaults(output_audio=False, output_text=True)}
    client = signin(setup,"owner")
    created = client.post("/api/me/apps",json={"name":"text-only","model":"cascade"})
    assert created.is_success,created.text
    view = client.get("/api/me/apps/"+created.json()["id"]+"/defaults").json()
    assert view["semantic_interrupt_supported"]
    assert view["service_defaults"]["output_audio"] is False
    assert view["defaults"]["overlap_policy"] is None
