"""Every API TTS adapter's actual WS wire sequence, loopback only."""
import asyncio
import base64
import json
import struct
import os
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

from websockets.asyncio.server import serve
from omniduplex_native.api_tts import ADAPTERS, ResponseTTS, TTSTiming, settings_from_config
from omniduplex_native.api_tts_connections import SessionConnections, connection_scope
from omniduplex_native.api_tts_preconnect import prepare, preconnect_mode

CASES = [
    ("qwen_realtime", "qwen3-tts-flash-realtime", [], ["session.update", "input_text_buffer.append", "session.finish"]),
    ("qwen_audio", "qwen-audio-3.1-tts-flash", [], ["run-task", "continue-task", "finish-task"]),
    ("qwen_audio", "qwen-audio-4-tts", [], ["run-task", "continue-task", "finish-task"]),
    ("cosyvoice", "cosyvoice-v3-flash", [], ["run-task", "continue-task", "finish-task"]),
    ("minimax", "speech-2.8-turbo", [], ["task_start", "task_continue", "task_finish"]),
    ("xfyun_clone", "x5_clone", [], [0, 2]),
    ("xfyun_clone", "x6_clone", [], [2]),
    ("volcengine", "seed-icl-2.0", [1], [1, 100, 200, 102]),
    ("volcengine_seed3", "doubao-seed-tts-3.0", ["init"], ["init", "text", "flush"]),
    ("vllm", "fixture-model", [], ["session.config", "input.text", "input.done"]),
]
PCM = b"\x01\x02"


def env_for(provider, model):
    env = {"OMNI_TTS_API_PROVIDER": provider, "OMNI_TTS_API_MODEL": model,
           "OMNI_TTS_API_KEY": "fixture-key", "OMNI_TTS_API_VOICE": "fixture-voice",
           "OMNI_TTS_API_BASE_URL": "http://127.0.0.1:8000/v1"}
    if model == "qwen-audio-4-tts":
        env.update(OMNI_TTS_API_ENDPOINT="wss://cn-beijing.maas.qianwenaiapi.com/api-ws/v1/inference",
                   OMNI_TTS_API_VOICE="longanhuan_v4")
    if provider == "xfyun_clone":
        env.update(OMNI_TTS_API_APP_ID="fixture-app", OMNI_TTS_API_SECRET="fixture-secret")
    return env


def fixture(provider, frames):
    async def handler(ws):
        trace = []
        frames.append(trace)
        async def emit(**event):
            await ws.send(json.dumps(event))
        if provider == "qwen_realtime":
            await emit(type="session.created")
        elif provider == "minimax":
            await emit(event="connected_success", base_resp={"status_code": 0})
        async for raw in ws:
            if provider == "volcengine":
                event, = struct.unpack_from(">I", raw, 4)
                trace.append(event)
                if event == 1:
                    sid = b"connection-fixture"
                else:
                    n, = struct.unpack_from(">I", raw, 8)
                    sid = raw[12:12+n]
                if event == 2:
                    break  # FinishConnection is normal cleanup, not synthesis.
                result = {1: 50, 100: 150, 200: 352, 102: 152}.get(event)
                if result is None:
                    break
                payload = PCM if result == 352 else b"{}"
                await ws.send((b"\x11\xb4\x00\x00" if result == 352 else b"\x11\x94\x10\x00")
                              + struct.pack(">II",result,len(sid)) + sid
                              + struct.pack(">I",len(payload)) + payload)
                continue
            data = json.loads(raw)
            kind = data.get("type") or data.get("event")
            if provider in {"qwen_audio", "cosyvoice"}:
                header = data["header"]
                kind = header["action"]
                trace.append(kind)
                if kind == "continue-task":
                    await ws.send(PCM)
                else:
                    await emit(header={"event": {"run-task":"task-started","finish-task":"task-finished"}[kind],
                                       "task_id":header["task_id"]})
            elif provider == "xfyun_clone":
                status = data["header"]["status"]
                trace.append(status)
                payload = data["payload"]["text"]["text"]
                await emit(header={"code":0,"sid":"fixture","status":status},
                           payload={"audio":{"audio":base64.b64encode(PCM).decode() if payload else ""}})
            elif provider == "qwen_realtime":
                trace.append(kind)
                if kind == "session.update":
                    await emit(type="session.updated")
                elif kind == "input_text_buffer.append":
                    await emit(type="response.audio.delta",delta=base64.b64encode(PCM).decode())
                elif kind == "session.finish":
                    await emit(type="session.finished")
            elif provider == "minimax":
                trace.append(kind)
                if kind == "task_start":
                    await emit(event="task_started")
                elif kind == "task_continue":
                    await emit(event="task_continued",is_final=True,data={"audio":PCM.hex()})
                elif kind == "task_finish":
                    await emit(event="task_finished")
            elif provider == "vllm":
                trace.append(kind)
                if kind == "input.text":
                    await emit(type="audio.start",format="pcm",utterance_index=0,sentence_index=0)
                    await ws.send(PCM)
                elif kind == "input.done":
                    await emit(type="audio.done",utterance_index=0,sentence_index=0,total_bytes=len(PCM))
                    await emit(type="session.done",utterance_index=0,total_sentences=1)
                elif kind == "session.close":
                    break
            elif provider == "volcengine_seed3":
                trace.append(kind)
                if kind == "init":
                    await emit(event="ready",session_id="fixture")
                elif kind == "text":
                    await emit(event="audio",audio=base64.b64encode(PCM).decode())
                elif kind in {"flush","close"}:
                    await emit(event="final",is_final=True,reason="TTS_STREAM_FINAL_REASON_"+kind.upper().replace("FLUSH","FLUSHED").replace("CLOSE","CLOSED"))
    return handler


