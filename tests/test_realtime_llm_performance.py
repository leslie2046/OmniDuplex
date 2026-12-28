"""Real TCP WebSocket Gateway fixture; no external models or credentials."""
import asyncio
import json
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from websockets.asyncio.server import serve

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts"))
M=runpy.run_path(str(ROOT/"scripts/realtime-llm-performance.py"))
from realtime_test_config import load_config,TestConfigError as ConfigError


class Config(unittest.TestCase):
    def test_no_wav_only_api_key_and_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            conf=load_config("llm_performance",root=tmp,environ={
                "OD_TEST_ENDPOINT":"wss://test.invalid/v1/realtime","OD_PERF_PROFILE":"both",
                "OD_PERF_CONCURRENCY":"5","OD_PERF_MAX_TURNS":"5","OD_PERF_API_KEY":"od_sk_test"})
            self.assertEqual(conf.keys,{"OD_PERF_API_KEY":"od_sk_test"})
            args=M["parse"](conf.argv)
            self.assertFalse(args.run)
            self.assertEqual(M["plan"](args)["planned_turns"],5)
            args.repeats=2
            with self.assertRaises(M["Check"]):
                M["plan"](args)

    def test_retarget_requires_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            f=Path(tmp)/".env.test"
            f.write_text("OD_TEST_ENDPOINT=wss://old.invalid/v1/realtime\nOD_PERF_API_KEY=od_sk_test\n")
            f.chmod(0o600)
            with self.assertRaises(ConfigError):
                load_config("llm_performance",root=tmp,environ={"OD_TEST_ENDPOINT":"wss://new.invalid/v1/realtime",
                      "OD_TEST_RUN":"1","OD_TEST_CONFIRM_TARGET":"1"})


