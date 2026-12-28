"""Real loopback HTTP/SSE Worker lifecycle: no paid provider calls."""
import asyncio
import json
import unittest
from contextlib import aclosing
from dataclasses import replace
from unittest.mock import patch

import httpx

from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMError, stream_chat
from omniduplex_native.api_llm_http_pool import LLMHTTPPool
from omniduplex_native.api_llm_timing import HEADER, Timing
from omniduplex_native.api_managed_routes import ManagedResolver,PATH
from omniduplex_native.api_worker import create_app,stream_worker,WorkerEndpoint


def route(char,model="model"):
    return {"route":"odm_"+char*60,"connection_ref":"model:"+model,"model_id":"llm"}


def sse(events,done=True):
    return ("".join("data: "+json.dumps(e)+"\n\n" for e in events)+("data: [DONE]\n\n" if done else "")).encode()


class Loopback(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.accepts=0
        self.requests=[]
        self.open_writers=set()
        self.partial_sent=asyncio.Event()
        self.closed_partial=asyncio.Event()
        self.current={route("a")["route"]:"fixture-key-a",route("b","other")["route"]:"fixture-key-b"}
        self.resolutions=[]
        self.logs=[]
        async def handler(reader,writer):
            self.accepts+=1
            cid=self.accepts
            self.open_writers.add(writer)
            try:
                while True:
                    raw=await reader.readuntil(b"\r\n\r\n")
                    lines=raw.decode().split("\r\n")
                    headers={key.lower():value for key,value in (line.split(": ",1) for line in lines[1:] if ": " in line)}
                    body=json.loads(await reader.readexactly(int(headers["content-length"])))
                    minimax=lines[0].startswith("POST /anthropic/")
                    prompt=body["messages"][-1]["content"]
                    if minimax:prompt=prompt[0]["text"]
                    self.requests.append((cid,headers.get("x-api-key") if minimax else headers.get("authorization"),headers.get("cookie"),
                                          headers.get("x-od-llm-request-ref"),prompt))
                    if prompt=="slow":
                        chunk=sse([{"choices":[{"delta":{"content":"first"}}]}],done=False)
                        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: 100000\r\n\r\n"+chunk)
                        await writer.drain()
                        self.partial_sent.set()
                        await reader.read()
                        self.closed_partial.set()
                        return
                    await asyncio.sleep(.025)
                    if prompt=="bad":
                        data=b"data: {bad-json}\n\n"
                    elif minimax:
                        data=sse([{"type":"message_start","message":{"content":[],"usage":{"input_tokens":3}}},
                                  {"type":"content_block_start","index":0,"content_block":{"type":"text","text":""}},
                                  {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":prompt}},
                                  {"type":"content_block_stop","index":0},
                                  {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":1}},
                                  {"type":"message_stop"}],done=False)
                    else:
                        data=sse([{"choices":[{"delta":{"content":prompt}}]},
                                  {"choices":[{"delta":{},"finish_reason":"stop"}]}])
                    writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nSet-Cookie: session=forbidden\r\nContent-Length: "+
                                 str(len(data)).encode()+b"\r\n\r\n"+data)
                    await writer.drain()
            except (asyncio.IncompleteReadError,ConnectionError):
                pass
            finally:
                self.open_writers.discard(writer)
                writer.close()
                await writer.wait_closed()
        self.server=await asyncio.start_server(handler,"127.0.0.1",0)
        self.base=f"http://127.0.0.1:{self.server.sockets[0].getsockname()[1]}/v1"
        def resolve(req):
            value=json.loads(req.content)
            self.resolutions.append(value["route"])
            credential=self.current.get(value["route"])
            if not credential:return httpx.Response(403)
            return httpx.Response(200,json={"descriptor":value,"config":{"provider":"vllm",
                "base_url":self.base,"model":"llm","api_key":credential,"enable_thinking":None}})
        self.resolver=ManagedResolver("http://127.0.0.1"+PATH,"a"*32,transport=httpx.MockTransport(resolve))
        self.app=create_app(self.resolver,max_concurrent=4)
        self.stack=self.app.router.lifespan_context(self.app)
        await self.stack.__aenter__()
        self.worker=httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),base_url="http://worker")
        self.log_patch=patch("omniduplex_native.otel_logs.emit_detail",side_effect=lambda c,e,**kw:self.logs.append((c,e,kw)))
        self.log_patch.start()

    async def asyncTearDown(self):
        self.log_patch.stop()
        await self.worker.aclose()
        await self.stack.__aexit__(None,None,None)
        self.assertTrue(self.app.state.provider_pool.closed)
        for writer in tuple(self.open_writers):
            writer.close()
        self.server.close()
        await self.server.wait_closed()

    async def post(self,prompt="ok",r=None,ref=None):
        response=await self.worker.post("/generate",json={"route":r or route("a"),"tools":[],
             "messages":[{"role":"user","content":prompt}]},headers={HEADER:ref or "native_"+"1"*16})
        return [json.loads(line) for line in response.text.splitlines()]

    async def test_keepalive_concurrency_auth_and_rotation(self):
        # Cold burst fills two real HTTP connections, second burst reuses them.
        for n in range(2):
            rows=await asyncio.gather(self.post(f"a{n}",ref="native_"+"a"*16),
                                      self.post(f"b{n}",ref="native_"+"b"*16))
            self.assertEqual([v[-1]["finish_reason"] for v in rows],["stop","stop"])
        self.assertEqual(self.accepts,2)
        self.assertEqual(len(self.resolutions),4)  # fresh authority on EVERY task
        self.assertEqual([x[1] for x in self.requests],["Bearer fixture-key-a"]*4)
        self.assertTrue(all(x[2] is None and x[3] is None for x in self.requests))
        timing=[kw for c,e,kw in self.logs if e=="llm.request.timing.finished"]
        self.assertEqual(len(timing),4)
        self.assertEqual(sum(kw["reused"] is True for kw in timing),2)
        for kw in timing:
            p=kw["timing"]
            self.assertLessEqual(p["http_headers_ms"],p["first_sse_ms"])
            self.assertLessEqual(p["first_sse_ms"],p["first_text_ms"])
            self.assertLessEqual(p["first_text_ms"],p["provider_terminal_ms"])
            self.assertNotIn("fixture-key",str(kw))
            self.assertEqual("tcp_start_ms" in p,not kw["reused"])
        # Another authorized model/issuer-signed route never shares socket.
        await self.post("other",route("b","other"))
        self.assertEqual(self.accepts,3)
        self.assertEqual(self.requests[-1][1],"Bearer fixture-key-b")
        old=route("a");new=route("c")
        del self.current[old["route"]]
        self.current[new["route"]]="fixture-key-rotated"
        before=len(self.requests)
        self.assertIn("error",(await self.post("denied",old))[-1])
        self.assertEqual(len(self.requests),before)
        await self.post("new",new)
        self.assertEqual(self.accepts,4)
        self.assertEqual(self.requests[-1][1],"Bearer fixture-key-rotated")
        self.assertEqual(len(self.app.state.provider_pool.entries),2)

    async def test_cancel_and_error_no_replay(self):
        task=asyncio.create_task(self.post("slow"))
        await asyncio.wait_for(self.partial_sent.wait(),1)
        task.cancel()
        await asyncio.gather(task,return_exceptions=True)
        await asyncio.wait_for(self.closed_partial.wait(),1)
        self.assertEqual(self.accepts,1)
        self.assertEqual(len(self.requests),1)
        self.assertEqual((await self.post("recovered"))[-1]["finish_reason"],"stop")
        self.assertEqual(self.accepts,2)
        self.assertIn("error",(await self.post("bad"))[-1])
        self.assertEqual([r[-1] for r in self.requests].count("bad"),1)
        self.assertEqual((await self.post("next"))[-1]["finish_reason"],"stop")
        self.assertEqual([r[-1] for r in self.requests].count("next"),1)
        status=await self.worker.get("/status")
        self.assertEqual(status.json()["active"],0)

    async def test_minimax_terminal_body_reuses_real_http_connection(self):
        # The production MiniMax configuration still requires the official
        # HTTPS endpoint. Override only the test transport destination.
        endpoint=self.base.removesuffix("/v1")+"/anthropic/v1/messages"
        class LocalMiniMax(ApiLLMConfig):
            @property
            def endpoint(self):return endpoint
        cfg=LocalMiniMax("","MiniMax-M3","fixture-minimax",provider="minimax")
        pool=self.app.state.provider_pool
        for n in range(2):
            t=Timing("worker")
            async with pool.lease(route("m","minimax"),cfg) as client:
                outputs=[v async for v in stream_chat(cfg,[{"role":"user","content":"minimax"}],client=client,timing=t)]
            self.assertEqual(outputs[-1].finish_reason,"stop")
            self.assertEqual(outputs[-1].text,"minimax")
            self.assertEqual("tcp_start_ms" in t.points,n==0)
            self.assertIn("drain_end_ms",t.points)
        self.assertEqual(self.accepts,1)
        self.assertEqual([r[1] for r in self.requests],["fixture-minimax"]*2)
        self.assertTrue(all(r[2] is None for r in self.requests))

    async def test_actual_native_shared_adapter_head_stdout_and_queue(self):
        # Execute the repository's real NativeApiStageClient and SharedClient.
        # Stub only upstream heavyweight output classes; Worker and provider
        # stream are the real private ASGI/HTTP loopback fixture.
        import io
        import logging
        import os
        from contextlib import redirect_stdout
        from pathlib import Path
        import runpy
        import sys
        from types import ModuleType,SimpleNamespace as NS
        from unittest.mock import AsyncMock,Mock
        from omniduplex_native.api_profile import REQUEST_KEY,TIMEOUT_ENV
        from omniduplex_native.api_routes import ROUTE_INFO
        from omniduplex_native.shared_llm import wrap_client
        modules={}
        for name in ("vllm","vllm.outputs","vllm.v1","vllm.v1.engine","vllm.v1.engine.output_processor",
                     "vllm_omni","vllm_omni.engine"):
            modules[name]=ModuleType(name)
        modules["vllm.outputs"].CompletionOutput=NS
        modules["vllm.outputs"].RequestOutput=NS
        modules["vllm.v1.engine"].FinishReason=NS(ERROR="error",LENGTH="length",STOP="stop")
        modules["vllm.v1.engine.output_processor"].OutputProcessorOutput=NS
        modules["vllm_omni.engine"].OmniEngineCoreOutput=NS
        modules["vllm_omni.engine"].OmniEngineCoreOutputs=NS
        native=ModuleType("omniduplex_native.api_native_stage")
        with patch.dict(sys.modules,modules):
            native.__dict__.update(runpy.run_path(str(Path(__file__).resolve().parents[1]/"plugins/omniduplex_native/api_native_stage.py")))
        local=NS(add_request_async=AsyncMock(),get_output_async=asyncio.Queue().get,
                 abort_requests_async=AsyncMock(),shutdown=Mock())
        with patch.dict(sys.modules,{"omniduplex_native.api_native_stage":native}),patch.dict(os.environ,{TIMEOUT_ENV:"2"}):
            shared=wrap_client(local,NS(stage_id=2),NS(),0)
        def native_request(rid,prompt):
            r=route("a")
            data={"route":r,"messages":[{"role":"user","content":prompt}],"tools":[]}
            entries={ROUTE_INFO:NS(scalar_data=json.dumps(r)),REQUEST_KEY:NS(scalar_data=json.dumps(data))}
            return NS(request_id=rid,sampling_params=NS(n=1),additional_information=NS(entries=entries))
        original=httpx.AsyncClient
        def client(**kw):
            if kw.get("base_url")=="http://llm-api":
                kw["transport"]=httpx.ASGITransport(app=self.app)
            return original(**kw)
        capture=io.StringIO()
        logger=logging.getLogger("omniduplex_native.api_llm_timing")
        old=logger.level
        logger.setLevel(logging.WARNING)
        try:
            self.assertFalse(logger.isEnabledFor(logging.INFO))
            with redirect_stdout(capture),patch("omniduplex_native.api_worker.httpx.AsyncClient",side_effect=client):
                await shared.add_request_async(native_request("private_input_one","native-success"))
                first=await asyncio.wait_for(shared.get_output_async(),2)
                self.assertEqual(first.outputs[0].api_event.output.text,"native-success")
                terminal=await asyncio.wait_for(shared.get_output_async(),2)
                self.assertEqual(terminal.outputs[0].finish_reason,"stop")
                await shared.add_request_async(native_request("private_input_two","bad"))
                error=await asyncio.wait_for(shared.get_output_async(),2)
                self.assertEqual(error.outputs[0].finish_reason,"error")
                before=len(self.requests)
                await shared.add_request_async(native_request("private_input_three","never-send"))
                await shared.abort_requests_async(["private_input_three"])
                self.assertEqual(len(self.requests),before)
                await shared.api._transport.aclose()
                shared.shutdown()
        finally:
            logger.setLevel(old)
        lines=[json.loads(line.split("API LLM timing ",1)[1]) for line in capture.getvalue().splitlines() if line.startswith("API LLM timing ")]
        self.assertEqual([r["outcome"] for r in lines],["success","failed","cancelled"])
        self.assertEqual(len({r["request_ref"] for r in lines}),3)
        success=lines[0]
        self.assertLessEqual(success["head_dispatch_ms"],success["head_task_start_ms"])
        self.assertLessEqual(success["head_task_start_ms"],success["head_rpc_start_ms"])
        self.assertLessEqual(success["head_first_text_ms"],success["head_first_output_enqueued_ms"])
        self.assertLessEqual(success["head_first_output_enqueued_ms"],success["head_first_output_dequeued_ms"])
        self.assertLessEqual(success["head_terminal_enqueued_ms"],success["head_terminal_dequeued_ms"])
        self.assertGreaterEqual(success["total_ms"],success["head_terminal_dequeued_ms"])
        self.assertIsNone(lines[2]["head_task_start_ms"])
        worker_refs={kw["request_ref"] for c,e,kw in self.logs if c=="llm" and e=="llm.request.timing.finished"}
        self.assertEqual(worker_refs,{lines[0]["request_ref"],lines[1]["request_ref"]})
        self.assertFalse(any(x in capture.getvalue() for x in ("private_input","native-success","fixture-key","never-send")))
        self.assertEqual(local.add_request_async.await_count,0)
        self.assertEqual(len(shared.api._transport._timings),0)

    async def test_head_rpc_correlated_without_forwarding(self):
        # Actual private stream_worker function through its established
        # transport contract to the same ASGI Worker, real provider TCP.
        original=httpx.AsyncClient
        def client(**kw):
            if kw.get("base_url")=="http://llm-api":
                kw["transport"]=httpx.ASGITransport(app=self.app)
            return original(**kw)
        t=Timing("head")
        t.mark("head_dispatch_ms")
        with patch("omniduplex_native.api_worker.httpx.AsyncClient",side_effect=client):
            outputs=[o async for o in stream_worker(WorkerEndpoint("/unused",2),
                 [{"role":"user","content":"head"}],route=route("a"),timing=t)]
        self.assertEqual(outputs[-1].finish_reason,"stop")
        rows=[(c,k) for c,e,k in self.logs if e=="llm.request.timing.finished"]
        self.assertEqual({c for c,_ in rows},{"cascade","llm"})
        self.assertEqual({k["request_ref"] for _,k in rows},{t.ref})
        self.assertIsNone(self.requests[-1][3])
        resolver=[k for c,e,k in self.logs if e=="provider.resolver.timing.finished"]
        self.assertEqual(resolver[-1]["request_ref"],t.ref)


