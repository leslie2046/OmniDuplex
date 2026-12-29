import asyncio
import json
from types import SimpleNamespace as Box
import unittest
from threading import Thread
from fastapi import FastAPI
from fastapi.testclient import TestClient
from websockets.sync.server import serve
from unittest.mock import AsyncMock, Mock, patch

from starlette.datastructures import QueryParams

from app import gateway, mcp_executor
from app.mcp_relay import McpRelay
from app.performance import TraceWriter
from app.protocol import LLM_ACK_FIELD
from app.wire_profile import WireProfile, ReasoningLane, REASONING_DELTA, REASONING_DONE
from tests.test_shared_cascade import settings


def profile(query="protocol=od-v2"):
    return WireProfile.from_query(QueryParams(query))


def encoded(kind, **fields):
    return json.dumps({"type": kind, **fields}, ensure_ascii=False)


class WireProfileTest(unittest.TestCase):
    def test_negotiation(self):
        self.assertEqual(profile("").diagnostics, profile().diagnostics)
        self.assertFalse(profile("").wants("mcp"))
        self.assertFalse(profile().wants("performance"))
        self.assertTrue(profile("diagnostics=mcp").wants("mcp"))
        self.assertTrue(profile("protocol=od-v2&diagnostics=performance,mcp").wants("mcp"))
        for invalid in ("protocol=bad", "protocol=legacy", "protocol=od-v2&protocol=legacy",
                        "protocol=od-v2&diagnostics=mcp,mcp", "protocol=od-v2&diagnostics=internal",
                        "protocol=od-v2&diagnostics=mcp&diagnostics=performance"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                profile(invalid)

    def test_retired_aliases_never_translated_and_terminal_independent_sessions(self):
        a, b = profile(), profile()
        item = {"id": "i", "status": "in_progress"}
        added = encoded("conversation.item.added", item=item)
        done = encoded("conversation.item.done", item={**item, "status":"completed"})
        for lane in (a,b):
            self.assertEqual(lane.project(added), added)
            self.assertIsNone(lane.project(encoded("conversation.item.created", item=item)))
            self.assertIsNone(lane.project(encoded("response.text.delta", delta="abc")))
            self.assertIsNone(lane.project(encoded("response.audio.delta", delta="abc")))
            self.assertEqual(lane.project(done), done)

    def test_empty_transcript_and_controls(self):
        w = profile()
        self.assertIsNone(w.project(encoded("response.output_audio_transcript.delta", delta="")))
        self.assertIsNone(w.project(encoded("rate_limits.updated", rate_limits=[])))
        for event in (
            encoded("response.output_audio_transcript.delta", delta="", metadata={"vllm_omni":{"sequence":1}}),
            encoded("response.output_audio_transcript.done", transcript=""),
            encoded("rate_limits.updated", rate_limits=[{"name":"requests","remaining":2}]),
            encoded("response.listen", response={"metadata":{"reason":"response_judge"}}),
            encoded("response.done", response={"id":"r","status":"cancelled"}),
            encoded("input_audio_buffer.committed", item_id="i"),
            encoded("conversation.item.input_audio_transcription.partial", revision=2, partial_transcript="hi"),
            encoded("response.function_call_arguments.done", call_id="c", arguments="{}"),
            encoded("output_audio_buffer.cleared", response_id="r"),
            encoded("error", error={"code":"provider_error"}),
        ):
            self.assertEqual(w.project(event), event)

    def test_ga_shaped_fields_and_rate_boundary(self):
        w = profile()
        event = {"type":"session.update", "session":{
            "type":"realtime", "output_modalities":["audio"], "max_output_tokens":64,
            "audio":{"input":{"format":{"type":"audio/pcm","rate":16000},"turn_detection":None},
                     "output":{"format":{"type":"audio/pcm","rate":24000}}}}}
        w.normalize_upload(event)
        session = event["session"]
        self.assertEqual(session["modalities"], ["text","audio"])
        self.assertEqual(session["max_tokens"], 64)
        self.assertEqual(session["sample_rate_hz"], 16000)
        self.assertIsNone(session["turn_detection"])
        with self.assertRaises(ValueError):
            w.normalize_upload({"type":"input_audio_buffer.append","audio":"AAAA"})
        ack = json.loads(w.project(encoded("session.updated",session={"modalities":["text","audio"],
              "audio":{"input":{"format":{"type":"audio/pcm","rate":16000}}}})))
        self.assertEqual(ack["session"]["output_modalities"],["audio"])
        w.normalize_upload({"type":"input_audio_buffer.append","audio":"AAAA"})
        w.project(encoded("session.updated",session={"modalities":["text"]}))
        w.normalize_upload({"type":"input_audio_buffer.append","audio":"AAAA"})
        with self.assertRaises(ValueError):
            w.normalize_upload({"type":"input_audio_buffer.append","audio":"AAAA","sample_rate_hz":24000})
        w.project(encoded("session.updated",session={"modalities":["text","audio"],
                  "audio":{"input":{"format":{"type":"audio/pcm","rate":24000}}}}))
        with self.assertRaises(ValueError):
            w.normalize_upload({"type":"input_audio_buffer.append","audio":"AAAA"})

    def test_ga_defaults_are_not_misinterpreted(self):
        for session in (
            {"type":"transcription"},
            {"type":"realtime","output_modalities":["audio","text"]},
            {"type":"realtime","modalities":["text"],"output_modalities":["text"]},
            {"type":"realtime","max_output_tokens":"inf"},
            {"type":"realtime","audio":{"input":{"format":{"type":"audio/pcm","rate":24000}}}},
            {"type":"realtime","audio":{"output":{"voice":"unsupported"}}},
            {"type":"realtime","audio":{"input":{"format":{"type":"audio/pcm","rate":16000}}},
             "sample_rate_hz":24000},
        ):
            with self.subTest(session=session), self.assertRaises(ValueError):
                profile().normalize_upload({"type":"session.update","session":session})
        w = profile()
        w.normalize_upload({"type":"session.update","session":{"type":"realtime","output_modalities":["text"]}})
        with self.assertRaises(ValueError):
            w.normalize_upload({"type":"input_audio_buffer.append","audio":"AAAA"})


class ReasoningProjectionTest(unittest.TestCase):
    def test_transient_shape_limits_and_response_ownership(self):
        lane = ReasoningLane()
        delta = dict(type=REASONING_DELTA, response_id="r", segment_id="a"*32, delta="public")
        done = dict(type=REASONING_DONE, response_id="r", segment_id="a"*32, status="completed", duration_ms=12)
        self.assertTrue(profile("diagnostics=reasoning").wants("reasoning"))
        self.assertIsNone(profile("diagnostics=reasoning").project(json.dumps(delta)))
        self.assertIsNone(lane.project(delta))
        lane.observe_public(dict(type="response.created", response={"id":"r"}))
        for invalid in ({**delta,"response_id":"other"}, {**delta,"delta":" "},
                        {**delta,"delta":"界"*1400}, {**delta,"signature":"hidden"},
                        {**delta,"type":"response.reasoning_content.delta"}):
            self.assertIsNone(lane.project(invalid))
        self.assertIsNone(lane.project(done))
        self.assertEqual(delta, lane.project(delta))
        self.assertEqual(done, lane.project(done))
        self.assertIsNone(lane.project(delta))
        self.assertIsNone(lane.project(done))
        self.assertIsNotNone(lane.project({**delta,"segment_id":"b"*32}))
        lane.cancel({"response_id":"r"})
        self.assertIsNone(lane.project({**delta,"segment_id":"b"*32}))
        terminal = lane.observe_public(dict(type="response.done", response={"id":"r","status":"cancelled"}))
        self.assertEqual(terminal, [dict(type=REASONING_DONE,response_id="r",segment_id="b"*32,status="cancelled")])
        lane.observe_public(dict(type="response.created",response={"id":"speech","metadata":{"source":"speech"}}))
        self.assertIsNone(lane.project({**delta,"response_id":"speech"}))
        lane.observe_public(dict(type="response.created",response={"id":"next"}))
        self.assertIsNone(lane.project(delta))
        self.assertIsNotNone(lane.project({**delta,"response_id":"next"}))

    def test_budget_and_terminal(self):
        lane = ReasoningLane()
        lane.observe_public(dict(type="response.created",response={"id":"r"}))
        delta = dict(type=REASONING_DELTA,response_id="r",segment_id="a"*32,delta="x"*4096)
        for _ in range(16): self.assertIsNotNone(lane.project(delta))
        self.assertIsNone(lane.project(delta))
        self.assertIsNotNone(lane.project(dict(type=REASONING_DONE,response_id="r",segment_id="a"*32,status="completed")))

class GatewayWebSocketTest(unittest.TestCase):
    def test_real_websocket_entrypoint_and_upstream(self):
        cfg=settings()
        observed=[]
        def upstream(ws):
            initial=json.loads(ws.recv(timeout=3))
            observed.append(initial)
            item={"id":"i","role":"assistant","status":"in_progress"}
            for event in (
                {"type":"session.updated","session":{"model":initial["session"]["model"],
                     "modalities":["text"],LLM_ACK_FIELD:"local"}},
                {"type":"response.created","response":{"id":"r","modalities":["text"]}},
                {"type":"conversation.item.added","item":item},
                {"type":"conversation.item.created","item":item},
                {"type":"response.output_text.delta","response_id":"r","delta":"fixture"},
                {"type":"response.done","response":{"id":"r","status":"completed"}},
            ):
                ws.send(json.dumps(event))
        with serve(upstream,"127.0.0.1",0) as server:
            port=server.socket.getsockname()[1]
            target=f"ws://127.0.0.1:{port}/v1/realtime"
            worker=Thread(target=server.serve_forever,daemon=True)
            worker.start()
            try:
                grant=gateway.Grant("s",1,"app",1,"cascade",target,"key",None)
                trace=Mock(close=AsyncMock(),drain=Mock(return_value=[]),drain_latency=Mock(return_value=[]))
                app=FastAPI()
                app.include_router(gateway.gateway_router(cfg,None))
                # Authentication and lease DB calls are isolated; the actual
                # ASGI endpoint and loopback upstream WebSocket are used.
                with (patch.object(gateway,"authorize",return_value=grant),
                      patch.object(gateway,"still_authorized",return_value=True),
                      patch.object(gateway,"renew",return_value=True),
                      patch.object(gateway,"finish"),
                      patch.object(gateway,"TraceWriter",return_value=trace),
                      TestClient(app) as client,
                      client.websocket_connect("/v1/realtime?model=cascade&protocol=od-v2") as socket):
                    socket.send_json({"type":"session.update","session":{"type":"realtime",
                                    "output_modalities":["text"],"turn_detection":None}})
                    ack=socket.receive_json()
                    self.assertEqual(ack["session"]["output_modalities"],["text"])
                    self.assertNotIn(LLM_ACK_FIELD,ack["session"])
                    self.assertEqual(socket.receive_json()["type"],"response.created")
                    self.assertEqual(socket.receive_json()["type"],"conversation.item.added")
                    self.assertEqual(socket.receive_json()["type"],"response.output_text.delta")
                    self.assertEqual(socket.receive_json()["response"]["status"],"completed")
                self.assertEqual(observed[0]["session"]["modalities"],["text"])
                self.assertNotIn("output_modalities",observed[0]["session"])
            finally:
                server.shutdown()
                worker.join(timeout=3)

    def test_reasoning_subscription_real_entrypoint_and_trace_isolation(self):
        from app.api_binding import Binding
        for subscribe, mcp_enabled in ((True,False),(False,False),(True,True),(False,True)):
            with self.subTest(subscribe=subscribe, mcp_enabled=mcp_enabled):
                cfg = settings(mcp_executor_enabled=mcp_enabled)
                mcp_received = []
                original_observe = McpRelay.observe
                async def observe(self, raw):
                    mcp_received.append(raw)
                    return await original_observe(self, raw)
                def upstream(ws):
                    initial = json.loads(ws.recv(timeout=3))
                    delta = dict(type=REASONING_DELTA,response_id="r",segment_id="a"*32,delta="public fixture")
                    for event in (
                        delta,  # no acknowledged route or response
                        {"type":"session.updated","session":{"model":initial["session"]["model"],"modalities":["text"],LLM_ACK_FIELD:"route"}},
                        {"type":"response.created","response":{"id":"r","modalities":["text"]}},
                        {**delta,"response_id":"other"}, {**delta,"signature":"opaque"}, delta,
                        {"type":"response.output_text.delta","response_id":"r","delta":"answer"},
                        {"type":"response.done","response":{"id":"r","status":"completed"}}, delta,
                        {"type":"session.closed"},
                    ): ws.send(json.dumps(event))
                with serve(upstream,"127.0.0.1",0) as server:
                    worker=Thread(target=server.serve_forever,daemon=True); worker.start()
                    try:
                        target=f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime"
                        binding=Binding("m","p",1,1,"model","alias","provider",target,"managed:model","route")
                        grant=gateway.Grant("s",1,"app",1,"cascade",target,"key",None,binding=binding)
                        trace=Mock(close=AsyncMock(),drain=Mock(return_value=[]),drain_latency=Mock(return_value=[]))
                        app=FastAPI(); app.include_router(gateway.gateway_router(cfg,None))
                        suffix="&diagnostics=reasoning" if subscribe else ""
                        with (patch.object(gateway,"authorize",return_value=grant),
                              patch.object(gateway,"still_authorized",return_value=True),
                              patch.object(gateway,"renew",return_value=True),patch.object(gateway,"finish"),
                              patch.object(gateway,"TraceWriter",return_value=trace),
                              patch.object(mcp_executor,"definitions",AsyncMock(return_value=([],{}))),
                              patch.object(McpRelay,"observe",observe),TestClient(app) as client,
                              client.websocket_connect("/v1/realtime?model=cascade&protocol=od-v2"+suffix) as socket):
                            socket.send_json({"type":"session.update","session":{"type":"realtime","output_modalities":["text"],"turn_detection":None}})
                            self.assertEqual(socket.receive_json()["type"],"session.updated")
                            self.assertEqual(socket.receive_json()["type"],"response.created")
                            if subscribe: self.assertEqual(socket.receive_json()["delta"],"public fixture")
                            self.assertEqual(socket.receive_json()["delta"],"answer")
                            if subscribe:
                                self.assertEqual(socket.receive_json(),dict(type=REASONING_DONE,response_id="r",segment_id="a"*32,status="completed"))
                            self.assertEqual(socket.receive_json()["type"],"response.done")
                            self.assertEqual(socket.receive_json()["type"],"session.closed")
                        self.assertNotIn("public fixture", repr(trace.method_calls))
                        self.assertNotIn("public fixture", repr(mcp_received))
                        if mcp_enabled:
                            self.assertTrue(any("answer" in event for event in mcp_received))
                    finally:
                        server.shutdown(); worker.join(timeout=3)

    def test_invalid_query_is_rejected_before_authentication_db(self):
        for query in ("protocol=unexpected","protocol=od-v2&protocol=legacy",
                      "protocol=od-v2&diagnostics=unknown","model=cascade&url=bad"):
            self.assertIsNone(gateway.authorize(None,None,Box(query_params=QueryParams(query))))


class GatewayWireTest(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_mcp_diagnostics_does_not_skip_authorized_tool_or_continuation(self):
        sent, notices = [], []
        async def forward(raw):
            sent.append(json.loads(raw))
        async def notice(event):
            notices.append(event)
        execute = AsyncMock(side_effect=lambda *args: Box(request_id=args[-2],status="completed",
                                                          elapsed_ms=4,output="fixture-result"))
        relay = McpRelay(None,None,Box(key_id=None),Box(send=forward),Box(send_json=notice))
        relay.diagnostics=False
        relay.routes={"tool":object()}
        with patch.object(mcp_executor,"execute",execute):
            await relay.observe(encoded("response.created",response={"id":"r"}))
            await relay.observe(encoded("response.function_call_arguments.done",response_id="r",call_id="c",
                                        name="tool",arguments="{}"))
            await asyncio.wait_for(asyncio.gather(*list(relay.tasks)),2)
            await relay.observe(encoded("response.done",response={"id":"r","status":"completed"}))
            await relay.observe(encoded("conversation.item.done",item={"type":"function_call_output","call_id":"c"}))
            await relay.maybe_follow()
        execute.assert_awaited_once()
        self.assertEqual(notices,[])
        self.assertEqual([e["type"] for e in sent],["conversation.item.create","response.create"])
        self.assertEqual(sent[0]["item"]["call_id"],"c")
        await relay.close()


    async def test_actual_gateway_relay_filters_only_public_output(self):
        traces = {}
        self.assertIs(gateway.TraceWriter, TraceWriter)

        async def exercise(session_id, wire):
            cfg = settings()
            grant = gateway.Grant(session_id,1,"app",1,"cascade",cfg.cascade_managed_upstream,"key",None)
            initial = asyncio.Event()
            visible, sent = [], []
            item = {"id":"i","role":"assistant","status":"in_progress"}
            incoming = [
                encoded("session.updated", session={LLM_ACK_FIELD:"local","modalities":["text"]}),
                encoded("response.created", response={"id":"r","modalities":["text"]}),
                encoded("conversation.item.added", item=item),
                encoded("conversation.item.created", item=item),
                encoded("response.output_audio_transcript.delta", response_id="r", delta=""),
                encoded("response.output_text.delta", response_id="r", delta="hello"),
                encoded("conversation.item.done",item={**item,"status":"completed"}),
                encoded("response.done",response={"id":"r","status":"completed"}),
            ]
            class Upstream:
                async def send(self, payload):
                    sent.append(json.loads(payload))
                    initial.set()
                async def __aiter__(self):
                    await initial.wait()
                    for event in incoming:
                        yield event
            opening = {"type":"session.update","session":{"modalities":["text"],"turn_detection":None}}
            async def receive():
                if not initial.is_set():
                    return {"type":"websocket.receive","text":json.dumps(opening)}
                await asyncio.Event().wait()
            async def send_text(raw):
                visible.append(json.loads(raw))
            async def send_json(event):
                visible.append(event)
            socket = Box(receive=receive,send_text=send_text,send_json=send_json)
            trace = Mock(close=AsyncMock(),drain=Mock(side_effect=[[]]*6+[[{"id":"row"}]]),
                         drain_latency=Mock(side_effect=[[]]*6+[[{"type":"console.performance.first_packet"}]]),
                         live_event=Mock(return_value={"type":"console.performance.response"}))
            traces[session_id] = trace
            result = await asyncio.wait_for(gateway.relay(socket,Upstream(),None,cfg,grant,wire),2)
            self.assertEqual(result,("upstream_closed",1000))
            self.assertEqual(len(sent),1)
            self.assertEqual(trace.observe.call_count,len(incoming)-1)
            trace.live_event.assert_called_once()  # cleanup for non-subscribers too
            return [event["type"] for event in visible],sum(len(json.dumps(event,ensure_ascii=False).encode()) for event in visible)
        # A single lexical patch wraps all concurrent relays. Patching the
        # global class separately in each coroutine is not stack-safe: one
        # task can restore another task's exhausted Mock after gather ends.
        # TaskGroup also guarantees that no relay outlives the patch if one fails.
        with patch.object(gateway,"TraceWriter",side_effect=lambda _, session_id, **kw: traces[session_id]):
            async with asyncio.TaskGroup() as group:
                compact_task = group.create_task(exercise("compact",profile()))
                default_task = group.create_task(exercise("default",profile("")))
                diagnostic_task = group.create_task(exercise("diagnostic",profile("protocol=od-v2&diagnostics=performance")))
            compact,compact_bytes = compact_task.result()
            default,default_bytes = default_task.result()
            diagnostic,diagnostic_bytes = diagnostic_task.result()
        self.assertIs(gateway.TraceWriter, TraceWriter)
        self.assertEqual(set(traces), {"compact","default","diagnostic"})
        for trace in traces.values():
            trace.close.assert_awaited_once()
        self.assertNotIn("conversation.item.created",compact)
        self.assertNotIn("response.output_audio_transcript.delta",compact)
        self.assertNotIn("console.performance.response",compact)
        self.assertEqual(default,compact)
        self.assertEqual(default_bytes,compact_bytes)
        self.assertNotIn("conversation.item.created",diagnostic)
        self.assertIn("console.performance.response",diagnostic)
        self.assertEqual(compact[-2:],["conversation.item.done","response.done"])
        self.assertLess(compact_bytes,diagnostic_bytes)



if __name__ == "__main__":
    unittest.main()
