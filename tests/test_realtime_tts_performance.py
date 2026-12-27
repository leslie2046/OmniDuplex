"""Real loopback public OD-v2 direct speech, no provider or GPU."""
import asyncio
import base64
import json
from pathlib import Path
import runpy
import sys
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
M=runpy.run_path(str(ROOT/"scripts/realtime-tts-performance.py"))
sys.path.insert(0,str(ROOT/"scripts"))
from realtime_test_config import load_config, TestConfigError as ConfigError
from websockets.asyncio.server import serve

class ConfigTests(unittest.TestCase):
    def test_no_wav_needed_and_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            cfg=load_config("tts_performance",root=root,environ={
                "OD_TEST_ENDPOINT":"ws://127.0.0.1:8090/v1/realtime",
                "OD_PERF_PROFILE":"api","OD_PERF_CONCURRENCY":"5","OD_PERF_MAX_TURNS":"5",
                "OD_PERF_API_KEY":"od_sk_test","OD_PERF_TAIL_MS":"3500","OD_PERF_TTS_READY_WAIT_MS":"500"})
            args=M["parse"](cfg.argv)
            self.assertFalse(args.run)
            self.assertEqual(M["plan"](args)["planned_turns"],5)
            self.assertEqual(M["plan"](args)["ready_wait_ms"],500)
            self.assertIn("tts-performance",str(args.report_dir))
            self.assertNotIn("od_sk_test",str(cfg.argv))
            args.repeats=2
            with self.assertRaises(M["Check"]):
                M["plan"](args)

    def test_actual_no_argument_entry_is_dry_run(self):
        env={**os.environ,"OD_TEST_ENDPOINT":"wss://test.invalid/v1/realtime","OD_TEST_RUN":"0",
             "OD_TEST_CONFIRM_TARGET":"0","OD_PERF_PROFILE":"api","OD_PERF_CONCURRENCY":"1,2,5",
             "OD_PERF_MAX_TURNS":"8","OD_PERF_REPEATS":"1","OD_PERF_WARMUP":"0",
             "OD_PERF_WAV":"","OD_PERF_SPEECH_END_SAMPLE":""}
        result=subprocess.run([sys.executable,str(ROOT/"scripts/realtime-tts-performance.py")],
                              env=env,cwd=ROOT,capture_output=True,text=True,timeout=5)
        self.assertEqual(result.returncode,0,result.stderr)
        plan=json.loads(result.stdout)
        self.assertEqual(plan["mode"],"dry_run")
        self.assertEqual(plan["plan"]["planned_turns"],8)

    def test_preconnect_classification_is_not_cross_turn_reuse(self):
        evidence=M["P"]["tts_worker_evidence"]
        self.assertEqual(evidence({"omni_api_tts_ws_reused":True,"omni_api_tts_ws_preconnected":True})["provider_ws"],"preconnected")
        self.assertEqual(evidence({"omni_api_tts_ws_reused":True,"omni_api_tts_ws_preconnected":False})["provider_ws"],"reused")
        self.assertEqual(evidence({"omni_api_tts_ws_reused":False,"omni_api_tts_ws_preconnected":True})["provider_ws"],"unknown")
        self.assertEqual(evidence({"omni_api_tts_ws_reused":False})["provider_ws"],"fresh")

    def test_target_override_requires_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            path=root/".env.test"
            path.write_text("OD_TEST_ENDPOINT=wss://old.invalid/v1/realtime\nOD_PERF_API_KEY=od_sk_test\nOD_PERF_PROFILE=api\n")
            path.chmod(0o600)
            with self.assertRaises(ConfigError):
                load_config("tts_performance",root=root,environ={"OD_TEST_ENDPOINT":"wss://new.invalid/v1/realtime",
                    "OD_TEST_RUN":"1","OD_TEST_CONFIRM_TARGET":"1"})