class Boundaries(unittest.IsolatedAsyncioTestCase):
    async def test_scope_age_and_busy_fallback(self):
        now=[0.]
        config=ApiLLMConfig("http://127.0.0.1:1/v1","llm","one")
        pool=LLMHTTPPool(2,scopes=1,now=lambda:now[0],idle=3,age=10)
        async with pool.lease(route("a"),config) as a:
            async with pool.lease(route("b","other"),config) as b:
                self.assertIsNot(a,b)
                self.assertEqual(len(pool.entries),1)
            self.assertTrue(b.is_closed)
        now[0]=4
        await pool.sweep()
        self.assertTrue(a.is_closed)
        async with pool.lease(route("a"),config) as c:
            async with pool.lease(route("c"),replace(config,api_key="new")) as d:
                self.assertIsNot(c,d);self.assertFalse(c.is_closed)
                self.assertEqual(len(pool.entries),1)
            self.assertFalse(c.is_closed)
        self.assertTrue(c.is_closed)
        now[0]=15
        await pool.sweep()
        self.assertTrue(d.is_closed)
        await pool.close()

    async def test_pending_old_authority_cannot_repopulate(self):
        config=ApiLLMConfig("http://127.0.0.1:1/v1","llm","one")
        pool=LLMHTTPPool(2)
        old=pool.begin(route("a"))
        newer=pool.begin(route("c"))
        async with pool.lease(route("c"),replace(config,api_key="new"),newer) as fresh:
            with self.assertRaises(ApiLLMError):
                async with pool.lease(route("a"),config,old):
                    self.fail("stale config repopulated")
            await pool.invalidate(route("a"))
            self.assertFalse(fresh.is_closed)
        pool.release_ticket(old)
        pending=pool.begin(route("c"))
        await pool.invalidate(route("c"))
        with self.assertRaises(ApiLLMError):
            async with pool.lease(route("c"),config,pending):
                self.fail("revoked config repopulated")
        pool.release_ticket(pending)
        # A new successful lookup after the failure is allowed.
        async with pool.lease(route("c"),config,pool.begin(route("c"))) as recovered:
            self.assertIsNot(recovered,fresh)
        await pool.close()
