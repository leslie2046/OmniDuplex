"""ASR final-only projection and actual live entry with a fake public Gateway."""
import asyncio
import base64
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import subprocess
import unittest
import wave

from websockets.asyncio.server import serve
from test_realtime_performance import trace

ROOT=Path(__file__).resolve().parents[1]
SCRIPT=ROOT/"scripts/realtime-asr-performance.py"
M=runpy.run_path(str(SCRIPT))
sys.path.insert(0,str(ROOT/"scripts"))


def wav_at(path):
    with wave.open(str(path),"wb") as wav:
        wav.setparams((1,2,16000,0,"NONE","not compressed"))
        wav.writeframes(b"\x01\x00"*640)


def row(mode="streaming",outcome="completed",matched=True,lag=False,stage=True):
    return {"profile":"api","requested_concurrency":5,"admitted_concurrency":5,"client":1,"round":1,
            "warmup":False,"outcome":outcome,"reason":"server_error" if outcome=="failed" else "success",
            "pacing_status":"degraded" if lag else "ok","session_close_status":"confirmed",
            "secret":"DO_NOT_PRINT","performance_analysis":{
                "input_association":"matched_final_asr" if matched else "NOT_OBSERVED",
                "trace_association":"matched_response_and_input",
                "asr_mode":mode,"client_offsets_ms":{"asr_final":500},
                "milestones_ms":{"client_speech_end_to_asr_final_ms":200,"client_commit_to_asr_final_ms":50,
                                 "client_endpoint_to_asr_final_ms":60}},
            "stages":[{"stage_id":"0","api_asr_completed":True,"observation":"complete",
                       "first_output_ms":47,"total_ms":47}] if stage else []}


class Offline(unittest.TestCase):
    def test_no_argument_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"fixture.wav";wav_at(path)
            env={**os.environ,"OD_TEST_ENDPOINT":"wss://test.invalid/v1/realtime","OD_TEST_RUN":"0",
                 "OD_TEST_CONFIRM_TARGET":"0","OD_PERF_PROFILE":"both","OD_PERF_WAV":str(path),
                 "OD_PERF_SPEECH_END_SAMPLE":"640","OD_PERF_CONCURRENCY":"1,2,5","OD_PERF_MAX_TURNS":"8",
                 "OD_PERF_REPEATS":"1","OD_PERF_WARMUP":"0","OD_PERF_MAX_OUTPUT_TOKENS":"16"}
            result=subprocess.run([sys.executable,str(SCRIPT)],env=env,cwd=ROOT,capture_output=True,text=True,timeout=5)
            self.assertEqual(result.returncode,0,result.stderr)
            d=json.loads(result.stdout)
            self.assertEqual(d["mode"],"dry_run")
            self.assertEqual(d["plan"]["planned_turns"],8)
            self.assertEqual(d["plan"]["profiles"],["api"])
            self.assertEqual(d["plan"]["requested_max_output_tokens_per_turn"],16)
            self.assertEqual(d["plan"]["isolation"],"not_asr_only")
            self.assertNotIn(str(path),result.stdout)

    def test_existing_report_no_network_and_matched_final_even_downstream_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"report.json"
            path.write_text(json.dumps({"rows":[row(),row(outcome="failed"),row(mode="unknown",stage=False),
                          row(matched=False),row(lag=True)]}))
            r=subprocess.run([sys.executable,str(SCRIPT),"--from-report",str(path)],
                             env={**os.environ,"OD_TEST_RUN":"1"},capture_output=True,text=True,timeout=5)
            self.assertEqual(r.returncode,0,r.stderr)
            d=json.loads(r.stdout)
            self.assertEqual(d["mode"],"existing_full_pipeline_report")
            g={g["asr_mode"]:g for g in d["summary"]}
            self.assertEqual(g["streaming"]["valid_final_latency"],2)
            self.assertEqual(g["streaming"]["downstream_outcomes"]["failed"],1)
            self.assertEqual(g["unknown"]["valid_final_latency"],1)
            self.assertEqual(g["streaming"]["metrics"]["stage0_first_output_ms"]["p50_ms"],47)
            self.assertEqual(g["unknown"]["metrics"]["stage0_first_output_ms"]["n"],0)
            self.assertNotIn("DO_NOT_PRINT",r.stdout)

    def test_missing_partial_or_missing_stage_not_fabricated(self):
        v=M["project_row"](row(mode="unknown",stage=False))
        self.assertTrue(v["final_latency_valid"])
        self.assertEqual(v["asr_mode"],"unknown")
        self.assertIsNone(v["client_first_send_to_first_partial_ms"])
        self.assertEqual(v["stage0_observation"],"NOT_OBSERVED")
        r=row();r["stages"]*=2
        self.assertIsNone(M["project_row"](r)["stage0_total_ms"])


