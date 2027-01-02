"""R01: no real Provider, GPU, credentials or network except owned loopback."""
import ast
import asyncio
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace as Box
import unittest
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts"))
spec = importlib.util.spec_from_file_location("r01_runner", ROOT/"scripts/realtime-acceptance.py")
api = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = api
spec.loader.exec_module(api)
from realtime_acceptance_faults import (EXPECTED_CODE, FAULT_PROMPT, FOLLOWUP_PREFIX,
                                         PEER_PREFIX, verify_provider_recovery)

KEY = "od_sk_fixture_r01_not_real"
PROVIDER_PRIVATE = "fixture-upstream-private-503-body"


def local_runner(port, *, peer=False):
    args = api.parser().parse_args(["--url", f"ws://127.0.0.1:{port}/v1/realtime?model=cascade",
                                    "--mode", "staging", "--timeout", "5", "--global-timeout", "10",
                                    "--max-turns", "3" if peer else "2",
                                    "--max-connections", "2" if peer else "1"])
    return api.Runner(args, KEY)


class MockWire:
    """Independent negative wire oracle for the actual SDK reader."""
    def __init__(self, fault=None):
        self.fault = fault
        self.closed = False
        self.prompts = []
        self.first = "fixture-failed-response"
        self.second = "fixture-recovered-response"

    async def handle(self, ws):
        if (ws.request.path != "/v1/realtime?model=cascade&protocol=od-v2"
                or ws.request.headers.get("Authorization") != "Bearer " + KEY):
            await ws.close(1008)
            return
        user = None
        async def send(kind, **kw):
            await ws.send(json.dumps({"type":kind,**kw}))
        try:
            async for raw in ws:
                event = json.loads(raw)
                kind = event["type"]
                if kind == "session.update":
                    ses = {**event["session"],"id":"fixture-session"}
                    await send("session.created",session=ses)
                    await send("session.updated",session=ses)
                elif kind == "conversation.item.create":
                    user = event["item"]
                    self.prompts.append(user["content"][0]["text"])
                    await send("conversation.item.added",item=user)
                    await send("conversation.item.done",item={**user,"status":"completed"})
                elif kind == "response.create":
                    failing = len(self.prompts)==1
                    rid = self.first if failing or self.fault=="reused_response" else self.second
                    iid = rid+"-item"
                    item = {"id":iid,"type":"message","role":"assistant","status":"in_progress","content":[]}
                    await send("response.created",response={"id":rid,"status":"in_progress","output_modalities":["text"]})
                    await send("conversation.item.added",item=item)
                    await send("response.output_item.added",response_id=rid,item=item)
                    if failing:
                        if self.fault=="socket_closed":
                            await ws.close(1011)
                            return
                        code = "internal_error" if self.fault=="wrong_code" else EXPECTED_CODE
                        await send("error",error={"code":code,"message":PROVIDER_PRIVATE})
                        if self.fault == "duplicate_error":
                            await send("error",error={"code":code})
                        if self.fault == "missing_terminal":
                            continue
                        item = {**item,"status":"failed"}
                    else:
                        code = self.prompts[-1].removeprefix(FOLLOWUP_PREFIX)
                        if self.fault == "wrong_answer":
                            code="invalid"
                        await send("response.content_part.added",response_id=rid,item_id=iid,
                                   part={"type":"text","text":""})
                        await send("response.output_text.delta",response_id=rid,item_id=iid,delta=code)
                        await send("response.output_text.done",response_id=rid,item_id=iid,text=code)
                        await send("response.content_part.done",response_id=rid,item_id=iid,part={"type":"text","text":code})
                        item={**item,"status":"completed","content":[{"type":"output_text","text":code}]}
                    await send("response.output_item.done",response_id=rid,item=item)
                    await send("conversation.item.done",item=item)
                    result = {"id":rid,"output":[item],"status":item["status"]}
                    if failing:
                        result["status_details"]={"type":"failed","reason":
                            "internal_error" if self.fault=="wrong_terminal_reason" else EXPECTED_CODE}
                    await send("response.done",response=result)
                    if failing and self.fault=="late_delta":
                        await send("response.output_text.delta",response_id=rid,item_id=iid,delta="stale")
                elif kind == "session.close":
                    self.closed = True
                    await send("session.closed",session_id="fixture-session",reason="client_close")
                    return
        except Exception as exc:
            from websockets.exceptions import ConnectionClosed
            if not isinstance(exc, ConnectionClosed):
                raise


