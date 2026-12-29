"""Observer-only diagnostics on the real Gateway relay and actual persistence offload."""
import asyncio
import base64
import json
import logging
import time
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace as Box
from unittest.mock import patch

from app import gateway, gateway_hotpath, performance
from app.gateway_hotpath import GatewayHotPath
from app.protocol import LLM_ACK_FIELD
from app.wire_profile import WireProfile
from tests.test_shared_cascade import settings


class HotPathTests(unittest.IsolatedAsyncioTestCase):
    async def test_one_loop_sampler_cpu_await_and_bounded_keys(self):
        a,b=GatewayHotPath(True),GatewayHotPath(True)
        a.start();b.start()
        self.assertIs(a.sampler,b.sampler)
        try:
            await asyncio.sleep(.01)
            # Simulate a blocked loop: wall, but almost no thread CPU.
            a.call("upload_native_validate_encode",time.sleep,.075)
            await asyncio.sleep(.015)
            await a.wait("client_send",asyncio.sleep(.02))
            # Unknown labels (including hostile payload) do not make metrics.
            self.assertEqual(a.call("PRIVATE_PAYLOAD",lambda: 42),42)
            a.frame("upload","PRIVATE_PAYLOAD")
            d=a.summary()
            self.assertGreaterEqual(d["sync"]["upload_native_validate_encode"]["wall_max_ms"],70)
            self.assertLess(d["sync"]["upload_native_validate_encode"]["cpu_at_wall_max_ms"],20)
            self.assertGreaterEqual(d["loop_lag"]["wall_max_ms"],20)
            self.assertIn("await",d)
            self.assertNotIn("cpu_max_ms",d["await"]["client_send"])
            self.assertNotIn("PRIVATE_PAYLOAD",json.dumps(d))
            self.assertEqual(d["counts"],{"upload_control":1})
            self.assertTrue(b.summary()["loop_lag"])
            self.assertEqual(b.summary()["sync"],d["sync"])
            self.assertEqual(d["sessions"]["peak"],2)
            self.assertEqual(a.diagnostic_ref,b.diagnostic_ref)
            self.assertIn("peak_interval_loop_cpu_ms",d["loop_lag"])
        finally:
            with self.assertLogs("hot.fixture",logging.INFO) as logs:
                await a.finish(logging.getLogger("hot.fixture"))
                await b.finish(logging.getLogger("hot.fixture"))
            self.assertEqual(len(logs.output),1)
        self.assertNotIn(asyncio.get_running_loop(),gateway_hotpath._loops)

    async def test_fixed_window_and_group_resolver_bounded(self):
        a,b=GatewayHotPath(True),GatewayHotPath(True)
        with patch.object(gateway_hotpath,"WINDOW_NS",20_000_000), \
             patch.object(gateway_hotpath,"INTERVAL",.005):
            with self.assertLogs("uvicorn.error",logging.DEBUG) as logs:
                a.start();b.start()
                sampler=a.sampler
                gateway_hotpath.record_resolver(sampler, {
                    "resolver_server_input_ms": 4, "resolver_queue_ms": 6,
                    "resolver_lookup_ms": 7, "resolver_server_return_ms": 8,
                    "PRIVATE_PAYLOAD": 999,
                },25)
                await asyncio.sleep(.045)
                await a.finish(logging.getLogger("uvicorn.error"))
                await b.finish(logging.getLogger("uvicorn.error"))
        rows=[json.loads(x.split("Gateway hotpath timing ",1)[1]) for x in logs.output]
        self.assertGreaterEqual(len(rows),2)
        self.assertEqual([r["window"] for r in rows],list(range(1,len(rows)+1)))
        self.assertTrue(all(r["diagnostic_ref"]==rows[0]["diagnostic_ref"] for r in rows))
        self.assertEqual(rows[0]["resolver"]["handler_ms"]["wall_max_ms"],25)
        self.assertEqual(sum(r["sessions"]["joined"] for r in rows),2)
        self.assertEqual(sum(r["sessions"]["finished"] for r in rows),2)
        self.assertEqual(sum(r["resolver"].get("handler_ms",{}).get("count",0) for r in rows),1)
        self.assertNotIn("PRIVATE_PAYLOAD",json.dumps(rows))
        self.assertFalse(gateway_hotpath._loops)

    def test_cpu_stat_delta_missing_reset_and_quota(self):
        original=gateway_hotpath._cpu_stat
        with TemporaryDirectory() as directory:
            root=Path(directory)
            self.assertEqual(gateway_hotpath._cpu_stat(root),{})
            (root/"cpu.max").write_text("200000 100000")
            (root/"cpu.stat").write_text("usage_usec 100\nnr_periods 2\nnr_throttled 1\nthrottled_usec 10\n")
            with patch.object(gateway_hotpath,"_cpu_stat",side_effect=lambda: original(root)):
                w=gateway_hotpath._Window()
                (root/"cpu.stat").write_text("usage_usec 140\nnr_periods 3\nnr_throttled 0\nthrottled_usec 25\n")
                got=w.summary("test",1)["cgroup_cpu"]
            self.assertEqual(got,{"quota_cores":2.0,"usage_usec_delta":40,"nr_periods_delta":1,"throttled_usec_delta":15})

    async def test_real_private_resolver_route_observed_only_in_active_cohort(self):
        from fastapi import FastAPI
        from httpx import ASGITransport, AsyncClient
        from sqlalchemy import create_engine
        from app.api_llm_resolver import resolver_router
        from app import resolver_validation as validation
        engine=create_engine("sqlite://")
        service=FastAPI()
        cfg=Box(cascade_managed_upstream="fixture")
        def lookup(db,cfg,descriptor,**options):
            return {"env":{"PRIVATE_KEY":"PRIVATE_VALUE"}}
        service.include_router(resolver_router(cfg,engine,path="/tts",lookup_config=lookup,
                                              token="PRIVATE_TOKEN",tts_timing=True))
        h=GatewayHotPath(True)
        h.start()
        try:
            async with AsyncClient(transport=ASGITransport(app=service),base_url="http://test") as client:
                self.assertEqual((await client.post("/tts",json={})).status_code,401)
                self.assertEqual(h.summary()["resolver"],{})
                headers={"Authorization":"Bearer PRIVATE_TOKEN"}
                response=await client.post("/tts",json={},headers=headers)
                self.assertEqual(response.status_code,200)
                self.assertIn("PRIVATE_VALUE",response.text)
                self.assertIn("X-OD-Resolver-Handler-Ms",response.headers)
                headers.update({validation.CACHE_HEADER:"1",validation.PROOF_HEADER:"fixture"})
                # Hit with existing verified proof; preserve real HTTP route and status.
                from omniduplex_native.tts_route_parameters import TTS_COMPACT_HEADER
                headers[TTS_COMPACT_HEADER]="fixture"
                with patch("app.api_llm_resolver.compact_voice_selection",return_value="fixture"), \
                     patch.object(validation,"validate",return_value="hit"):
                    response=await client.post("/tts",json={},headers=headers)
                self.assertEqual(response.status_code,204)
                self.assertEqual(response.content,b"")
                self.assertEqual(h.summary()["resolver"]["handler_ms"]["count"],2)
                self.assertNotIn("PRIVATE_",json.dumps(h.summary()))
        finally:
            with self.assertLogs("uvicorn.error",logging.INFO):
                await h.finish(logging.getLogger("uvicorn.error"))
            engine.dispose()

    async def test_actual_threaded_persist_and_cancel_cleanup(self):
        h=GatewayHotPath(True);h.start()
        def persist(*_):
            time.sleep(.015)
            return "PRIVATE_PAYLOAD"
        self.assertEqual(await h.persist(persist,None), "PRIVATE_PAYLOAD")
        d=h.summary()
        for key in ("trace_persist","trace_persist_queue","trace_persist_run","trace_persist_return"):
            self.assertIn(key,d["await"])
        self.assertGreaterEqual(d["await"]["trace_persist_run"]["wall_max_ms"],10)
        self.assertLess(d["await"]["trace_persist_run"]["cpu_at_wall_max_ms"],10)
        self.assertNotIn("PRIVATE_PAYLOAD",json.dumps(d))
        lock=asyncio.Lock()
        await lock.acquire()
        async def contender():
            async with h.locked("mcp_upload_lock",lock):
                raise AssertionError("not entered while locked")
        task=asyncio.create_task(contender())
        await asyncio.sleep(0);task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        self.assertTrue(lock.locked())
        lock.release()
        with self.assertLogs("hot.fixture",logging.INFO):
            await h.finish(logging.getLogger("hot.fixture"))
        self.assertFalse(gateway_hotpath._loops)

    async def test_stage_and_tool_persistence_lanes_remain_private(self):
        from app.stage_io import Writer
        from app.tool_io import ToolIOWriter
        h=GatewayHotPath(True);h.start()
        writers=[Writer(None,None,"PRIVATE_SESSION",None),ToolIOWriter(None,None,"PRIVATE_SESSION")]
        for writer in writers:
            writer.hotpath=h
            writer.persist_batch=lambda batch:None
            writer.queue.put_nowait(("PRIVATE_CONTENT",))
            await writer.close()
        d=h.summary()
        for kind in ("stage_io_persist","tool_io_persist"):
            self.assertEqual(d["counts"][kind+"_batches"],1)
            self.assertEqual(d["counts"][kind+"_rows"],1)
            self.assertIn(kind+"_queue",d["await"])
            self.assertIn(kind+"_run",d["await"])
            self.assertIn(kind+"_return",d["await"])
        self.assertNotIn("PRIVATE_",json.dumps(d))
        with self.assertLogs("hot.fixture",logging.INFO):
            await h.finish(logging.getLogger("hot.fixture"))

    async def test_disabled_has_no_sampler_or_log(self):
        h=GatewayHotPath(False);h.start()
        self.assertIsNone(h.sampler)
        self.assertEqual(h.call("upload_json_parse",lambda: 12),12)
        await h.wait("client_send",asyncio.sleep(0))
        with self.assertNoLogs("hot.fixture",logging.INFO):
            await h.finish(logging.getLogger("hot.fixture"))
        self.assertEqual(h.summary(),{})

    async def exercise_relay(self, enabled, monitor=False):
        cfg=settings()
        grant=gateway.Grant("PRIVATE_SESSION",1,"PRIVATE_APP",1,"cascade",
                            cfg.cascade_upstream,"PRIVATE_KEY",None,
                            tts_binding=Box(worker_route="PRIVATE_ROUTE"))
        initial=asyncio.Event();audio_received=asyncio.Event()
        sent=[];visible=[]
        # Valid synthetic PCM, never log actual base64 or transcript.
        audio=base64.b64encode(b"\x01\x00"*8).decode()
        response="PRIVATE_RESPONSE"
        incoming=[
            {"type":"session.updated","session":{LLM_ACK_FIELD:"local",gateway.TTS_ACK_FIELD:"PRIVATE_ROUTE","modalities":["text","audio"]}},
            {"type":"response.created","response":{"id":response,"modalities":["text","audio"]}},
            {"type":"response.output_audio.delta","response_id":response,"delta":audio},
            {"type":"response.done","response":{"id":response,"status":"completed"}},
        ]
        class Upstream:
            async def send(self,payload):
                sent.append(json.loads(payload))
                (initial if len(sent)==1 else audio_received).set()
            async def __aiter__(self):
                await initial.wait()
                yield json.dumps(incoming[0])
                await audio_received.wait()
                for item in incoming[1:]:yield json.dumps(item)
                if monitor:await asyncio.sleep(.06)
        frames=iter([{"type":"session.update","session":{"modalities":["text","audio"]}},
                     {"type":"input_audio_buffer.append","audio":audio}])
        async def receive():
            item=next(frames,None)
            if item is None:
                await asyncio.Event().wait()
            return {"type":"websocket.receive","text":json.dumps(item)}
        async def send_text(raw):visible.append(json.loads(raw))
        async def send_json(event):visible.append(event)
        socket=Box(receive=receive,send_text=send_text,send_json=send_json)
        wire=WireProfile(frozenset({"performance"}) if enabled else frozenset())
        # Only route signing and storage boundaries are stubbed. Actual
        # relay, parser, wire projection, TraceWriter and Collector execute.
        with patch.object(gateway,"attach_tts"),patch.object(performance,"persist"), \
             patch.object(gateway,"still_authorized",return_value=True), \
             patch.object(gateway,"CHECK_INTERVAL",.01 if monitor else 1.0):
            result=await asyncio.wait_for(gateway.relay(socket,Upstream(),None,cfg,grant,wire),2)
        self.assertEqual(result,("upstream_closed",1000))
        self.assertEqual(sent[1],{"type":"input_audio_buffer.append","audio":audio})
        return [x for x in visible if not x["type"].startswith("console.performance.")],audio

    async def test_actual_relay_same_wire_opt_in_and_audio_decode(self):
        with self.assertLogs("uvicorn.error",logging.DEBUG) as logs:
            enabled,audio=await self.exercise_relay(True)
        lines=[line.split("Gateway hotpath timing ",1)[1] for line in logs.output if "Gateway hotpath timing " in line]
        self.assertEqual(len(lines),1)
        d=json.loads(lines[0])
        self.assertEqual(d["counts"]["upload_audio"],1)
        self.assertEqual(d["counts"]["download_audio"],1)
        self.assertNotIn("trace_audio_decode",d["sync"])
        self.assertNotIn("trace_audio_validate",d["sync"])
        self.assertIn("upload_native_validate_encode",d["sync"])
        self.assertIn("trace_observe",d["sync"])
        self.assertIn("trace_persist",d["await"])
        for text in ("PRIVATE_SESSION","PRIVATE_APP","PRIVATE_KEY","PRIVATE_ROUTE","PRIVATE_RESPONSE",audio):
            self.assertNotIn(text,lines[0])
        # No opt-in means no extra public events and no timing records,
        # authorization/session route ACK and PCM forwarding unchanged.
        with self.assertNoLogs("uvicorn.error",logging.INFO):
            disabled,_=await self.exercise_relay(False)
        self.assertEqual(enabled,disabled)
        with self.assertLogs("uvicorn.error",logging.INFO) as compact_logs:
            compact_visible,_=await self.exercise_relay(True)
        compact_lines=[line.split("Gateway hotpath timing ",1)[1] for line in compact_logs.output
                       if "Gateway hotpath timing " in line]
        self.assertEqual(len(compact_lines),1)
        compact=json.loads(compact_lines[0])
        self.assertEqual(compact["version"],4)
        self.assertEqual(compact["detail"],"compact")
        self.assertEqual(compact["counts"]["upload_audio"],1)
        self.assertEqual(compact["counts"]["download_audio"],1)
        self.assertNotIn("sync",compact)
        self.assertIn("trace_persist_run",compact["await"])
        self.assertLess(len(compact_lines[0]),len(lines[0]))
        self.assertEqual(compact_visible,enabled)
        for text in ("PRIVATE_SESSION","PRIVATE_APP","PRIVATE_KEY","PRIVATE_ROUTE","PRIVATE_RESPONSE",audio):
            self.assertNotIn(text,compact_lines[0])
        self.assertFalse(gateway_hotpath._loops)

    async def test_authorization_summary_aggregates_without_session_identity(self):
        with self.assertLogs("uvicorn.error",logging.DEBUG) as logs:
            await self.exercise_relay(True,monitor=True)
        hot=[json.loads(x.split("Gateway hotpath timing ",1)[1]) for x in logs.output if "Gateway hotpath timing " in x]
        auth=[json.loads(x.split("API TTS gateway authorization timing ",1)[1]) for x in logs.output
              if "API TTS gateway authorization timing " in x]
        self.assertEqual(len(hot),1)
        self.assertEqual(len(auth),0)
        self.assertGreater(hot[0]["authorization"]["checks_completed"],0)
        self.assertEqual(hot[0]["version"],3)
        self.assertNotIn("PRIVATE_SESSION",json.dumps([hot,auth]))
        self.assertFalse(gateway_hotpath._loops)
