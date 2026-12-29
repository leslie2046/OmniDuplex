import asyncio
import base64
import json
from datetime import timedelta
from threading import Thread

import pytest
from sqlalchemy import create_engine,select
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app import native_probes as probes
from app.config import InferenceMonitor,StageControlConnection
from app.models import Audit,NativeProbe
from app.protocol import NATIVE_MODELS
from tests.test_access import setup,signin


@pytest.mark.parametrize("mode,case,expected",[
    ("text","ok","ok"),("text_audio","ok","ok"),("text","wrong","unexpected_text"),
    ("text_audio","no_audio","missing_audio"),("text_audio","bad_audio","invalid_event"),
    ("text","failed","incomplete"),("text","error","native_error")])
def test_actual_generation_protocol(mode,case,expected):
    def upstream(ws):
        assert "authorization" not in ws.request.headers
        assert "cookie" not in ws.request.headers
        initial=json.loads(ws.recv())
        assert initial["type"]=="session.update"
        assert initial["session"]["model"]==NATIVE_MODELS["cascade"]
        assert initial["session"]["tools"]==[]
        assert initial["session"]["extra_body"]["auto_response"] is False
        ws.send(json.dumps({"type":"session.created"}))
        turn=json.loads(ws.recv())
        assert turn["type"]=="conversation.item.create"
        marker=turn["item"]["content"][0]["text"].split()[-1]
        assert marker.startswith("OD")
        assert json.loads(ws.recv())["type"]=="response.create"
        if case=="error":
            ws.send(json.dumps({"type":"error","error":{"message":"private backend detail"}}))
            return
        text="different" if case=="wrong" else marker
        ws.send(json.dumps({"type":"response.output_text.delta","delta":text}))
        if mode=="text_audio" and case!="no_audio":
            data="!!!" if case=="bad_audio" else base64.b64encode(bytes(320)).decode()
            ws.send(json.dumps({"type":"response.output_audio.delta","delta":data}))
        ws.send(json.dumps({"type":"response.done","response":{"status":"failed" if case=="failed" else "completed"}}))
    with serve(upstream,"127.0.0.1",0) as server:
        thread=Thread(target=server.serve_forever,daemon=True)
        thread.start()
        try:
            port=server.socket.getsockname()[1]
            result=asyncio.run(probes.generate(f"ws://127.0.0.1:{port}/v1/realtime",NATIVE_MODELS["cascade"],mode))
            assert result.code==expected
            if expected=="ok":
                assert result.ttft_ms is not None and result.total_ms>=result.ttft_ms
                assert (result.ttfa_ms is not None)==(mode=="text_audio")
        finally:
            server.shutdown()
            thread.join(3)


def test_probe_maintenance_and_durable_guard(setup,monkeypatch):
    endpoint="ws://head.internal:8090/v1/realtime"
    setup.cascade_upstream=endpoint
    setup.inference_monitors={"host-a":InferenceMonitor(service="cascade",profile="cascade_judge_9b",
        endpoint="https://monitor.internal/v1/monitor/snapshot",token="m"*48,gateway_upstream=endpoint)}
    setup.stage_controls={"host-a":StageControlConnection(endpoint="https://control.internal/v1/control",token="c"*48)}
    admin=signin(setup,"owner")
    other=signin(setup,"owner")
    member=signin(setup,"member")
    engine=create_engine(setup.database_url.get_secret_value())
    root=probes.ROOT
    path=root+"/host-a"
    maintenance="/api/admin/inference/maintenance/instances/host-a"
    body={"id":"1"*32,"mode":"text_audio","confirm":True}
    calls=[]
    async def generate(target,model,mode):
        calls.append((target,model,mode))
        with Session(engine) as db:
            row=db.scalar(select(NativeProbe))
            assert row.id==body["id"] and row.state=="running"
            assert probes.probe_running(db,setup)
        # An independent request cannot resume or restart while the probe is active.
        def concurrent():
            assert other.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).json()["detail"]=="probe_in_progress"
            stage_body=dict(id="2"*32,monitor_id="host-a",service="asr",replica="a"*12,
                started_at="2026-01-01T00:00:00+00:00",confirm=True)
            assert other.post("/api/admin/inference/stage-operations",json=stage_body).json()["detail"]=="probe_in_progress"
            replay=other.post(path,json=body)
            assert replay.status_code==200 and replay.json()["state"]=="running"
        await asyncio.to_thread(concurrent)
        return probes.Result("ok",12,25,50)
    monkeypatch.setattr(probes,"generate",generate)
    try:
        assert member.get(root).status_code==403
        assert member.post(path,json=body).status_code==403
        assert admin.post(path,json={**body,"prompt":"override"}).status_code==422
        assert admin.post(path,json=body,headers={"x-csrf-token":"wrong"}).status_code==403
        assert admin.post(path,json=body).json()["detail"]=="maintenance_draining"
        assert admin.patch(maintenance,json={"paused":True,"version":0,"confirm":True}).status_code==200
        response=admin.post(path,json=body)
        assert response.status_code==200,response.text
        result=response.json()
        assert result["state"]=="passed" and result["ttft_ms"]==12 and result["ttfa_ms"]==25
        assert admin.get(root).json()==[result]
        assert admin.post(path,json=body).json()==result
        assert len(calls)==1
        assert admin.post(path,json={**body,"mode":"text"}).json()["detail"]=="idempotency_conflict"
        assert admin.post(path,json={**body,"id":"3"*32}).json()["detail"]=="probe_cooldown"
        assert "head.internal" not in response.text
        with Session(engine) as db:
            assert len(list(db.scalars(select(Audit).where(Audit.action.in_(("inference.probe.request","inference.probe.observe"))))))==2
        # A worker interruption has an explicit unknown outcome, not a pass.
        with Session(engine) as db,db.begin():
            row=db.scalar(select(NativeProbe))
            row.state="running"
            row.deadline=probes.database_now(db)-timedelta(seconds=1)
        assert admin.get(root).json()[0]["state"]=="unknown"
        assert admin.patch(maintenance,json={"paused":False,"version":1,"confirm":True}).status_code==200
    finally:
        engine.dispose()