class StagingPreconditions(unittest.IsolatedAsyncioTestCase):
    def test_preflight_dedicated_key_and_mode(self):
        from scripts import realtime_acceptance_r01 as live
        args=dict(mode="staging",confirmed=1,api_key=KEY,
                  reserved_keys=("od_sk_other_fixture",),token="od_fixture_"+"0123456789abcdef"*4,
                  port=18198,require=api.require)
        self.assertEqual(live.preflight(**args).port,18198)
        for overrides,reason in [
            ({"mode":"live"},"r01_fixture_route_unconfirmed"),
            ({"confirmed":0},"r01_fixture_route_unconfirmed"),
            ({"reserved_keys":(KEY,)},"r01_dedicated_fixture_app_key_required"),
            ({"token":"od_fixture_"+"0"*64},"r01_fixture_token_required"),
            ({"port":0},"r01_fixture_port_invalid")]:
            with self.subTest(overrides=overrides),self.assertRaisesRegex(api.CheckError,reason):
                live.preflight(**{**args,**overrides})

    async def test_wrong_route_even_matching_probe_cannot_start_fault(self):
        from scripts import realtime_acceptance_r01 as live
        from contextlib import asynccontextmanager
        calls=[]
        session=Box(session_id="staging-test",session_readback={"max_tokens":64},strict_cancel_tail=False)
        async def turn(prompt,expected,**kw):
            # Model might echo the right answer; no authenticated fixture proof.
            calls.append(prompt)
        session.turn=turn
        @asynccontextmanager
        async def fake_session(*args,**kwargs):
            yield session
        fixture=Box(probe_prompt="synthetic",probe_answer="answer",probe_observed=lambda:False,
                    summary=lambda:{"complete":False})
        class ClosedFixture:
            async def __aenter__(self): return fixture
            async def __aexit__(self,*exc): pass
        # The instance, not its returned context value, owns the proof methods.
        for k,v in vars(fixture).items(): setattr(ClosedFixture,k,staticmethod(v) if callable(v) else v)
        runner=Box(session=fake_session,r01_config=live.Configuration(KEY,"not-a-real-token",18198))
        ev=api.Evidence()
        with patch.object(live,"R01ProviderFixture",return_value=ClosedFixture()):
            with self.assertRaisesRegex(api.CheckError,"r01_fixture_route_proof_missing"):
                await live.run_case(runner,ev,api)
        self.assertEqual(calls,["synthetic"])
        self.assertFalse(ev.checks["real_supplier_fault_verified"])
        self.assertNotIn("controlled_provider_fault_verified",ev.checks)


