"""F01 fixture-only regression; no real provider, model, network or tool calls."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace as Box
import unittest


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "console/backend"))
spec = importlib.util.spec_from_file_location("f01_runner", ROOT / "scripts/realtime-acceptance.py")
api = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = api
spec.loader.exec_module(api)
from realtime_acceptance_tools import TOOL_NAME, TOOL_SCHEMA, run_function_call


class Fixture:
    """One session with phase-driven typed fixture, no inference or transport."""
    def __init__(self, *, fault=None, pinned=None, semantic=False):
        self.fault, self.pinned = fault, pinned
        self.semantic = semantic or (fault or "").startswith("judge_")
        self.session_readback = {"overlap_policy":"semantic_interrupt" if self.semantic else "barge_in_on_speech"}
        if fault == "judge_wrong_policy":
            self.session_readback["overlap_policy"] = "listen_only"
        self.key = "ordinary-test-key"
        self.tool_key = "dedicated-tool-key"
        self.budget = api.Budget(2, 1)
        self.responses = set()
        self.session_id = "fixture-session"
        self.phase = "ready"
        self.finished = set()
        self.inputs = set()
        self.queue = asyncio.Queue()
        self.uploads = []
        self.n = 0
        self.user = None
        self.result = None
        self.output_attempts = 0
        self.challenge = None
        self.proof = None
        self.tool_item = "fixture-function-item"
        self.call = "fixture-call"
        if pinned is not None:
            from app.shared_session import SharedSession
            from app.wire_profile import WireProfile
            self.guard = SharedSession()
            self.wire = WireProfile()
            self.state = pinned.RealtimeProjectionState(self.session_id)

    def anonymous(self, value):
        return hashlib.sha256(value.encode()).hexdigest()[:16]

    @asynccontextmanager
    async def session(self, ev, **kwargs):
        if kwargs["key"] != self.tool_key or kwargs["expected_tools"] != [TOOL_SCHEMA]:
            raise AssertionError("tool_session_preflight_not_declared")
        if kwargs["session_config"]["tools"] != [TOOL_SCHEMA] or not kwargs["allow_tools"]:
            raise AssertionError("tool_not_declared")
        self.budget.connection()
        yield self

    async def receive(self):
        return await self.queue.get()

    def emit(self, kind, **fields):
        event = {"type": kind, **fields}
        if self.pinned is not None:
            if not self.guard.download(event):
                return
            raw = self.wire.project(json.dumps(event), kind)
            if raw is None:
                return
            event = api.decode_event(raw)
        self.queue.put_nowait(event)

    def native(self, event):
        for frame in self.pinned.project_internal_event(self.state, event):
            wire = frame.to_realtime()
            self.emit(wire.pop("type"), **wire)

    def decision(self, reason, *, user=None, sid=None, old=None, action="listen", policy="semantic_interrupt"):
        sid = self.session_id if sid is None else sid
        meta = {"type":"overlap.decision","session_id":sid,"epoch":0,"policy":policy,
                "action":action,"reason":reason,"input_item_id":self.user if user is None else user,
                "response_id":old}
        if self.fault == "judge_conflicting_meta" and reason == "text_judging":
            meta["reason"] = "text_listen"
        if self.fault == "judge_ignored_group" and reason == "text_judging":
            meta["ignored_input_item_ids"] = ["foreign-private-input"]
        if self.pinned is not None:
            # Actual pinned wire type preserves the same public metadata and
            # session fields as Native's overlap producer.
            wire = self.pinned.OverlapDecision(session_id=sid,epoch=0,policy=policy,
                    action=action,reason=reason,details=meta).to_realtime()
            self.emit(wire.pop("type"),**wire)
        else:
            self.emit("overlap.decision",session_id=sid,epoch=0,policy=policy,
                      action=action,reason=reason,metadata=meta)

    async def send(self, kind, **fields):
        self.uploads.append({"type": kind, **fields})
        if self.pinned is not None:
            if not self.guard.upload({"type": kind, **fields}):
                raise AssertionError("gateway_refused_valid_client_upload")
        if kind == "conversation.item.create":
            item = fields["item"]
            if item["type"] == "message":
                self.user = item["id"]
                self.challenge = item["content"][0]["text"].split("challenge 字符串 ")[1].split("。")[0]
                if self.pinned is not None:
                    for frame in self.pinned.register_user_item(self.state, item):
                        event = frame.to_realtime()
                        self.emit(event.pop("type"), **event)
                    self.native({"type":"conversation.item.created", "item":{**item, "status":"completed"}})
                else:
                    self.emit("conversation.item.added", item=item)
                    self.emit("conversation.item.done", item={**item, "status":"completed"})
                if self.fault == "judge_before_create":
                    # Emit before the item acknowledgement so it cannot be
                    # accidentally consumed as the manual response preface.
                    queued = [self.queue.get_nowait() for _ in range(self.queue.qsize())]
                    self.decision("text_judging")
                    for event in queued:
                        self.queue.put_nowait(event)
            else:
                self.output_attempts += 1
                self.result = item
                self.proof = json.loads(item["output"])["code"]
                if self.proof in self.uploads[0]["item"]["content"][0]["text"]:
                    raise AssertionError("proof_leaked_into_prompt")
                if self.fault == "foreign_ack":
                    self.emit("conversation.item.added", item={**item, "call_id":"another_call"})
                elif self.fault == "ack_done_first":
                    self.emit("conversation.item.done", item=item)
                elif self.fault == "auto_response":
                    self.emit("response.created", response={"id":"early","status":"in_progress"})
                elif self.pinned is not None:
                    self.native({"type":"conversation.item.created", "item": item})
                else:
                    self.emit("conversation.item.added", item=item)
                    self.emit("conversation.item.done", item=item)
                    if self.fault == "duplicate_ack":
                        self.emit("conversation.item.added", item=item)
                    if self.fault == "auto_after_ack":
                        self.emit("response.created", response={"id":"early","status":"in_progress"})
        elif kind == "response.create":
            self.n += 1
            if self.n == 1:
                self.emit_call()
            else:
                self.emit_final()

    def emit_call(self):
        if self.semantic:
            fault = self.fault
            if fault == "judge_missing_judging":
                self.decision("text_released")
            elif fault == "judge_no_decisions":
                pass
            else:
                self.decision("text_judging",
                    user="foreign-private-input" if fault=="judge_foreign" else None,
                    sid="foreign-private-session" if fault=="judge_foreign_session" else None,
                    old="foreign-private-response" if fault=="judge_old" else None,
                    action="barge_in" if fault=="judge_action" else "listen")
                if fault == "judge_duplicate":
                    self.decision("text_judging")
                if fault == "judge_ignore":
                    self.decision("text_listen")
                    return
                if fault == "judge_cancel":
                    self.decision("text_cancelled")
                    return
                if fault == "judge_fallback":
                    self.decision("text_fallback")
                if fault == "judge_unknown":
                    self.decision("PRIVATE_UNRECOGNIZED_REASON")
                if fault != "judge_missing_release":
                    self.decision("text_released")
                if fault == "judge_duplicate_release":
                    self.decision("text_released")
        args = json.dumps({"challenge": self.challenge}, separators=(",", ":"))
        if self.fault == "wrong_arguments":
            args = '{"challenge":"invalid"}'
        if self.fault == "duplicate_keys":
            args = '{"challenge":"invalid","challenge":' + json.dumps(self.challenge) + '}'
        rid = "fixture-tool-response"
        name = "unexpected_external_tool" if self.fault == "wrong_name" else TOOL_NAME
        if self.pinned is not None:
            if self.fault == "placeholder":
                self.native({"type":"response.created","response_id":rid,"modalities":["text"]})
            self.native({"type":"function_call.done", "response_id":rid, "item_id":self.tool_item,
                         "call_id":self.call, "name":name, "arguments":args})
            if self.fault == "placeholder":
                self.native({"type":"response.done","response_id":rid})
            return
        item = dict(id=self.tool_item, type="function_call", call_id=self.call,
                    name=name, arguments=args, status="completed")
        self.emit("response.created", response={"id": rid, "status": "in_progress", "output": []})
        if self.fault == "judge_late":
            self.decision("text_judging")
        self.emit("conversation.item.added", item=item)
        self.emit("response.output_item.added", response_id=rid, item=item, output_index=0)
        self.emit("response.function_call_arguments.delta", response_id=rid, item_id=self.tool_item,
                  call_id="foreign" if self.fault == "call_id_changed" else self.call, delta=args)
        if self.fault != "missing_args_done":
            self.emit("response.function_call_arguments.done", response_id=rid, item_id=self.tool_item,
                      call_id=self.call, arguments=args)
        if self.fault == "duplicate_arg_done":
            self.emit("response.function_call_arguments.done", response_id=rid, item_id=self.tool_item,
                      call_id=self.call, arguments=args)
        self.emit("response.output_item.done", response_id=rid, item=item, output_index=0)
        self.emit("conversation.item.done", item=item)
        terminal = [item]
        if self.fault == "duplicate_terminal_item":
            terminal.append(item)
        self.emit("response.done", response={"id":rid, "status":"completed", "output":terminal})
        if self.fault == "premature_follow":
            self.emit("response.created", response={"id":"early", "status":"in_progress"})
        if self.fault == "late_call_delta":
            self.emit("response.function_call_arguments.delta", response_id=rid, item_id=self.tool_item,
                      call_id=self.call, delta="late")

    def emit_final(self):
        if self.fault == "judge_continuation":
            self.decision("text_judging")
        rid = "fixture-tool-response" if self.fault == "reused_response" else "fixture-final-response"
        text = "wrong" if self.fault == "wrong_answer" else self.proof
        if self.pinned is not None:
            self.native({"type":"response.created","response_id":rid,"modalities":["text"]})
            self.native({"type":"response.output_audio.delta","response_id":rid,
                         "audio":"","text":text[:7]})
            self.native({"type":"response.output_audio.delta","response_id":rid,
                         "audio":"","text":text[7:],"end_of_turn":True})
            return
        iid = "fixture-final-item"
        item = dict(id=iid, type="message", role="assistant", content=[])
        self.emit("response.created", response={"id":rid, "status":"in_progress","output_modalities":["text"]})
        self.emit("conversation.item.added", item=item)
        self.emit("response.output_item.added", response_id=rid, item=item)
        self.emit("response.content_part.added", response_id=rid, item_id=iid, part={"type":"text","text":""})
        if self.fault == "unexpected_second_tool":
            self.emit("response.function_call_arguments.delta", response_id=rid, item_id=self.tool_item,
                      call_id=self.call, delta="{}")
        self.emit("response.output_text.delta", response_id=rid, item_id=iid, delta=text)
        self.emit("response.output_text.done", response_id=rid, item_id=iid, text=text)
        self.emit("response.content_part.done", response_id=rid, item_id=iid, part={"type":"text","text":text})
        item = {**item, "status":"completed", "content":[{"type":"output_text","text":text}]}
        self.emit("response.output_item.done", response_id=rid, item=item)
        self.emit("conversation.item.done", item=item)
        self.emit("response.done", response={"id":rid,"status":"completed","output":[item]})
        if self.fault == "late_response":
            self.emit("response.output_text.delta", response_id=rid, item_id=iid, delta="late")


class FunctionAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_fixed_tool_and_independent_proof(self):
        f, ev = Fixture(), api.Evidence()
        await asyncio.wait_for(run_function_call(f, ev, api), 3)
        self.assertEqual((f.output_attempts, f.n, f.budget.turns, f.budget.response_creates),
                         (1, 2, 2, 2))
        self.assertTrue(ev.checks["continuation_exact_code"])
        self.assertEqual(len(ev.turns), 2)
        report = json.dumps({"checks":ev.checks, "turns":ev.turns})
        for private in (f.challenge, f.proof, f.session_id, f.call, f.tool_item, f.user, f.result["id"]):
            self.assertNotIn(private, report)

    async def test_invalid_call_never_submits_or_continues(self):
        for fault, reason in (("wrong_arguments", "tool_arguments_mismatch"),
                              ("duplicate_keys", "invalid_tool_arguments"),
                              ("wrong_name", "unexpected_tool"),
                              ("call_id_changed", "unexpected_tool_call"),
                              ("missing_args_done", "tool_arguments_not_done"),
                              ("duplicate_arg_done", "tool_arguments_out_of_order"),
                              ("duplicate_terminal_item", "tool_terminal_output_mismatch"),
                              ("premature_follow", "duplicate_or_early_tool_continuation"),
                              ("late_call_delta", "duplicate_or_early_tool_continuation")):
            with self.subTest(fault=fault):
                f = Fixture(fault=fault)
                with self.assertRaises(api.CheckError) as err:
                    await asyncio.wait_for(run_function_call(f, api.Evidence(), api), 2)
                self.assertEqual(err.exception.code, reason)
                self.assertEqual((f.output_attempts, f.n), (0, 1))

    async def test_ack_and_second_response_fail_closed(self):
        for fault, reason, generations in (("foreign_ack","invalid_tool_output_ack",1),
                                            ("ack_done_first","tool_output_ack_out_of_order",1),
                                            ("duplicate_ack","duplicate_or_early_tool_continuation",1),
                                            ("auto_response","response_before_tool_output_ack",1),
                                            ("auto_after_ack","duplicate_or_early_tool_continuation",1),
                                            ("reused_response","duplicate_or_invalid_tool_response",2),
                                            ("unexpected_second_tool","foreign_tool_item",2),
                                            ("wrong_answer","tool_answer_mismatch",2),
                                            ("late_response","late_or_duplicate_tool_event",2)):
            with self.subTest(fault=fault):
                f = Fixture(fault=fault)
                with self.assertRaises(api.CheckError) as err:
                    await asyncio.wait_for(run_function_call(f, api.Evidence(), api), 3)
                self.assertEqual(err.exception.code, reason)
                self.assertEqual((f.output_attempts, f.n), (1, generations))
                self.assertEqual(f.budget.turns, 2)  # reserved before result send

    async def _run_real_runner(self, *, fault=None, readback=True, semantic=False):
        from websockets.asyncio.server import serve
        from websockets.exceptions import ConnectionClosed

        fixture = Fixture(fault=fault,semantic=semantic)
        closed = []

        async def receive_client(ws):
            # Exact dedicated key and explicit single OD-v2 profile; this
            # fixture is loopback-only and has no real gateway/provider key.
            if ws.request.headers.get("Authorization") != "Bearer od_sk_fixturetool":
                await ws.close(1008)
                return
            if ws.request.path != "/v1/realtime?model=cascade&protocol=od-v2":
                await ws.close(1008)
                return
            try:
                async for raw in ws:
                    event = json.loads(raw)
                    kind = event.pop("type")
                    event.pop("event_id", None)
                    if kind == "session.update":
                        session = event["session"]
                        if session["tools"] != [TOOL_SCHEMA] or session["output_modalities"] != ["text"]:
                            raise AssertionError("invalid_tool_configuration")
                        ack = {**session, **fixture.session_readback, "id": fixture.session_id}
                        if not readback:
                            ack["tools"] = []
                        fixture.emit("session.created", session=ack)
                        fixture.emit("session.updated", session=ack)
                    elif kind == "session.close":
                        closed.append(True)
                        await ws.send(json.dumps({"type":"session.closed", "reason":"client_close",
                                                  "session_id": fixture.session_id}))
                        return
                    else:
                        await fixture.send(kind, **event)
                    while not fixture.queue.empty():
                        await ws.send(json.dumps(fixture.queue.get_nowait()))
            except ConnectionClosed:
                return

        async with serve(receive_client, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            args = api.parser().parse_args(["--url", f"ws://127.0.0.1:{port}/v1/realtime?model=cascade",
                                           "--mode", "staging", "--suite", "tools", "--max-turns", "2",
                                           "--max-connections", "1", "--timeout", "3", "--global-timeout", "5"])
            cases, turns, connections = api.prepare(args)
            self.assertEqual((cases, turns, connections), (("F01",), 2, 1))
            report = api.report_base(args, cases, turns, connections)
            code = await api.execute(args, "od_sk_fixturebase", report, cases, tool_key="od_sk_fixturetool")
        return code, report, fixture, closed

    async def test_actual_loopback_runner_and_close_and_report(self):
        code, report, f, closed = await self._run_real_runner()
        self.assertEqual((code, report["status"], closed), (0, "PASS", [True]), report)
        attempts = report["cases"][0]["attempts"]
        self.assertEqual((attempts["input_turns"], attempts["response_creates"],
                          attempts["connections"], attempts["graceful_close_acks"]), (2,2,1,1))
        self.assertEqual((f.output_attempts, f.n), (1,2))
        payload = json.dumps(report)
        for private in (f.challenge, f.proof, f.session_id, f.call, f.user, f.result["id"],
                        "od_sk_fixturetool", "od_sk_fixturebase"):
            self.assertNotIn(private, payload)

    async def test_actual_loopback_rejects_tool_readback_and_early_or_wrong_ack(self):
        code, report, f, closed = await self._run_real_runner(readback=False)
        self.assertEqual((code, report["status"], f.n, f.output_attempts, closed),
                         (2, "BLOCKED", 0, 0, [True]), report)
        for fault, reason in (("foreign_ack","invalid_tool_output_ack"),
                              ("auto_after_ack","duplicate_or_early_tool_continuation")):
            with self.subTest(fault=fault):
                code, report, f, closed = await self._run_real_runner(fault=fault)
                self.assertEqual((code, report["status"], report["cases"][0]["reason"],
                                  f.n, f.output_attempts, closed),
                                 (1, "FAIL", reason, 1, 1, [True]), report)
                self.assertEqual(report["actual_turn_send_attempts"], 2)
                self.assertEqual(report["actual_response_create_attempts"], 1)

    async def test_actual_loopback_semantic_preface_and_strict_negative_cases(self):
        code, report, f, closed = await self._run_real_runner(semantic=True)
        self.assertEqual((code,report["status"],f.n,f.output_attempts,closed),(0,"PASS",2,1,[True]),report)
        self.assertEqual(report["cases"][0]["checks"]["tool_text_decisions"],
                         {"initial":{"text_judging":1,"text_released":1},"continuation":{}})
        for fault, verdict, reason, creates, outputs in (
            ("judge_foreign","FAIL","foreign_tool_text_decision",1,0),
            ("judge_foreign_session","FAIL","foreign_tool_text_decision",1,0),
            ("judge_old","FAIL","foreign_tool_text_decision",1,0),
            ("judge_action","FAIL","tool_text_decision_contract",1,0),
            ("judge_wrong_policy","FAIL","tool_text_decision_contract",1,0),
            ("judge_conflicting_meta","FAIL","tool_text_decision_contract",1,0),
            ("judge_ignored_group","FAIL","foreign_tool_text_decision",1,0),
            ("judge_duplicate","FAIL","tool_text_decision_order",1,0),
            ("judge_duplicate_release","FAIL","tool_text_decision_order",1,0),
            ("judge_missing_judging","FAIL","tool_text_decision_order",1,0),
            ("judge_missing_release","FAIL","tool_text_decision_order",1,0),
            ("judge_no_decisions","FAIL","tool_text_decision_order",1,0),
            ("judge_ignore","FAIL","tool_input_ignored",1,0),
            ("judge_cancel","FAIL","tool_input_cancelled",1,0),
            ("judge_fallback","BLOCKED","tool_judge_unconfirmed",1,0),
            ("judge_unknown","FAIL","unexpected_tool_text_decision",1,0),
            ("judge_late","FAIL","unexpected_tool_text_decision_phase",1,0),
            ("judge_before_create","FAIL","response_before_input_ack",0,0),
            ("judge_continuation","FAIL","unexpected_tool_text_decision_phase",2,1),
        ):
            with self.subTest(fault=fault):
                code, report, f, closed = await self._run_real_runner(fault=fault)
                c = report["cases"][0]
                self.assertEqual((code,report["status"],c["reason"],f.n,f.output_attempts,closed),
                                 (2 if verdict=="BLOCKED" else 1,verdict,reason,creates,outputs,[True]),report)
                self.assertEqual(c["attempts"]["response_creates"],creates)
                self.assertEqual(c["attempts"]["graceful_close_acks"],1)
                if fault in ("judge_ignore","judge_cancel","judge_fallback","judge_unknown"):
                    category={"judge_ignore":"text_listen","judge_cancel":"text_cancelled",
                              "judge_fallback":"text_fallback","judge_unknown":"other"}[fault]
                    self.assertEqual(c["checks"]["tool_text_decisions"]["initial"],
                                     {"text_judging":1,category:1})
                for private in ("PRIVATE_UNRECOGNIZED_REASON","foreign-private-input","foreign-private-session","foreign-private-response",f.challenge,f.user):
                    if private:
                        self.assertNotIn(private,json.dumps(report))
        # A valid RJ gate must not make an actual bad function call pass.
        code, report, f, _ = await self._run_real_runner(semantic=True,fault="wrong_arguments")
        self.assertEqual((code,report["cases"][0]["reason"],f.output_attempts),
                         (1,"tool_arguments_mismatch",0))

    async def test_actual_pinned_producer_to_gateway_policy_to_parser(self):
        root = os.environ.get("OMNI_WIRE_PINNED_SOURCE")
        if not root:
            self.skipTest("set OMNI_WIRE_PINNED_SOURCE to pinned source to verify real producer")
        from test_realtime_wire_projection import pinned_audio, patched, exec_module, without_engine_imports, EVENT_EDITS
        root = Path(root)
        wire = runpy.run_path(str(root/"protocol/realtime/events.py"))
        duplex = exec_module("od_f01_duplex_wire", without_engine_imports(
            (root/"protocol/duplex/events.py").read_text()),
            **{k:v for k,v in wire.items() if not k.startswith("__")},
            realtime_events=Box(**wire),REALTIME_ERROR_TYPES_BY_CODE={})
        src = patched((root/"engine/duplex/realtime_events.py").read_text(), EVENT_EDITS)
        projector = exec_module("od_f01_projection", without_engine_imports(src),
            **pinned_audio(root),
            **{k:v for k,v in duplex.__dict__.items() if not k.startswith("__")},
            RealtimeInputDefaults=lambda: Box(input_audio_format="pcm16",input_sample_rate_hz=16000,
                                               output_audio_format="pcm16",output_sample_rate_hz=24000))
        for fault in (None, "placeholder"):
            for semantic in (False,True):
                with self.subTest(fault=fault,semantic=semantic):
                    f, ev = Fixture(fault=fault,pinned=projector,semantic=semantic), api.Evidence()
                    await asyncio.wait_for(run_function_call(f, ev, api), 3)
                    self.assertTrue(ev.checks["continuation_exact_code"])
                    self.assertEqual((f.output_attempts, f.n), (1,2))


if __name__ == "__main__":
    unittest.main()
