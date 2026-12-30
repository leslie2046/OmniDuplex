import asyncio
from types import SimpleNamespace

import httpx

from app.api_binding import LOCAL_LLM
from app.config import InferenceMonitor
from app.inference_runtime import probe
from app.model_display import local_models, model_label
from app.protocol import LOCAL_MODELS_FIELD
from app.model_inventory import LocalInventoryReader, common_models
from app.protocol import to_public
from app.session_history import ConnectionParameters, confirm_local_models, confirm_local_parameters, snapshot


def test_proven_history_stores_provider_and_model_without_changing_route_or_legacy_data():
    hosted = SimpleNamespace(id="api-llm", model_id="DeepSeek/deepseek-v4", provider_name="DeepSeek")
    local_api_placeholder = SimpleNamespace(id=LOCAL_LLM, model_id="local", provider_name="本地推理")
    grant = SimpleNamespace(binding=hosted, asr_binding=None, tts_binding=None, tts_profile=None)
    saved = snapshot({}, grant)
    assert saved["llm"] == "DeepSeek/deepseek-v4"
    confirm_local_models(saved, {"llm":"Qwen/not-used", "asr":"Qwen/ASR-custom", "tts":"/mnt/private/checkpoint"}, grant)
    assert saved["model_names"] == {"llm":"DeepSeek / deepseek-v4", "asr":"Qwen / ASR-custom"}
    grant.binding = local_api_placeholder
    first = snapshot({}, grant)
    assert first["llm"] is None
    confirm_local_models(first, {"llm":"Qwen/LLM-on-this-head", "tts":"local-voice"}, grant)
    assert first["model_names"] == {"llm":"Qwen / LLM-on-this-head","tts":"本地推理 / local-voice"}
    old = ConnectionParameters.model_validate({k:v for k,v in first.items() if k!="model_names"})
    assert old.model_names is None
    assert LOCAL_MODELS_FIELD not in to_public('{"type":"session.updated","session":{"omniduplex_local_models":{"llm":"Qwen/A"}}}')
    assert local_models({"asr":"od_sk_credential","judge":"https://private","llm":"a/../../../secret"}) == {}
    assert model_label("硅基流动","Qwen/Qwen3-ASR-1.7B") == "硅基流动 / Qwen/Qwen3-ASR-1.7B"


def test_local_acknowledgement_records_effective_parameters_without_guessing_or_overwriting_api():
    grant = SimpleNamespace(model="cascade", binding=None, asr_binding=None, tts_binding=None, tts_profile=None)
    missing = snapshot({}, grant)
    assert missing["speaker"] is None and missing["temperature"] is None
    confirm_local_parameters(missing, {"tts_parameters":{"tts_speaker":"actual-voice"}, "temperature":0.0}, grant)
    assert missing["speaker"] == "actual-voice" and missing["temperature"] == 0.0
    for invalid in (None, True, -1, 3, float("nan"), float("inf"), "0.7"):
        confirm_local_parameters(missing, {"tts_parameters":{}, "temperature":invalid}, grant)
        assert missing["speaker"] == "actual-voice" and missing["temperature"] == 0.0
    explicit = snapshot({"temperature":0.4,"extra_body":{"tts_speaker":"requested"}}, grant)
    confirm_local_parameters(explicit, {"tts_parameters":{"tts_speaker":"accepted"}, "temperature":0.3}, grant)
    assert explicit["speaker"] == "accepted" and explicit["temperature"] == 0.3
    hosted = SimpleNamespace(id="provider", model_id="remote", provider_name="Fixture")
    grant.binding = grant.tts_binding = hosted
    api = snapshot({"temperature":0.8}, grant)
    api["speaker"] = "provider-voice"
    confirm_local_parameters(api, {"tts_parameters":{"tts_speaker":"local"}, "temperature":0.2}, grant)
    assert api["speaker"] == "provider-voice" and api["temperature"] == 0.8
    grant.model, grant.binding, grant.tts_binding = "minicpm-o", None, None
    e2e = snapshot({}, grant)
    confirm_local_parameters(e2e, {"tts_parameters":{"tts_speaker":"local"}, "temperature":0.2}, grant)
    assert e2e["speaker"] is None and e2e["temperature"] is None

def test_pools_report_only_consensus_and_exact_route(monkeypatch):
    assert common_models(("a","b"), {"a":{"asr":"Qwen/A","llm":"Qwen/L1"},"b":{"asr":"Qwen/A","llm":"Qwen/L2"}}) == {"asr":"Qwen/A"}
    assert common_models(("a","missing"), {"a":{"asr":"Qwen/A"}}) == {}
    routes = {"local":SimpleNamespace(gateway_upstream="ws://head/v1/realtime", service="cascade",endpoint="http://agent/snap",profile="cascade_judge_9b"),
              "hosted":SimpleNamespace(gateway_upstream="ws://managed/v1/realtime", service="cascade",endpoint="http://agent/hosted",profile="cascade_judge_9b")}
    cfg = SimpleNamespace(inference_monitors=routes, upstreams_for=lambda s:("ws://head/v1/realtime",) if s=="cascade" else (),api_upstreams=lambda:("ws://managed/v1/realtime",))
    calls=[]
    async def mock(name, monitor, client, *, include_local_models=False):
        assert include_local_models
        calls.append(name)
        return SimpleNamespace(status="ok",snapshot=SimpleNamespace(native_readiness=SimpleNamespace(
            warmup_pending=False,local_models={"llm":"Qwen/"+name})))
    monkeypatch.setattr("app.model_inventory.probe",mock)
    async def verify():
        reader=LocalInventoryReader(cfg)
        result=await reader.get()
        assert result.cascade.local=={"llm":"Qwen/local"} and result.cascade.managed=={"llm":"Qwen/hosted"}
        assert (await reader.get()).cascade.local==result.cascade.local
        assert calls==["local","hosted"]
        cfg.upstreams_for=lambda s:("ws://unmapped/v1/realtime",)
        assert (await reader.get()).cascade.local=={}
    asyncio.run(verify())