class Loopback(unittest.IsolatedAsyncioTestCase):
    async def trial(self,mode="incremental",wrong=None,profile="api",repeat=1,concurrency=1):
        requests=[]
        barrier=asyncio.Barrier(concurrency)
        async def server(ws):
            async def send(kind,**fields):
                await ws.send(json.dumps({"type":kind,**fields}))
            async def receive():
                e=json.loads(await ws.recv()); requests.append(e["type"]); return e
            s=(await receive())["session"]
            self.assertIsNone(s["turn_detection"])
            self.assertEqual(ws.request.path,"/v1/realtime?protocol=od-v2&diagnostics=performance")
            await send("session.created",session={"id":"real_session"})
            await send("session.updated",session={**s,"id":"real_session","omniduplex_speech":mode})
            if wrong=="capability":
                self.assertEqual((await receive())["type"],"session.close")
                await send("session.closed",reason="client_close",session_id="real_session")
                return
            await barrier.wait()
            for n in range(repeat):
                first=await receive()
                self.assertEqual(first["type"],"speech_text_buffer.append")
                self.assertEqual(first["busy"],"reject")
                key=first["request_id"]; rid="res_"+str(n); item="item_"+rid
                async def ack(seq,commit=False):
                    await send("speech_text_buffer.updated",request_id=key,next_seq=seq,committed=commit,
                               state="buffering")
                async def created():
                    await send("response.created",response={"id":rid,"status":"in_progress","output_modalities":["audio"],
                          "metadata":{"source":"llm" if wrong=="foreign" else "speech","request_id":key}})
                async def pcm():
                    await send("response.output_audio.delta",response_id=rid,item_id=item,
                               delta=base64.b64encode(b"\x01\x00"*48).decode())
                await ack(1)
                if mode=="incremental":
                    await created()
                    if wrong=="foreign":
                        self.assertEqual((await receive())["type"],"speech_text_buffer.clear")
                        self.assertEqual((await receive())["type"],"session.close")
                        await send("session.closed",reason="client_close",session_id="real_session")
                        return
                    if wrong=="timeout":
                        self.assertEqual((await receive())["seq"],1)
                        self.assertEqual((await receive())["type"],"speech_text_buffer.commit")
                        self.assertEqual((await receive())["type"],"speech_text_buffer.clear")
                        self.assertEqual((await receive())["type"],"session.close")
                        await send("session.closed",reason="client_close",session_id="real_session")
                        return
                    await pcm()
                second=await receive()
                self.assertEqual((second["type"],second["seq"]),("speech_text_buffer.append",1))
                await ack(2)
                self.assertEqual((await receive())["type"],"speech_text_buffer.commit")
                await ack(2,True)
                if mode=="buffered":
                    await created()
                    await pcm()
                await send("response.output_audio_transcript.delta",response_id=rid,item_id=item,delta="".join(M["PARTS"]))
                await send("response.output_audio.done",response_id=rid,item_id=item)
                await send("response.done",response={"id":rid,"status":"completed","metadata":{"source":"speech","request_id":key}})
                a=await receive()
                self.assertEqual((a["type"],a["committed_ms"]),("playback.ack",2))
                stages={sid:{"omni_observed_submit_ms":0,"omni_observed_first_ms":10,"omni_observed_finish_ms":20,
                             "omni_codec_recv_ms":0,"omni_api_tts_config_cache_hit":True,
                             "omni_api_tts_ws_reused":n>0,"omni_api_tts_ws_preconnected":False} for sid in M["STAGES"][profile]}
                if wrong=="stage":
                    stages["2"]={}
                await send("console.performance.response",trace={"id":M["P"]["ref"]("stored","response",rid),
                    "session_id":"stored","origin":"speech","status":"completed",
                    "trace_detail":{"speech":{"source":"speech","audio_samples":48,"submit_ms":2,
                    "commit_ms":400,"accepted_to_first_audio_ms":20,"end_ms":420},
                    "native_requests":[{"request_ref":"a"*64,"stages":stages}]}})
                await send("playback.acknowledged",event={"session_id":"real_session","item_id":item,"committed_ms":2,"played_ms":2})
            self.assertEqual((await receive())["type"],"session.close")
            await send("session.closed",reason="client_close",session_id="real_session")
        async with serve(server,"127.0.0.1",0) as listener:
            url="ws://127.0.0.1:"+str(listener.sockets[0].getsockname()[1])+"/v1/realtime"
            args=M["parse"](["--url",url,"--concurrency",str(concurrency),"--profile",profile,"--repeats",str(repeat),"--trace-grace",".1"])
            if wrong=="timeout":
                args.timeout=.1
            rows=[{"profile":profile,"requested_concurrency":concurrency,"client":j+1,"round":i+1,"warmup":False,
                   "outcome":"not_run","reason":"not_started","metrics_status":"NOT_OBSERVED"} for i in range(repeat) for j in range(concurrency)]
            result=await M["matrix"](args,{profile:"od_sk_test"},rows)
        self.assertTrue(all(r["session_close_status"]=="confirmed" for r in rows))
        self.assertNotIn("response.create",requests)
        self.assertNotIn("input_audio_buffer.append",requests)
        return result,rows

    async def test_incremental_pcm_before_commit_and_repeat(self):
        result,rows=await self.trial(repeat=2)
        self.assertEqual(result,"finished")
        self.assertTrue(all(r["outcome"]=="completed" and r["pcm_before_commit"] and
                            r["client_commit_to_pcm_ms"] is None and r["metrics_status"]=="complete" for r in rows))
        self.assertEqual([r["provider_ws"] for r in rows],["fresh","reused"])

    async def test_concurrency_actual_admission_and_summary(self):
        result,rows=await self.trial(concurrency=2)
        self.assertEqual(result,"finished")
        self.assertEqual(len(rows),2)
        self.assertTrue(all(r["admitted_concurrency"]==2 and r["outcome"]=="completed" for r in rows))
        group=M["summary"](rows)[0]
        self.assertEqual(group["client_first_append_to_pcm_ms"]["n"],2)
        self.assertEqual(group["stages"][0]["first_output_ms"]["n"],2)

    async def test_buffered_local(self):
        result,rows=await self.trial("buffered",profile="local")
        self.assertEqual(result,"finished")
        self.assertFalse(rows[0]["pcm_before_commit"])
        self.assertEqual(rows[0]["metrics_status"],"complete")

    async def test_wrong_capability(self):
        result,rows=await self.trial("disabled",wrong="capability")
        self.assertEqual((result,rows[0]["reason"]),("safety_stop","speech_unavailable"))

    async def test_foreign_response_cleanup(self):
        result,rows=await self.trial(wrong="foreign")
        self.assertEqual((result,rows[0]["reason"]),("safety_stop","foreign_speech_response"))

    async def test_timeout_cleanup(self):
        result,rows=await self.trial(wrong="timeout")
        self.assertEqual((result,rows[0]["reason"]),("safety_stop","timeout"))

    async def test_foreign_stage(self):
        result,rows=await self.trial(wrong="stage")
        self.assertEqual((result,rows[0]["reason"]),("safety_stop","unexpected_stage"))

if __name__=="__main__":
    unittest.main()