class ProviderPreconnectTest(IsolatedAsyncioTestCase):
    async def test_each_adapter_preconnects_no_synthesis_and_borrows_once(self):
        for provider,model,prepared,expected in CASES:
            with self.subTest(provider=provider,model=model), patch.dict(os.environ,{},clear=True):
                frames=[]
                async with serve(fixture(provider,frames),"127.0.0.1",0) as server:
                    env=env_for(provider,model)
                    profile,*opts=settings_from_config(env)
                    profile=replace(profile,endpoint=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/speech")
                    route={"route":"odt_"+"a"*60,"connection_ref":"tts:fixture","model_id":model}
                    resolver=NS(select=AsyncMock(return_value=((profile,*opts),env,[opts[0]])))
                    app=NS(state=NS(resolver_cache=None,resolver_http=None,http=None))
                    con=SessionConnections()
                    try:
                        self.assertEqual(await con.preconnect("session",lambda:prepare(app,resolver,route,{},con)),"ready")
                        await asyncio.sleep(.01)
                        self.assertEqual(frames,[prepared])
                        # Actual Worker performs another authority check, then invokes take with fresh scope.
                        selected, actual_env, _ = await resolver.select(route,None)
                        profile,voice,language,instruct,*_=selected
                        lease=con.begin("session")
                        await con.take(lease,profile.name,connection_scope(route,profile,voice,language,instruct,actual_env),
                            speculative_scope=connection_scope(route,profile,voice,language,instruct,actual_env,speculative=True))
                        timing=TTSTiming()
                        adapter=ADAPTERS[provider](profile,voice,language,instruct,lease.pool,env=actual_env,managed=True,reuse_meta=lease.meta)
                        response=ResponseTTS(adapter,timing=timing)
                        pcm=[]
                        async def audio(value):
                            pcm.append(value)
                        async def metric(*_,**__):
                            pass
                        response.start(audio=audio,metric=metric)
                        await response.append_text("测试")
                        await response.send_eof()
                        await asyncio.wait_for(response.worker,2)
                        await con.finish(lease,True)
                        self.assertEqual(b"".join(pcm),PCM)
                        self.assertEqual(frames,[expected])
                        self.assertIs(timing.preconnected,True)
                        self.assertIs(timing.reused,True)
                        self.assertEqual(resolver.select.await_count,2)
                        if not profile.session_reuse:
                            self.assertNotIn("session",con.idle)
                            # A subsequent turn isn't allowed to borrow the spent non-reusable socket.
                            next_lease=con.begin("session")
                            await con.take(next_lease,provider,connection_scope(route,profile,voice,language,instruct,actual_env))
                            self.assertFalse(next_lease.pool)
                            await con.finish(next_lease,False)
                    finally:
                        await con.shutdown()

    async def test_qwen_audio_platform_switch_retires_bailian_preconnect(self):
        from websockets.asyncio.client import connect

        model = "qwen-audio-4-tts"
        route = {"route":"odt_" + "d"*60, "connection_ref":"tts:fixture", "model_id":model}
        app = NS(state=NS(resolver_cache=None, resolver_http=None, http=None))
        hosts = ("dashscope.aliyuncs.com", "ws-test.cn-beijing.maas.aliyuncs.com",
                 "cn-beijing.maas.qianwenaiapi.com")
        endpoints = [f"wss://{host}/api-ws/v1/inference" for host in hosts]
        opened, frames = [], []
        con = SessionConnections()
        async with serve(fixture("qwen_audio", frames), "127.0.0.1", 0) as server:
            def loopback(uri, **kwargs):
                opened.append(uri)
                self.assertEqual(kwargs["additional_headers"]["Authorization"], "Bearer fixture-key")
                return connect(f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}", **kwargs)

            with (patch.dict(os.environ, {}, clear=True),
                  patch("omniduplex_native.qianwen_api.AudioConnect", loopback),
                  patch("omniduplex_native.api_tts.connect", side_effect=AssertionError("Unexpected endpoint"))):
                try:
                    for old, new in zip(endpoints, endpoints[1:]):
                        env = dict(env_for("qwen_audio", model), OMNI_TTS_API_ENDPOINT=old)
                        selected = settings_from_config(env)
                        resolver = NS(select=AsyncMock(return_value=(selected, env, [selected[1]])))
                        result = await con.preconnect("session", lambda: prepare(app, resolver, route, {}, con))
                        self.assertEqual(result, "ready")
                        changed = dict(env, OMNI_TTS_API_ENDPOINT=new)
                        profile, voice, language, instruct, *_ = settings_from_config(changed)
                        args = (route, profile, voice, language, instruct, changed)
                        lease = con.begin("session")
                        await con.take(lease, profile.name, connection_scope(*args),
                                       speculative_scope=connection_scope(*args, speculative=True))
                        self.assertFalse(lease.pool)
                        await con.finish(lease, False)
                finally:
                    await con.shutdown()
        self.assertEqual(opened, endpoints[:2])
        self.assertEqual(frames, [[], []])

    async def test_transport_ttl_and_credential_or_voice_change_discard(self):
        with patch.dict(os.environ,{},clear=True):
            env=env_for("qwen_audio","qwen-audio-3.1-tts-flash")
            profile,*opts=settings_from_config(env)
            frames=[]
            async with serve(fixture("qwen_audio",frames),"127.0.0.1",0) as server:
                profile=replace(profile,endpoint=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/speech")
                voice,language,instruct,*_=opts
                route={"route":"odt_"+"b"*60,"connection_ref":"tts:fixture","model_id":profile.model}
                resolver=NS(select=AsyncMock(return_value=((profile,*opts),env,[voice])))
                app=NS(state=NS(resolver_cache=None,resolver_http=None,http=None))
                now=[0.]
                con=SessionConnections(now=lambda:now[0])
                try:
                    for case in ("credential","voice","ttl"):
                        self.assertEqual(await con.preconnect(case,lambda:prepare(app,resolver,route,{},con)),"ready")
                        if case=="ttl": now[0]+=5
                        actual_env={**env,"OMNI_TTS_API_KEY":"rotated"} if case=="credential" else env
                        actual_voice="different" if case=="voice" else voice
                        lease=con.begin(case)
                        await con.take(lease,profile.name,connection_scope(route,profile,actual_voice,language,instruct,actual_env),
                                speculative_scope=connection_scope(route,profile,actual_voice,language,instruct,actual_env,speculative=True))
                        self.assertFalse(lease.pool)
                        await con.finish(lease,False)
                    self.assertIsNone(preconnect_mode(replace(profile,transport="http")))
                finally:
                    await con.shutdown()
                self.assertEqual(frames,[[],[],[]])

    async def test_worker_five_transport_preconnects_and_fresh_authority(self):
        import httpx
        import uvicorn
        from websockets.asyncio.client import connect
        from omniduplex_native.api_tts_worker import create_app
        from omniduplex_native.tts_performance import WS_PRECONNECTED
        provider,model="minimax","speech-2.8-turbo"
        env=env_for(provider,model)
        frames=[]
        async with serve(fixture(provider,frames),"127.0.0.1",0) as service:
            profile,*opts=settings_from_config(env)
            profile=replace(profile,endpoint=f"ws://127.0.0.1:{service.sockets[0].getsockname()[1]}/speech")
            route={"route":"odt_"+"c"*60,"connection_ref":"tts:fixture","model_id":model}
            resolver=NS(select=AsyncMock(return_value=((profile,*opts),env,[opts[0]])))
            app=create_app(resolver,max_concurrent=5)
            with patch.dict(os.environ,{"OMNI_TTS_PRECONNECT":"1","OMNI_OTEL_ENABLED":"0"},clear=True):
                server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=0,log_level="critical"))
                task=asyncio.create_task(server.serve())
                try:
                    async with asyncio.timeout(3):
                        while not server.started:
                            await asyncio.sleep(.01)
                    port=server.servers[0].sockets[0].getsockname()[1]
                    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",trust_env=False) as http:
                        async def pre(i):
                            r=await http.post("/session/preconnect",json={"session":str(i),"route":route,"parameters":{}})
                            self.assertEqual(r.status_code,204)
                        await asyncio.gather(*(pre(i) for i in range(5)))
                        self.assertEqual(frames,[[]]*5)
                        async def synth(i,expected):
                            async with connect(f"ws://127.0.0.1:{port}/synthesize",proxy=None) as ws:
                                await ws.send(json.dumps({"session":str(i),"route":route,"text":"测试","done":True}))
                                self.assertEqual(await ws.recv(),PCM)
                                terminal=json.loads(await ws.recv())
                                self.assertTrue(terminal["done"])
                                self.assertIs(terminal["timings"][WS_PRECONNECTED],expected)
                        await asyncio.gather(*(synth(i,True) for i in range(5)))
                        self.assertEqual(resolver.select.await_count,10)
                        self.assertEqual(frames,[["task_start","task_continue","task_finish"]]*5)
                        # MiniMax still uses a new WS on the next ordinary turn.
                        await synth(0,False)
                        self.assertEqual(len(frames),6)
                        # Old preconnect may not authorize a newer real request.
                        await pre(9)
                        resolver.select.side_effect=ValueError("revoked")
                        async with connect(f"ws://127.0.0.1:{port}/synthesize",proxy=None) as ws:
                            await ws.send(json.dumps({"session":"9","route":route,"text":"测试","done":True}))
                            self.assertIn("error",json.loads(await ws.recv()))
                        self.assertEqual(frames[-1],[])
                finally:
                    server.should_exit=True
                    await asyncio.wait_for(task,4)