class WireRecovery(unittest.IsolatedAsyncioTestCase):
    async def run_fixture(self, fault=None):
        from websockets.asyncio.server import serve
        fixture = MockWire(fault)
        ev = api.Evidence()
        from websockets.exceptions import ConnectionClosed
        async with serve(fixture.handle,"127.0.0.1",0) as server:
            runner = local_runner(server.sockets[0].getsockname()[1])
            try:
                async with asyncio.timeout(1.5):
                    await verify_provider_recovery(runner,ev,api,fixture_session=runner.session)
            except (api.CheckError,TimeoutError,ConnectionClosed) as err:
                return err,ev,runner,fixture
            return None,ev,runner,fixture

    async def test_recovery_same_socket_no_raw_fault_body(self):
        err,ev,runner,fixture=await self.run_fixture()
        self.assertIsNone(err)
        self.assertTrue(ev.checks["same_socket_recovered"])
        self.assertEqual((runner.budget.connections,runner.budget.turns,runner.budget.response_creates,
                          ev.graceful_close_acks),(1,2,2,1))
        self.assertTrue(fixture.closed)
        report=json.dumps(dict(checks=ev.checks,turns=ev.turns,errors=ev.server_errors))
        for private in (PROVIDER_PRIVATE,KEY,*fixture.prompts,fixture.first,fixture.second):
            self.assertNotIn(private,report)

    async def test_recovery_negative_wire_boundaries(self):
        for fault,reason,rounds in (
            ("wrong_code","fault_error_code_or_order",1),
            ("duplicate_error","fault_error_code_or_order",1),
            ("wrong_terminal_reason","fault_failed_terminal_invalid",1),
            ("late_delta","fault_late_or_unexpected_event",1),
            ("reused_response","late_response_event",2),
            ("wrong_answer","answer_mismatch",2)):
            with self.subTest(fault=fault):
                err,ev,runner,fixture=await self.run_fixture(fault)
                self.assertIsInstance(err,api.CheckError)
                self.assertEqual(err.code,reason)
                self.assertEqual(runner.budget.response_creates,rounds)
                self.assertFalse(ev.checks.get("same_socket_recovered",False))
                self.assertEqual(len(fixture.prompts),rounds)

    async def test_missing_terminal_or_socket_close_cannot_claim_recovery(self):
        from websockets.exceptions import ConnectionClosed
        for fault,kind in (("missing_terminal",TimeoutError),("socket_closed",ConnectionClosed)):
            with self.subTest(fault=fault):
                err,ev,runner,fixture=await self.run_fixture(fault)
                self.assertIsInstance(err,kind)
                self.assertEqual(runner.budget.response_creates,1)
                self.assertFalse(ev.checks.get("same_socket_recovered",False))



def load_native(root):
    """Run the real pinned Native failure handler and typed event serializers on CPU."""
    from test_realtime_wire_projection import pinned_audio, patched, exec_module, without_engine_imports, EVENT_EDITS
    from omniduplex_native.patch_provider_turn_failure import RUNNER_EDITS
    root = Path(root)
    wire = runpy.run_path(str(root/"protocol/realtime/events.py"))
    duplex = exec_module("od_r01_duplex_wire",without_engine_imports(
        (root/"protocol/duplex/events.py").read_text()),
        **{k:v for k,v in wire.items() if not k.startswith("__")},
        realtime_events=Box(**wire),REALTIME_ERROR_TYPES_BY_CODE={})
    source = patched((root/"engine/duplex/realtime_events.py").read_text(),EVENT_EDITS)
    projector=exec_module("od_r01_projector",without_engine_imports(source),
        **pinned_audio(root),
        **{k:v for k,v in duplex.__dict__.items() if not k.startswith("__")},
        realtime_audio_format_object=lambda _,sample_rate_hz:{"type":"audio/pcm","rate":sample_rate_hz},
        RealtimeInputDefaults=lambda:Box(input_audio_format="pcm16",input_sample_rate_hz=16000,
                                          output_audio_format="pcm16",output_sample_rate_hz=24000))
    runner_source=patched((root/"engine/duplex/session/runner.py").read_text(),RUNNER_EDITS)
    ast_tree=ast.parse(runner_source)
    method=next(n for n in ast.walk(ast_tree) if isinstance(n,ast.FunctionDef) and n.name=="on_stage_failure")
    function=exec_module("od_r01_native_failure",ast.Module(body=[method],type_ignores=[]),
        DuplexSessionState=Box(CLOSED="closed"),CONTEXT_LENGTH_EXCEEDED="context_length_exceeded",
        settle_response_runtime=lambda plugin,session,**kw:session.settled.append(kw)).on_stage_failure
    # Keep the real Native adapter's stage-marker mapping too; its output
    # class constructor is replaced only because the native engine is not
    # installed in this CPU fixture.
    adapter=ast.parse((ROOT/"plugins/omniduplex_native/api_native_stage.py").read_text())
    pack=next(n for n in ast.walk(adapter) if isinstance(n,ast.FunctionDef) and n.name=="_pack")
    pack.decorator_list=[]
    from omniduplex_native.provider_turn_failure import stage_marker
    pack_fn=exec_module("od_r01_native_adapter",ast.Module(body=[pack],type_ignores=[]),
        OmniEngineCoreOutputs=lambda **kw:Box(**kw),ApiRawOutput=lambda **kw:Box(**kw),
        stage_marker=stage_marker)._pack
    return projector,duplex.error_event,function,pack_fn