def test_old_monitor_uses_legacy_snapshot_path_when_metadata_opt_in_unknown():
    monitor=InferenceMonitor(service="cascade",profile="cascade_judge_9b",endpoint="http://node/v1/monitor/snapshot",allow_http=True,token="a"*32)
    requests=[]
    def get(request):
        requests.append(str(request.url))
        return httpx.Response(404)
    async def verify():
        async with httpx.AsyncClient(transport=httpx.MockTransport(get)) as client:
            assert (await probe("node",monitor,client,include_local_models=True)).status=="unreachable"
    asyncio.run(verify())
    assert requests==["http://node/v1/monitor/snapshot?local_models=1","http://node/v1/monitor/snapshot"]


def test_gateway_persists_first_ack_local_names_but_keeps_public_wire_unchanged(monkeypatch):
    import json
    from pydantic import SecretStr
    from app.gateway import Grant, relay
    from app.protocol import NATIVE_MODELS

    stored = []
    seen = []
    class Trace:
        def __init__(self, *_args, **_kwargs):
            pass
        def enqueue(self, record):
            stored.append(record)
        def observe(self, *_args):
            pass
        def drain(self):
            return []
        def drain_latency(self):
            return []
        async def close(self):
            pass

    class Upstream:
        def __init__(self):
            self.acks = asyncio.Queue()
        async def send(self, raw):
            request=json.loads(raw)
            assert request["session"]["model"] == NATIVE_MODELS["cascade"]
            index=self.acks.qsize()
            await self.acks.put(json.dumps({"type":"session.updated","session":{
                "model":request["session"]["model"], LOCAL_MODELS_FIELD:{"llm":f"Qwen/Connect-{index}"},
                "temperature":0.7, "tts_parameters":{"tts_speaker":"actual-voice"},
            }}))
        def __aiter__(self):
            return self
        async def __anext__(self):
            return await self.acks.get()

    class Socket:
        def __init__(self):
            self.sent=False
            self.closed=asyncio.Event()
        async def receive(self):
            if not self.sent:
                self.sent=True
                return {"type":"websocket.receive","text":'{"type":"session.update","session":{"model":"cascade"}}'}
            await self.closed.wait()
            return {"type":"websocket.disconnect"}
        async def send_text(self, raw):
            seen.append(json.loads(raw))
            self.closed.set()

    cfg = SimpleNamespace(cascade_route_secret=SecretStr(""), cascade_managed_upstream=None,
                          upstreams_for=lambda _model: ("ws://head/v1/realtime",),
                          mcp_executor_enabled=False, shared_cascade=False)
    grant=Grant("new-session",1,"app",1,"cascade","ws://head/v1/realtime",None,None)
    monkeypatch.setattr("app.gateway.TraceWriter",Trace)
    async def verify():
        assert await asyncio.wait_for(relay(Socket(), Upstream(), None, cfg, grant), timeout=1) == ("client_closed",1000)
    asyncio.run(verify())
    assert stored[0][1]["model_names"]=={"llm":"Qwen / Connect-0"}
    assert stored[0][1]["temperature"]==0.7 and stored[0][1]["speaker"]=="actual-voice"
    assert seen==[{"type":"session.updated","session":{"model":"cascade","temperature":0.7,"tts_parameters":{"tts_speaker":"actual-voice"}}}]


def test_application_inventory_only_exposes_public_names_to_active_users(monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    from app.apps import router
    from app.model_display import LocalModelInventory, ModelRoutes

    state = {"status": "active"}
    def current():
        if state["status"] is None:
            raise HTTPException(401, "sign_in_required")
        return SimpleNamespace(status=state["status"])
    async def names(_self):
        return LocalModelInventory(cascade=ModelRoutes(local={"asr":"Qwen/Actual-ASR"}))
    monkeypatch.setattr("app.apps.LocalInventoryReader.get",names)
    api=FastAPI()
    api.include_router(router(lambda: None, current, SimpleNamespace()))
    with TestClient(api) as client:
        path="/api/me/apps/local-models"
        assert client.get(path).json()["cascade"]["local"]=={"asr":"Qwen/Actual-ASR"}
        for state["status"] in ("pending","disabled"):
            assert client.get(path).status_code==403
        state["status"]=None
        assert client.get(path).status_code==401
