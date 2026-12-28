"""Observer-only diagnostics on the real Gateway relay and actual persistence offload."""
import asyncio
import base64
import json
import logging
import time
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
            a.call("upload_json_parse",time.sleep,.075)
            await asyncio.sleep(.015)
            await a.wait("client_send",asyncio.sleep(.02))
            # Unknown labels (including hostile payload) do not make metrics.
            self.assertEqual(a.call("PRIVATE_PAYLOAD",lambda: 42),42)
            a.frame("upload","PRIVATE_PAYLOAD")
            d=a.summary()
            self.assertGreaterEqual(d["sync"]["upload_json_parse"]["wall_max_ms"],70)
            self.assertLess(d["sync"]["upload_json_parse"]["cpu_max_ms"],20)
            self.assertGreaterEqual(d["loop_lag"]["wall_max_ms"],20)
            self.assertIn("await",d)
            self.assertNotIn("cpu_max_ms",d["await"]["client_send"])
            self.assertNotIn("PRIVATE_PAYLOAD",json.dumps(d))
            self.assertEqual(d["counts"],{"upload_control":1})
            self.assertTrue(b.summary()["loop_lag"])
            self.assertEqual(b.summary()["sync"],{})
        finally:
            with self.assertLogs("hot.fixture",logging.INFO) as logs:
                await a.finish(logging.getLogger("hot.fixture"))
                await b.finish(logging.getLogger("hot.fixture"))
            self.assertEqual(len(logs.output),2)
        self.assertNotIn(asyncio.get_running_loop(),gateway_hotpath._loops)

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
        self.assertFalse(h.sync or h.waits or h.counts)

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
        with self.assertLogs("uvicorn.error",logging.INFO) as logs:
            enabled,audio=await self.exercise_relay(True)
        lines=[line.split("Gateway hotpath timing ",1)[1] for line in logs.output if "Gateway hotpath timing " in line]
        self.assertEqual(len(lines),1)
        d=json.loads(lines[0])
        self.assertEqual(d["counts"]["upload_audio"],1)
        self.assertEqual(d["counts"]["download_audio"],1)
        self.assertEqual(d["sync"]["trace_audio_decode"]["count"],1)
        self.assertEqual(d["sync"]["trace_audio_validate"]["count"],1)
        self.assertIn("upload_native_json_encode",d["sync"])
        self.assertIn("trace_persist",d["await"])
        for text in ("PRIVATE_SESSION","PRIVATE_APP","PRIVATE_KEY","PRIVATE_ROUTE","PRIVATE_RESPONSE",audio):
            self.assertNotIn(text,lines[0])
        # No opt-in means no extra public events and no timing records,
        # authorization/session route ACK and PCM forwarding unchanged.
        with self.assertNoLogs("uvicorn.error",logging.INFO):
            disabled,_=await self.exercise_relay(False)
        self.assertEqual(enabled,disabled)
        self.assertFalse(gateway_hotpath._loops)

    async def test_authorization_summary_correlates_without_session_identity(self):
        with self.assertLogs("uvicorn.error",logging.INFO) as logs:
            await self.exercise_relay(True,monitor=True)
        hot=[json.loads(x.split("Gateway hotpath timing ",1)[1]) for x in logs.output if "Gateway hotpath timing " in x]
        auth=[json.loads(x.split("API TTS gateway authorization timing ",1)[1]) for x in logs.output
              if "API TTS gateway authorization timing " in x]
        self.assertEqual(len(hot),1)
        self.assertEqual(len(auth),1)
        self.assertGreater(auth[0]["checks_completed"],0)
        self.assertEqual(hot[0]["diagnostic_ref"],auth[0]["diagnostic_ref"])
        self.assertNotIn("PRIVATE_SESSION",json.dumps([hot,auth]))
        self.assertFalse(gateway_hotpath._loops)