class NativeMockUpstream:
    """In-memory upstream port; real stages/projector/cleanup, no GPU."""
    def __init__(self, sid, native, transport, ownership, failure_seen, *, partial):
        self.sid=sid
        self.projector,self.error_event,self.fail_stage,self.pack=native
        self.state=self.projector.RealtimeProjectionState(sid,initial_session_update=True)
        self.transport,self.ownership=transport,ownership
        self.failure_seen=failure_seen
        self.partial=partial
        self.queue=asyncio.Queue()
        self.closed=False
        self.prompt=None
        self.counter=0
        self.prompts=[]
        self.rid=self.req=self.failed_request=None
        self.visible_text=""
        self.captured=[]
        self.released=[]
        self.retired=[]
        self.session=Box(state="open",session_id=sid,epoch=1,active_request_id=None,active_response_id=None,
            capabilities=Box(supports_core_resumable_request=False),is_draining_request=lambda _:False,
            playback_for_response=lambda _:Box(as_dict=lambda:{"sent_ms":0}),
            end_response=self.end_response,release_zero_audio_response=self.released.append,settled=[])
        self.runner=Box(session=self.session,memory=Box(on_error=lambda *args:False),plugin=Box(),
                        _emit_error=self.emit_error,emit=self.emit,
                        _retire_pending_function_output=self.retire)
    def end_response(self,**kwargs):
        self.captured.append(kwargs)
        self.session.active_request_id=None
        self.session.active_response_id=None
    def retire(self):
        self.retired.append(True)
        return True
    def put(self,event):
        self.queue.put_nowait(json.dumps(event))
    def emit(self,event):
        for item in self.projector.project_internal_event(self.state,event):
            self.put(replace(item,session_id=self.sid,epoch=1).to_realtime())
    def emit_error(self,code,message):
        self.put(replace(self.error_event(code,message),session_id=self.sid,epoch=1).to_realtime())
    async def send(self,raw):
        from app.protocol import LLM_ACK_FIELD
        event=json.loads(raw)
        kind=event["type"]
        if kind=="session.update":
            acknowledged={**event["session"],"id":self.sid,LLM_ACK_FIELD:"managed-fixture"}
            self.emit({"type":"session.created","session":acknowledged})
        elif kind=="conversation.item.create":
            item=event["item"]
            self.prompt=item["content"][0]["text"]
            self.prompts.append(self.prompt)
            for ack in self.projector.register_user_item(self.state,item):
                self.put(replace(ack,session_id=self.sid,epoch=1).to_realtime())
            self.emit({"type":"conversation.item.created","item":{**item,"status":"completed"}})
        elif kind=="response.create":
            self.counter+=1
            self.req=f"{self.sid}-request-{self.counter}"
            self.rid=f"{self.sid}-response-{self.counter}"
            self.visible_text=""
            self.session.active_request_id=self.req
            self.session.active_response_id=self.rid
            self.ownership[self.req]=self
            self.emit({"type":"response.created","response_id":self.rid,"modalities":["text"]})
            if self.failed_request is not None:
                # Simulate a queued stale Stage error arriving while the next
                # request is active. Only the true owner may be failed.
                from omniduplex_native.provider_turn_failure import stage_marker
                self.fail_stage(self.runner,2,RuntimeError(stage_marker("llm")),
                                request_id=self.failed_request)
                assert self.session.active_request_id==self.req
            await self.transport.add_request_async(self.req,[{"role":"user","content":self.prompt}])
        elif kind=="session.close":
            self.closed=True
            self.emit({"type":"session.closed","session_id":self.sid,"reason":"client_close"})
    def output(self,stage_event):
        rid=self.rid
        if stage_event.error is not None:
            assert stage_event.recoverable
            assert stage_event.request_id==self.req
            # The actual NativeApiStageClient._pack supplies the trusted
            # recoverable marker instead of the free-form provider body.
            marker=self.pack(stage_event,"error",provider_stage="llm").outputs[0].stop_reason
            self.failed_request=self.req
            self.fail_stage(self.runner,2,RuntimeError(marker),request_id=self.req)
            # A repeated failure while ownership is already retired is inert.
            self.fail_stage(self.runner,2,RuntimeError(marker),request_id=self.req)
            self.failure_seen.set()
            return True
        result=stage_event.output
        assert result.text.startswith(self.visible_text)
        delta=result.text[len(self.visible_text):]
        self.visible_text=result.text
        if delta:
            self.emit({"type":"response.output_audio.delta","response_id":rid,"text":delta,"audio":""})
        finished=result.finish_reason is not None
        if finished:
            self.emit({"type":"response.done","response_id":rid,"status":"completed"})
            self.session.active_request_id=None
            self.session.active_response_id=None
        return finished
    async def __aiter__(self):
        while True:
            yield await self.queue.get()