class PublicWire(unittest.IsolatedAsyncioTestCase):
    async def test_command_uses_existing_voice_path_and_final_only_report(self):
        requests=[]
        async def handler(ws):
            self.assertEqual(ws.request.headers["Authorization"],"Bearer od_sk_api-fixture")
            async def send(kind,**fields): await ws.send(json.dumps({"type":kind,**fields}))
            e=json.loads(await ws.recv())
            body=e["session"];self.assertNotIn("turn_detection",body)
            body["turn_detection"]={"type":"semantic_vad","create_response":True,
                  "candidate_silence_ms":500,"max_silence_ms":1500,"completion_threshold":.5}
            sid,inp,rid="private-session","private-input","private-response"
            for typ in ("session.created","session.updated"):
                await send(typ,session={"id":sid,**body})
            count=0
            async for raw in ws:
                e=json.loads(raw);requests.append(e["type"])
                if e["type"]=="session.close":
                    await send("session.closed",session_id=sid,reason="client_close");break
                if e["type"]=="playback.ack":continue
                self.assertEqual(e["type"],"input_audio_buffer.append")
                count+=len(base64.b64decode(e["audio"]))//2
                if count==320:
                    await send("input_audio_buffer.speech_started",item_id=inp)
                    await send("conversation.item.input_audio_transcription.partial",item_id=inp,
                               revision=1,discarded=False,partial_transcript="private draft")
                if count==640:
                    await asyncio.sleep(.005)
                    await send("input_audio_buffer.speech_stopped",item_id=inp)
                    await send("input_audio_buffer.committed",item_id=inp)
                    await send("response.created",response={"id":rid,"output_modalities":["audio"],
                               "metadata":{"duplex_event":{"input_item_id":inp}}})
                    await send("conversation.item.input_audio_transcription.completed",item_id=inp,transcript="private final")
                    await send("response.output_audio.delta",response_id=rid,sample_rate_hz=24000,
                               delta=base64.b64encode(b"\x01\x00"*100).decode())
                    await send("response.done",response={"id":rid,"status":"completed"})
                    t=trace("api",rid,inp,sid)
                    t["trace_detail"]["native_requests"][0]["stages"]["0"]["omni_asr_streaming"]=True
                    await send("console.performance.response",trace=t)
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"fixture.wav";wav_at(path)
            report=Path(tmp)/"result"
            async with serve(handler,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                args=[sys.executable,str(SCRIPT),"--url",url,"--wav",str(path),"--speech-end-sample","640",
                      "--concurrency","1","--repeats","1","--warmup","0","--tail-ms","2000","--timeout","5",
                      "--max-run-seconds","20","--report-dir",str(report),"--run","--confirm-test-target"]
                proc=await asyncio.create_subprocess_exec(*args,env={**os.environ,"OD_PERF_API_KEY":"od_sk_api-fixture"},
                        stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                out,err=await proc.communicate()
                self.assertEqual(proc.returncode,0,(out,err))
            raw=(report/"report.json").read_text()
            data=json.loads(raw)
            self.assertEqual(data["status"],"complete")
            self.assertEqual(data["rows"][0]["asr_mode"],"streaming")
            self.assertEqual(data["rows"][0]["stage0_total_ms"],30)
            self.assertIsNotNone(data["rows"][0]["client_speech_end_to_asr_final_ms"])
            self.assertIsNotNone(data["rows"][0]["client_commit_to_asr_final_ms"])
            self.assertNotIn("private-input",raw)
            self.assertNotIn("private final",raw)
            self.assertIn("session.close",requests)
