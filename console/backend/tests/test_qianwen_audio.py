"""Console → Gateway → signed routes → private resolution for Qianwen AI Platform."""
import json
from contextlib import ExitStack
from threading import Thread

from fastapi.testclient import TestClient
from websockets.sync.server import serve

from app.api_route_proof import ASR_ACK_FIELD, ASR_ROUTE_FIELD, TTS_ACK_FIELD, TTS_ROUTE_FIELD, TTS_WIRE_PARAMETERS
from app.main import create_app
from app.protocol import LLM_ACK_FIELD
from omniduplex_native.api_asr import ASRConfig
from omniduplex_native.api_asr_routes import ASR_INFO, asr_route_for_update
from omniduplex_native.api_tts import settings_from_config
from omniduplex_native.api_tts_routes import TTS_INFO, TTS_PARAMETERS, tts_route_for_update
from tests.test_access import setup, signin
from tests.test_api_asr_binding import APPS, PROVIDERS, ASR_PATH, ASR_AUTH, asr_settings
from tests.test_managed_api_routes import SIGNING, TTS_TOKEN

ASR = "qwen-audio-4-asr-streaming"
TTS = "qwen-audio-4-tts"
ROOT = "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"


def test_qianwen_only_and_two_stage_session(setup):
    received = []

    def head(ws):
        for raw in ws:
            extra = json.loads(raw)["session"]["extra_body"]
            asr = json.loads(asr_route_for_update(extra, {}, SIGNING)[ASR_INFO])
            tts = tts_route_for_update(extra[TTS_ROUTE_FIELD], extra[TTS_WIRE_PARAMETERS], {}, SIGNING)
            received.append((asr, tts[TTS_INFO], tts[TTS_PARAMETERS]))
            ws.send(json.dumps({"type":"session.updated","session":{
                LLM_ACK_FIELD:"local", ASR_ACK_FIELD:asr["route"], TTS_ACK_FIELD:tts[TTS_INFO]["route"]}}))

    with ExitStack() as stack:
        server = stack.enter_context(serve(head, "127.0.0.1", 0))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        stack.callback(thread.join, 3)
        stack.callback(server.shutdown)
        cfg = asr_settings(setup, f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime")
        owner = signin(cfg, "owner")
        spec = {"name":"千问", "base_url":"https://dashscope.aliyuncs.com/compatible-mode/v1", "api_key":"fixture-old"}
        provider = owner.post(PROVIDERS, json=spec).json()
        path = PROVIDERS+"/"+provider["id"]
        assert TTS not in {m["model_id"] for m in provider["models"]}
        assert owner.post(path+"/models", json={"kind":"asr", "model_id":ASR}).status_code == 422
        assert owner.post(path+"/models", json={"kind":"tts", "model_id":TTS}).status_code == 422
        updated = owner.patch(path, json={**spec, "base_url":ROOT, "api_key":"fixture-new",
                                         "enabled": True, "version":provider["version"]})
        assert updated.is_success, updated.text
        catalog = owner.get(PROVIDERS).json()
        assert catalog["asr_presets"]["qwen"] == [ASR]
        assert catalog["tts_presets"]["qwen"][TTS]["official_voices"] == 33
        registered = owner.post(path+"/models", json={"kind":"asr", "model_id":ASR})
        assert registered.is_success, registered.text
        assert registered.json()["asr_streaming"]
        asr = owner.get(APPS+"/available-api-asr-models").json()[0]
        assert asr["model_id"] == ASR
        assert [p["name"] for p in asr["profile"]["asr_parameters"]] == [
            "keep_dialect", "max_sentence_silence", "disfluency_removal_enabled"]
        tts = next(m for m in owner.get(APPS+"/available-api-tts-models").json() if m["model_id"] == TTS)
        assert tts["default_voice"] == "longanhuan_v4"
        assert tts["parameters"]["instructions"]["han_weight"] == 2
        app = owner.post(APPS, json={"name":"Qianwen", "model":"cascade","provider_model_id":"local-llm"}).json()
        url = APPS+"/"+app["id"]
        asr_values = {"max_sentence_silence":500, "keep_dialect":True}
        tts_values = {"voice":"xunanchuan_v4", "language":"zh-sh", "instructions":"轻声", "volume":0}
        data = {"version":app["version"], "asr_model_id":asr["id"], "tts_model_id":tts["id"],
                "tts_parameters":tts_values, "defaults":{"asr_parameters":asr_values}}
        for bad in ({"max_sentence_silence":199}, {"max_sentence_silence":True}, {"vad_model":"near_meeting_16k"}):
            assert owner.patch(url+"/configuration",json={**data,"defaults":{"asr_parameters":bad}}).status_code == 422
        for bad in ({"instructions":"字"*51}, {"voice":"longanhuan_v3.1"}, {"rate":2.1}, {"language":"other"}):
            assert owner.patch(url+"/configuration",json={**data,"tts_parameters":bad}).status_code == 422
        saved = owner.patch(url+"/configuration",json=data)
        assert saved.is_success, saved.text
        assert saved.json()["tts_parameters"] == tts_values
        assert owner.get(url+"/defaults").json()["defaults"]["asr_parameters"] == asr_values
        sdk = owner.post(url+"/keys", json={"name":"sdk"}).json()["secret"]
        proxy = stack.enter_context(TestClient(create_app(cfg)))
        with proxy.websocket_connect("/v1/realtime", headers={"Authorization":"Bearer "+sdk}) as client:
            client.send_json({"type":"session.update","session":{}})
            updated = client.receive_json()
            assert updated["type"] == "session.updated"
            assert "fixture-new" not in json.dumps(updated)
        route, voice_route, params = received[0]
        assert params == tts_values
        assert route["model_id"] == ASR and voice_route["model_id"] == TTS
        assert route["parameters"] == {**asr_values,"disfluency_removal_enabled":False}
        assert proxy.post(ASR_PATH, json=route).status_code == 401
        recognition = proxy.post(ASR_PATH, json=route, headers=ASR_AUTH)
        assert recognition.is_success, recognition.text
        config = ASRConfig(**recognition.json()["config"])
        assert config.base_url == ROOT and config.parameters == route["parameters"]
        resolved = proxy.post("/internal/omniduplex/api-tts/resolve", json=voice_route,
                              headers={"Authorization":"Bearer "+TTS_TOKEN})
        assert resolved.is_success, resolved.text
        env = resolved.json()["config"]["env"]
        assert env["OMNI_TTS_API_ENDPOINT"] == "wss://cn-beijing.maas.qianwenaiapi.com/api-ws/v1/inference"
        assert settings_from_config(env)[0].model == TTS
        assert env["OMNI_TTS_API_KEY"] == config.api_key == "fixture-new"
        local = owner.patch(url+"/configuration", json={"version":saved.json()["version"],
                            "asr_model_id":None, "tts_model_id":None, "defaults":{}})
        assert local.is_success, local.text
        assert not local.json()["tts_parameters"]
        assert not owner.get(url+"/defaults").json()["defaults"].get("asr_parameters")