@unittest.skipUnless(os.environ.get("OMNI_R01_GATEWAY_FIXTURE")=="1",
                     "explicit isolated pinned Native + Console dependency gate")
class ProductionFaultPath(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, partial):
        from realtime_fault_provider_fixture import FaultProviderFixture, MALFORMED_PRIVATE
        from websockets.asyncio.server import serve
        from websockets.exceptions import ConnectionClosed
        from omniduplex_native.api_llm import ApiLLMConfig
        from omniduplex_native.api_stage_client import ApiStageClient
        sys.path.insert(0,str(ROOT/"console/backend"))
        from app import gateway
        from app.config import Settings

        native=load_native(os.environ["OMNI_WIRE_PINNED_SOURCE"])
        cfg=Settings(_env_file=None,database_url="postgresql+psycopg://fixture-db",
                     origin="https://example.org",oidc_issuer="https://issuer.example.org",
                     oidc_client_id="fixture-client",oidc_client_secret="fixture-secret",
                     shared_cascade=True,cascade_upstream="ws://native-fixture/v1/realtime",
                     cascade_managed_upstream="ws://native-fixture/v1/realtime",
                     cascade_route_secret="x"*32,api_llm_resolve_token="y"*32,
                     api_asr_resolve_token="z"*32,api_tts_resolve_token="w"*32,mcp_executor_enabled=False)
        ownership={}
        upstreams=[]
        exposed=[]
        async with FaultProviderFixture(partial=partial,synchronize_peer=True) as fixture:
            failure_seen=fixture.failure_seen
            stage=ApiStageClient(ApiLLMConfig(fixture.base_url,"fixture",timeout=5))
            async def dispatch():
                while True:
                    stage_event=await stage.get_output_async()
                    complete=ownership[stage_event.request_id].output(stage_event)
                    if complete:
                        del ownership[stage_event.request_id]
            task=asyncio.create_task(dispatch())
            async def handler(ws):
                self.assertEqual(ws.request.headers.get("Authorization"),"Bearer "+KEY)
                self.assertEqual(ws.request.path,"/v1/realtime?model=cascade&protocol=od-v2")
                sid=f"fixture-native-{len(upstreams)}"
                upstream=NativeMockUpstream(sid,native,stage,ownership,failure_seen,partial=partial)
                upstreams.append(upstream)
                grant=gateway.Grant(sid,1,"fixture-app",1,"cascade",cfg.cascade_managed_upstream,
                                    "fixture-api-key",None,
                                    binding=Box(worker_route="managed-fixture",connection_ref="model:fixture",
                                                model_id="fixture",provider_name="Fixture"))
                async def receive():
                    try:
                        raw=await ws.recv()
                        return {"type":"websocket.receive","text":raw}
                    except ConnectionClosed:
                        return {"type":"websocket.disconnect"}
                async def send_text(raw):
                    exposed.append(raw)
                    await ws.send(raw)
                async def send_json(event):
                    await send_text(json.dumps(event))
                socket=Box(receive=receive,send_text=send_text,send_json=send_json)
                reason,code=await gateway.relay(socket,upstream,None,cfg,grant)
                await ws.close(code,reason)
            def make_trace(*args,**kwargs):
                return Mock(close=AsyncMock(),drain=Mock(return_value=[]),drain_latency=Mock(return_value=[]))
            try:
                with (patch.object(gateway,"TraceWriter",side_effect=make_trace),
                      patch.object(gateway,"still_authorized",return_value=True),
                      patch.object(gateway,"renew",return_value=True)):
                    async with serve(handler,"127.0.0.1",0) as server:
                        runner=local_runner(server.sockets[0].getsockname()[1],peer=True)
                        fault_ev,peer_ev=api.Evidence(),api.Evidence()
                        async def peer_case():
                            async with runner.session(peer_ev) as s:
                                await s.turn(PEER_PREFIX+"PEER_OK","PEER_OK")
                        async with asyncio.timeout(8):
                            async with asyncio.TaskGroup() as tg:
                                tg.create_task(verify_provider_recovery(runner,fault_ev,api,fixture_session=runner.session))
                                tg.create_task(peer_case())
                self.assertTrue(fault_ev.checks["same_socket_recovered"])
                self.assertTrue(peer_ev.turns[-1]["expected_answer_matched"])
                self.assertEqual((runner.budget.connections,runner.budget.turns,runner.budget.response_creates),
                                 (2,3,3))
                self.assertEqual(fault_ev.graceful_close_acks+peer_ev.graceful_close_acks,2)
                self.assertEqual(sum(u.counter for u in upstreams),3)
                failed=next(u for u in upstreams if FAULT_PROMPT in u.prompts)
                self.assertEqual(failed.captured,[{"commit_text":False,"seal_status":"failed"}])
                self.assertEqual(len(failed.released),1)
                self.assertEqual(len(failed.retired),1)
                self.assertEqual(len(failed.session.settled),1)
                self.assertFalse(stage._active)
                self.assertFalse(ownership)
                self.assertTrue(all(u.closed for u in upstreams))
                self.assertEqual(fixture.requests,3)
                self.assertEqual(fixture.counts,{"fault":1,"peer":1,"recovery":1})
                self.assertEqual(fixture.rejected,0)
                self.assertNotIn(PROVIDER_PRIVATE,"".join(exposed))
                self.assertNotIn(MALFORMED_PRIVATE,"".join(exposed))
                self.assertEqual(fault_ev.turns[0]["partial_output_observed"],partial)
            finally:
                try:
                    if task.done() and not task.cancelled():
                        task.result()
                finally:
                    task.cancel()
                    await asyncio.gather(task,return_exceptions=True)
                    await stage.aclose()

    async def test_staging_controlled_fixture_actual_sdk_gateway_native_adapter(self):
        from scripts import realtime_acceptance_r01 as live
        from realtime_r01_provider_fixture import R01ProviderFixture
        from websockets.asyncio.server import serve
        from websockets.exceptions import ConnectionClosed
        from omniduplex_native.api_llm import ApiLLMConfig
        from omniduplex_native.api_stage_client import ApiStageClient
        sys.path.insert(0,str(ROOT/"console/backend"))
        from app import gateway
        from app.config import Settings

        native=load_native(os.environ["OMNI_WIRE_PINNED_SOURCE"])
        cfg=Settings(_env_file=None,database_url="postgresql+psycopg://fixture-db",
                     origin="https://example.org",oidc_issuer="https://issuer.example.org",
                     oidc_client_id="fixture-client",oidc_client_secret="fixture-secret",
                     shared_cascade=True,cascade_upstream="ws://native-fixture/v1/realtime",
                     cascade_managed_upstream="ws://native-fixture/v1/realtime",
                     cascade_route_secret="x"*32,api_llm_resolve_token="y"*32,
                     api_asr_resolve_token="z"*32,api_tts_resolve_token="w"*32,mcp_executor_enabled=False)
        ownership={}
        upstreams=[]
        created=[]
        stage=task=None
        failure_seen=asyncio.Event()
        token="od_fixture_"+"0123456789abcdef"*4
        def fixture_factory(key,**kw):
            # Ephemeral chosen loopback port only for this in-process test.
            import socket
            with socket.socket() as sock:
                sock.bind(("127.0.0.1",0))
                kw["port"]=sock.getsockname()[1]
            fixture=R01ProviderFixture(key,**kw)
            created.append(fixture)
            return fixture
        async def dispatch():
            while True:
                stage_event=await stage.get_output_async()
                if ownership[stage_event.request_id].output(stage_event):
                    del ownership[stage_event.request_id]
        async def handler(ws):
            nonlocal stage,task
            if stage is None:
                from realtime_r01_provider_fixture import MODEL
                stage=ApiStageClient(ApiLLMConfig(created[0].base_url,MODEL,api_key=token,
                                                  timeout=10,provider="xinference"))
                task=asyncio.create_task(dispatch())
            sid=f"fixture-native-live-{len(upstreams)}"
            upstream=NativeMockUpstream(sid,native,stage,ownership,failure_seen,partial=False)
            upstreams.append(upstream)
            grant=gateway.Grant(sid,1,"fixture-app",1,"cascade",cfg.cascade_managed_upstream,
                                "fixture-api-key",None,
                                binding=Box(worker_route="managed-fixture",connection_ref="model:fixture",
                                            model_id="fixture",provider_name="Fixture"))
            async def receive():
                try:
                    return {"type":"websocket.receive","text":await ws.recv()}
                except ConnectionClosed:
                    return {"type":"websocket.disconnect"}
            async def send_json(event):
                await ws.send(json.dumps(event))
            reason,code=await gateway.relay(Box(receive=receive,send_text=ws.send,send_json=send_json),
                                               upstream,None,cfg,grant)
            await ws.close(code,reason)
        def make_trace(*args,**kwargs):
            return Mock(close=AsyncMock(),drain=Mock(return_value=[]),drain_latency=Mock(return_value=[]))
        try:
            with (patch.object(gateway,"TraceWriter",side_effect=make_trace),
                  patch.object(gateway,"still_authorized",return_value=True),
                  patch.object(gateway,"renew",return_value=True),
                  patch.object(live,"R01ProviderFixture",side_effect=fixture_factory)):
                async with serve(handler,"127.0.0.1",0) as server:
                    runner=local_runner(server.sockets[0].getsockname()[1],peer=True)
                    runner.budget.max_turns=4
                    runner.args.timeout=20
                    runner.r01_config=live.Configuration(KEY,token,18198)
                    ev=api.Evidence()
                    async with asyncio.timeout(20):
                        await live.run_case(runner,ev,api)
            self.assertTrue(ev.checks["controlled_provider_fault_verified"])
            self.assertTrue(ev.checks["peer_stream_survived_fault"])
            self.assertTrue(ev.checks["same_socket_recovered"])
            self.assertFalse(ev.checks["real_supplier_fault_verified"])
            self.assertEqual((runner.budget.connections,runner.budget.turns,ev.graceful_close_acks),(2,4,2))
            self.assertEqual(len(upstreams),2)
            self.assertFalse(ownership)
            self.assertFalse(stage._active)
            self.assertTrue(all(u.closed for u in upstreams))
            self.assertNotIn(token,json.dumps(ev.checks))
        finally:
            if task:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
            if stage:
                await stage.aclose()

    async def test_mock_http_error_then_recovery_and_peer(self):
        await self.exercise(False)

    async def test_mock_sse_partial_then_error_recovery_and_peer(self):
        await self.exercise(True)


if __name__=="__main__":
    unittest.main()
