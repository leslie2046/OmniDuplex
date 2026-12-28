"""READY-only speculative connections: real loopback WS, no vendor requests."""
import asyncio
import base64
from dataclasses import replace
import json
import os
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

import httpx
from websockets.asyncio.server import serve
from omniduplex_native.api_tts import ADAPTERS, ResponseTTS, TTSTiming, settings_from_config
from omniduplex_native.api_tts_connections import SessionConnections, connection_scope
from omniduplex_native.api_tts_preconnect import enabled, prepare, endpoint
from omniduplex_native.api_tts_profile import voice_profile
from omniduplex_native.tts_performance import WS_PRECONNECTED, WS_REUSED, from_worker
from test_volcengine_seed3 import ENV

ROUTE={"route":"odt_"+"a"*60,"connection_ref":"tts:fixture","model_id":ENV["OMNI_TTS_API_MODEL"]}

class PreconnectTests(unittest.IsolatedAsyncioTestCase):
    async def test_five_ready_and_two_turns_then_close_no_dummy_text(self):
        frames=[]
        closed=0
        async def provider(ws):
            nonlocal closed
            events=[]
            frames.append(events)
            try:
                async for raw in ws:
                    e=json.loads(raw)
                    events.append(e["event"])
                    if e["event"]=="init":
                        await ws.send('{"event":"ready","session_id":"fixture"}')
                    elif e["event"]=="text":
                        await ws.send(json.dumps({"event":"audio","audio":base64.b64encode(b"\x01\x02").decode()}))
                    elif e["event"]=="flush":
                        await ws.send('{"event":"final","is_final":true,"reason":"TTS_STREAM_FINAL_REASON_FLUSHED"}')
                    elif e["event"]=="close":
                        await ws.send('{"event":"final","is_final":true,"reason":"TTS_STREAM_FINAL_REASON_CLOSED"}')
            finally:
                closed+=1
        async with serve(provider,"127.0.0.1",0) as server:
            profile,*opts=settings_from_config(ENV)
            profile=replace(profile,endpoint=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
            resolved=(profile,*opts)
            resolver=NS(select=AsyncMock(return_value=(resolved,ENV,[opts[0]])))
            app=NS(state=NS(resolver_cache=None,resolver_http=None,http=None))
            con=SessionConnections()
            try:
                outcomes=await asyncio.gather(*(con.preconnect(str(i),lambda:prepare(app,resolver,ROUTE,{},con),limit=5)
                                               for i in range(5)))
                self.assertEqual(outcomes,["ready"]*5)
                self.assertEqual(frames,[["init"]]*5)
                self.assertEqual(resolver.select.await_count,5)
                async def one(session,first):
                    lease=con.begin(session)
                    selected,env,voices=await resolver.select(ROUTE,None)
                    p,v,l,instruct,*_=selected
                    await con.take(lease,p.name,connection_scope(ROUTE,p,v,l,instruct,env))
                    timing=TTSTiming()
                    a=ADAPTERS[p.name](p,v,l,instruct,lease.pool,env=env,managed=True,reuse_meta=lease.meta)
                    out=[]
                    async def audio(pcm):out.append(pcm)
                    async def metric(*a,**kw):pass
                    speech=ResponseTTS(a,timing=timing);speech.start(audio=audio,metric=metric)
                    await speech.append_text("您好。")
                    await speech.send_eof()
                    await speech.worker
                    await con.finish(lease,True)
                    self.assertEqual(out,[b"\x01\x02"])
                    self.assertIs(from_worker(timing)[WS_PRECONNECTED],first)
                    self.assertIs(from_worker(timing)[WS_REUSED],True)
                for first in (True,False):
                    await asyncio.gather(*(one(str(i),first) for i in range(5)))
                self.assertEqual(len(frames),5)
                self.assertEqual(resolver.select.await_count,15)
                self.assertTrue(all(f==["init","text","flush","text","flush"] for f in frames))
            finally:
                await con.shutdown()
            await asyncio.sleep(0)
            self.assertTrue(all(f[-1]=="close" for f in frames))


    async def test_worker_endpoint_and_real_foreground_authority(self):
        import uvicorn
        from websockets.asyncio.client import connect
        from omniduplex_native.api_tts_worker import create_app
        frames=[]
        async def provider(ws):
            events=[];frames.append(events)
            async for raw in ws:
                event=json.loads(raw);events.append(event["event"])
                if event["event"]=="init":
                    await ws.send('{"event":"ready","session_id":"s"}')
                elif event["event"]=="text":
                    await ws.send('{"event":"audio","audio":"AQI="}')
                elif event["event"]=="flush":
                    await ws.send('{"event":"final","is_final":true,"reason":"TTS_STREAM_FINAL_REASON_FLUSHED"}')
                elif event["event"]=="close":
                    await ws.send('{"event":"final","is_final":true,"reason":"TTS_STREAM_FINAL_REASON_CLOSED"}')
        async with serve(provider,"127.0.0.1",0) as service:
            p,*opts=settings_from_config(ENV)
            p=replace(p,endpoint=f"ws://127.0.0.1:{service.sockets[0].getsockname()[1]}")
            resolver=NS(select=AsyncMock(return_value=((p,*opts),ENV,[opts[0]])))
            app=create_app(resolver,max_concurrent=5)
            with patch.dict(os.environ,{"OMNI_TTS_SEED3_PRECONNECT":"1","OMNI_OTEL_ENABLED":"0"}):
                server=uvicorn.Server(uvicorn.Config(app,host="127.0.0.1",port=0,log_level="critical"))
                task=asyncio.create_task(server.serve())
                try:
                    async with asyncio.timeout(3):
                        while not server.started:
                            await asyncio.sleep(.01)
                    port=server.servers[0].sockets[0].getsockname()[1]
                    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",trust_env=False) as http:
                        async def pre(i):
                            r=await http.post("/session/preconnect",json={"session":str(i),"route":ROUTE,"parameters":{}})
                            self.assertEqual(r.status_code,204)
                        await asyncio.gather(*(pre(i) for i in range(5)))
                        self.assertEqual(frames,[["init"]]*5)
                        async def synth(i,expected):
                            async with connect(f"ws://127.0.0.1:{port}/synthesize",proxy=None) as ws:
                                await ws.send(json.dumps({"session":str(i),"route":ROUTE,
                                                          "text":"您好。","done":True}))
                                self.assertEqual(await ws.recv(),b"\x01\x02")
                                terminal=json.loads(await ws.recv())
                                self.assertTrue(terminal["done"])
                                self.assertIs(terminal["timings"][WS_PRECONNECTED],expected)
                        for expected in (True,False):
                            await asyncio.gather(*(synth(i,expected) for i in range(5)))
                        self.assertEqual(resolver.select.await_count,15)
                        self.assertEqual(len(frames),5)
                        for i in range(5):
                            await http.post("/session/close",json={"session":str(i)})
                        # A revoked next actual request cannot use the ready socket.
                        await pre(9)
                        resolver.select.side_effect=ValueError("revoked")
                        async with connect(f"ws://127.0.0.1:{port}/synthesize",proxy=None) as ws:
                            await ws.send(json.dumps({"session":"9","route":ROUTE,"text":"您好。","done":True}))
                            self.assertIn("error",json.loads(await ws.recv()))
                        self.assertEqual(frames[-1],["init"])
                finally:
                    server.should_exit=True
                    await asyncio.wait_for(task,4)

    async def test_foreground_cancel_and_session_close_fence(self):
        con=SessionConnections()
        started=asyncio.Event(); done=asyncio.Event()
        async def prepare_slow():
            started.set()
            try:
                await asyncio.Future()
            finally:
                done.set()
        task=asyncio.create_task(con.preconnect("one",prepare_slow))
        await started.wait()
        lease=con.begin("one")
        await con.take(lease,"volcengine_seed3",b"new")
        await asyncio.gather(task,return_exceptions=True)
        self.assertTrue(done.is_set())
        self.assertTrue(task.cancelled())
        self.assertFalse(lease.pool)
        await con.finish(lease,False)
        started.clear();done.clear()
        task=asyncio.create_task(con.preconnect("two",prepare_slow))
        await started.wait()
        await con.close_session("two")
        self.assertTrue(task.cancelled())
        self.assertTrue(done.is_set())
        self.assertEqual(await con.preconnect("two",prepare_slow),"skipped")
        await con.shutdown()

    async def test_cancelled_speculation_cannot_block_or_republish_after_foreground(self):
        from omniduplex_native.api_tts_connections import Idle
        from websockets.protocol import State
        con=SessionConnections()
        started, cleaning, release=asyncio.Event(),asyncio.Event(),asyncio.Event()
        closed=asyncio.Event()
        class Socket:
            state=State.OPEN
            async def close(self):
                self.state=State.CLOSED
                closed.set()
        stale=Socket()
        async def prepare_slow():
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                # Simulate cancellation-resistant provider close/readback.
                cleaning.set()
                await release.wait()
                return Idle({"volcengine_seed3":stale},{"preconnected":True},
                            con.now(),con.now(),"volcengine_seed3",b"stale")
        task=asyncio.create_task(con.preconnect("one",prepare_slow))
        await started.wait()
        lease=con.begin("one")
        await asyncio.wait_for(con.take(lease,"volcengine_seed3",b"new"),.1)
        await asyncio.wait_for(cleaning.wait(),.1)
        self.assertFalse(lease.pool)
        self.assertIn("one",con.preparing)
        await con.finish(lease,False)
        # Old task can finish even after the foreground turn ended, but never
        # publish the socket or start synthesis.
        release.set()
        self.assertEqual(await task,"stale")
        self.assertTrue(closed.is_set())
        self.assertNotIn("one",con.idle)
        self.assertFalse(con.preparing)
        self.assertFalse(con.invalid_preparing)
        await con.shutdown()

    def test_server_default_enabled_and_explicit_disable(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(enabled())
        for value in ("0", "", "invalid"):
            with patch.dict(os.environ, {"OMNI_TTS_PRECONNECT": value}):
                self.assertFalse(enabled())
                self.assertFalse(enabled("volcengine_seed3"))
        with patch.dict(os.environ, {"OMNI_TTS_PRECONNECT": "1", "OMNI_TTS_SEED3_PRECONNECT": "0"}):
            self.assertTrue(enabled())
            self.assertFalse(enabled("volcengine_seed3"))
            self.assertTrue(enabled("minimax"))

    async def test_explicitly_disabled_unsupported_and_revoked_authority_no_ws(self):
        con=SessionConnections()
        resolver=NS(select=AsyncMock(side_effect=ValueError("revoked")))
        app=NS(state=NS(resolver_cache=None,resolver_http=None,http=None))
        self.assertIs(voice_profile("volcengine_seed3",ROUTE["model_id"])["ready_only_preconnect"],True)
        self.assertEqual(await con.preconnect("one",lambda:asyncio.sleep(0,result=None)),"unsupported")
        from starlette.applications import Starlette
        from starlette.routing import Route
        handler,cancel=endpoint(con,resolver,NS(limit=5))
        service=Starlette(routes=[Route("/session/preconnect",handler,methods=["POST"])])
        service.state.resolver_cache=None;service.state.resolver_http=None;service.state.http=None
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=service),base_url="http://worker") as client:
            data={"session":"one","route":ROUTE,"parameters":{}}
            with patch.dict(os.environ,{"OMNI_TTS_PRECONNECT":"0"}):
                self.assertEqual((await client.post("/session/preconnect",json=data)).status_code,204)
                resolver.select.assert_not_called()
            with patch.dict(os.environ,{},clear=True),patch("omniduplex_native.api_tts.connect",new=AsyncMock()) as connect:
                self.assertEqual((await client.post("/session/preconnect",json=data)).status_code,204)
                resolver.select.assert_awaited_once()
                connect.assert_not_called()
        self.assertFalse(con.idle)
        await con.shutdown()


    async def test_unsolicited_ready_socket_frame_is_not_synthesis(self):
        frames=[]
        async def provider(ws):
            events=[];frames.append(events)
            async for raw in ws:
                msg=json.loads(raw);events.append(msg["event"])
                if msg["event"]=="init":
                    await ws.send('{"event":"ready","session_id":"s"}')
                    if len(frames)==1:
                        await ws.send('{"event":"error","error":{"code":"fixture_idle_error"}}')
                elif msg["event"]=="text":
                    await ws.send('{"event":"audio","audio":"AQI="}')
                elif msg["event"]=="flush":
                    await ws.send('{"event":"final","is_final":true,"reason":"TTS_STREAM_FINAL_REASON_FLUSHED"}')
                elif msg["event"]=="close":
                    await ws.send('{"event":"final","is_final":true,"reason":"TTS_STREAM_FINAL_REASON_CLOSED"}')
        async with serve(provider,"127.0.0.1",0) as server:
            p,*opts=settings_from_config(ENV)
            p=replace(p,endpoint=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
            resolver=NS(select=AsyncMock(return_value=((p,*opts),ENV,[opts[0]])))
            app=NS(state=NS(resolver_cache=None,resolver_http=None,http=None))
            con=SessionConnections()
            try:
                self.assertEqual(await con.preconnect("one",lambda:prepare(app,resolver,ROUTE,{},con)),"ready")
                await asyncio.sleep(.02)
                lease=con.begin("one")
                await con.take(lease,p.name,connection_scope(ROUTE,p,opts[0],opts[1],opts[2],ENV))
                timing=TTSTiming()
                a=ADAPTERS[p.name](p,*opts[:3],lease.pool,env=ENV,managed=True,reuse_meta=lease.meta)
                response=ResponseTTS(a,timing=timing)
                out=[]
                async def audio(pcm):out.append(pcm)
                async def metric(*args,**kw):pass
                response.start(audio=audio,metric=metric)
                await response.append_text("您好。")
                await response.send_eof()
                await response.worker
                await con.finish(lease,True)
                self.assertEqual(out,[b"\x01\x02"])
                self.assertEqual(frames[0],["init"])
                self.assertEqual(frames[1],["init","text","flush"])
                self.assertIs(from_worker(timing)[WS_PRECONNECTED],False)
            finally:
                await con.shutdown()

    async def test_unused_ready_expiration_scope_changed_no_empty_flush(self):
        frames=[]
        async def provider(ws):
            async for raw in ws:
                e=json.loads(raw)
                frames.append(e["event"])
                if e["event"]=="init":
                    await ws.send('{"event":"ready","session_id":"fixture"}')
        async with serve(provider,"127.0.0.1",0) as server:
            p,*opts=settings_from_config(ENV)
            p=replace(p,endpoint=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}")
            resolver=NS(select=AsyncMock(return_value=((p,*opts),ENV,[opts[0]])))
            app=NS(state=NS(resolver_cache=None,resolver_http=None,http=None))
            clock=[0.]
            con=SessionConnections(now=lambda:clock[0])
            await con.preconnect("one",lambda:prepare(app,resolver,ROUTE,{},con))
            # No spoken content must never extend initial ready TTL.
            clock[0]=5.
            first=con.begin("one")
            await con.take(first,p.name,connection_scope(ROUTE,p,opts[0],opts[1],opts[2],ENV))
            await con.finish(first,True)
            self.assertIn("one",con.idle)
            clock[0]=11.
            await con.sweep()
            self.assertFalse(con.idle)
            await con.preconnect("two",lambda:prepare(app,resolver,ROUTE,{},con))
            lease=con.begin("two")
            await con.take(lease,p.name,b"changed_revision")
            self.assertFalse(lease.pool)
            await con.finish(lease,False)
            await con.shutdown()
        self.assertEqual(frames,["init","init"])

if __name__=="__main__":
    unittest.main()