class Loopback(unittest.IsolatedAsyncioTestCase):
    async def trial(self,fault=None,c=1,repeat=1,cli=False):
        count=0; requests=[]; errors=[]; barrier=asyncio.Barrier(c)
        async def handler(ws):
            nonlocal count
            count+=1;sid=f"actual-session-{count}";n=0
            async def send(kind,**fields):await ws.send(json.dumps({"type":kind,**fields}))
            async def recv():
                e=json.loads(await ws.recv());requests.append(e["type"]);return e
            try:
                self.assertEqual(ws.request.path,"/v1/realtime?protocol=od-v2&diagnostics=performance")
                s=(await recv())["session"]
                self.assertEqual(s["output_modalities"],["text"])
                self.assertEqual(s["tools"],[])
                self.assertIsNone(s["turn_detection"])
                ack={**s,"id":sid,"max_tokens":s.pop("max_output_tokens")}
                ack.pop("max_output_tokens",None)
                if fault=="tools":ack["tools"]=[{"type":"function","name":"danger"}]
                if fault=="cap":ack.pop("max_tokens")
                if fault=="input":ack["input_modalities"]=["audio"]
                await send("session.created",session={"id":sid})
                await send("session.updated",session=ack)
                await barrier.wait()
                while True:
                    e=await recv()
                    if e["type"]=="session.close":
                        await send("session.closed",reason="client_close",session_id=sid);return
                    n+=1
                    self.assertEqual(e["type"],"conversation.item.create")
                    item=e["item"];inp=item["id"]
                    expected=item["content"][0]["text"].split("：",1)[1]
                    await send("conversation.item.added",item=item)
                    await send("conversation.item.done",item={**item,"status":"completed"})
                    self.assertEqual((await recv())["type"],"response.create")
                    rid=f"{sid}-r{n}";outid=f"item_{rid}"
                    await send("response.created",response={"id":rid,"status":"in_progress","output_modalities":["text"]})
                    assistant={"id":outid,"type":"message","role":"assistant"}
                    await send("conversation.item.added",item={**assistant,"content":[]})
                    await send("response.output_item.added",response_id=rid,item=assistant)
                    await send("response.content_part.added",response_id=rid,item_id=outid,part={"type":"text","text":""})
                    if fault=="tool":
                        await send("response.function_call_arguments.done",response_id=rid)
                        continue
                    if fault=="audio":
                        await send("response.output_audio.delta",response_id=rid,delta="AAAA")
                        continue
                    await send("response.output_text.delta",response_id="foreign" if fault=="foreign" else rid,
                               item_id=outid,input_item_id=inp,delta=expected[:8])
                    await asyncio.sleep(.005)
                    await send("response.output_text.delta",response_id=rid,item_id=outid,delta=expected[8:])
                    await send("response.output_text.done",response_id=rid,item_id=outid,text=expected)
                    await send("response.content_part.done",response_id=rid,item_id=outid,part={"type":"text","text":expected})
                    terminal={**assistant,"content":[{"type":"output_text","text":expected}]}
                    await send("response.output_item.done",response_id=rid,item=terminal)
                    await send("conversation.item.done",item=terminal)
                    await send("response.done",response={"id":rid,"status":"completed","output":[terminal]})
                    if fault=="missing":continue
                    stages={"2":{"omni_observed_submit_ms":1,"omni_observed_first_ms":12,"omni_observed_finish_ms":25}}
                    if fault=="stage":stages["1"]={}
                    stored="stored_"+sid
                    trace={"id":M["P"]["ref"](stored,"response",rid),"session_id":stored,
                           "input_ref":M["P"]["ref"](stored,"input","other" if fault=="trace" else inp),
                           "origin":"text","status":"completed","ttft_ms":18,"ttfa_ms":None,
                           "input_tokens":60,"output_tokens":30,"token_source":"response_usage",
                           "trace_detail":{"gateway":{"response_created_ms":3,"response_end_ms":25},
                               "native_requests":[{"request_ref":"a"*64,"stages":stages}]}}
                    await send("console.performance.response",trace=trace)
            except Exception as exc:
                errors.append(exc)
        with tempfile.TemporaryDirectory() as tmp:
            async with serve(handler,"127.0.0.1",0) as listener:
                url="ws://127.0.0.1:"+str(listener.sockets[0].getsockname()[1])+"/v1/realtime"
                env={**os.environ,"OD_TEST_ENDPOINT":url,"OD_TEST_RUN":"1","OD_TEST_CONFIRM_TARGET":"1",
                     "OD_PERF_API_KEY":"od_sk_fixture","OD_PERF_CONCURRENCY":str(c),"OD_PERF_REPEATS":str(repeat),
                     "OD_PERF_WARMUP":"0","OD_PERF_MAX_TURNS":str(c*repeat),"OD_PERF_TIMEOUT":"5",
                     "OD_PERF_TRACE_GRACE":".1","OD_TEST_REPORT_DIR":tmp,"OD_PERF_MAX_OUTPUT_TOKENS":"128"}
                proc=await asyncio.create_subprocess_exec(sys.executable,str(ROOT/"scripts/realtime-llm-performance.py"),
                    cwd=ROOT,env=env,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                stdout,stderr=await asyncio.wait_for(proc.communicate(),15)
                paths=list(Path(tmp).glob("llm-performance/run-*/report.json"))
                self.assertEqual(len(paths),1,(stdout,stderr))
                report=json.loads(paths[0].read_text())
                self.assertNotIn("actual-session",paths[0].read_text())
                self.assertNotIn("od_sk_fixture",paths[0].read_text())
                self.assertNotIn("基准编号",paths[0].read_text())
                self.assertNotIn("input_audio_buffer.append",requests)
                self.assertEqual(len([r for r in requests if r=="session.close"]),c)
                self.assertFalse(errors,errors)
                return proc.returncode,report,requests

    async def test_two_peers_two_rounds(self):
        code,r,requests=await self.trial(c=2,repeat=2)
        self.assertEqual(code,0,r)
        self.assertEqual(r["status"],"complete")
        self.assertEqual(requests.count("response.create"),4)
        self.assertTrue(all(row["admitted_concurrency"]==2 and row["stage2_total_ms"]==24 and
                            row["stage2_first_output_ms"]==11 and row["output_tokens"]==30
                            and row["session_close_status"]=="confirmed" for row in r["rows"]))

    async def test_preflight_blocks_before_generation(self):
        for fault in ("tools","cap","input"):
            with self.subTest(fault=fault):
                code,r,requests=await self.trial(fault)
                self.assertNotEqual(code,0);self.assertNotIn("response.create",requests)

    async def test_foreign_audio_tool_and_trace(self):
        for fault in ("foreign","audio","tool","trace","stage"):
            with self.subTest(fault=fault):
                code,r,_=await self.trial(fault)
                self.assertEqual(r["status"],"failed",(fault,r))

    async def test_missing_trace_partial(self):
        code,r,_=await self.trial("missing")
        self.assertEqual(code,2,r)
        self.assertEqual(r["status"],"partial")
        self.assertIsNotNone(r["rows"][0]["client_response_create_to_first_text_ms"])
        self.assertIsNone(r["rows"][0]["stage2_total_ms"])
