"""Deterministic replay tests for the black-box verifier; no external models."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response
from websockets.datastructures import Headers

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/realtime-acceptance.py"
spec = importlib.util.spec_from_file_location("realtime_acceptance", SCRIPT)
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)
KEY = "od_sk_fixture_not_a_real_key_123"
SECRET = "not-for-report-private-supplier-details"


class Fixture:
    """A test oracle, not a real Gateway or model."""
    def __init__(self, *, fault=None, capacity=20, retain_detached=False, native_limit=False, full_protocol=False):
        self.fault = fault
        self.full_protocol = full_protocol
        self.audio_frames = 0
        self.capacity = capacity
        self.active = 0
        self.serial = 0
        self.requests = 0
        self.connections = 0
        self.response_gate = asyncio.Lock()
        self.retain_detached = retain_detached
        self.detached = 0
        self.native_limit = native_limit
        self.closed_explicitly = 0
        self.c03_members=[]
        self.c03_cancelled=asyncio.Event()
        self.c03_a_finished=asyncio.Event()
        self.c03_cancel_count=0
        self.c03_a_response=None

    async def __call__(self, ws):
        self.connections += 1
        query=parse_qs(urlsplit(ws.request.path).query)
        if self.full_protocol and query.get("protocol")==["legacy"]:
            await ws.close(code=1008)
            return
        assert query.get("protocol")==["od-v2"]
        diagnostics=query.get("diagnostics")==["performance"]
        if ws.request.headers.get("Authorization") != "Bearer " + KEY:
            if self.fault == "auth_accepts":
                await ws.send(json.dumps({"type": "session.created", "session": {"id": "leaked"}}))
                return
            await ws.close(code=1008)
            return
        if self.active + self.detached >= self.capacity:
            if self.native_limit:
                # The fixed upstream sends the retryable Native admission error
                # after the client starts session.update.
                event = json.loads(await ws.recv())
                assert event["type"] == "session.update"
                await ws.send(json.dumps({"type": "error", "error": {
                    "code": "resource_exhausted",
                    "message": f"duplex_session_capacity_exhausted: limit={self.capacity}"}}))
            else:
                await ws.send(json.dumps({"type": "error", "error": {"code": "capacity_exhausted"}}))
            await ws.close(code=1013)
            return
        self.active += 1
        self.serial += 1
        sid = f"fixture-session-{self.serial}"
        prompt = item_id = remembered = None
        turn = 0
        held_gate = False
        explicit = False
        silent_case = False
        async def emit(kind, **fields):
            await ws.send(json.dumps({"type": kind, **fields}, ensure_ascii=False))
        try:
            async for frame in ws:
                event = json.loads(frame)
                kind = event["type"]
                if kind == "session.update":
                    cfg=event["session"]
                    if cfg.get("max_output_tokens")==192:
                        self.c03_members.append(sid)
                    if self.full_protocol:
                        if (cfg.get("type")!="realtime" or cfg.get("extra_body",{}).get("acceptance_unknown_option")
                            or cfg.get("audio",{}).get("input",{}).get("format",{}).get("rate")==24000):
                            await ws.close(code=1008)
                            return
                        if cfg["output_modalities"]==["audio"]:
                            silent_case=True
                            if self.fault=="capacity_p04":
                                await emit("error",error={"code":"capacity_exhausted"})
                                await ws.close(code=1013)
                                return
                            # Actual Native top-level VAD readback with an
                            # application policy forcing create_response.
                            session = {**cfg,"id":sid}
                            session["turn_detection"]={**session["audio"]["input"].pop("turn_detection"),"create_response":True}
                            await emit("session.created",session=session)
                            await emit("session.updated",session=session)
                            continue
                    assert event["session"]["type"]=="realtime" and event["session"]["output_modalities"]==["text"]
                    session = dict(id=sid, model="cascade", type="realtime", output_modalities=["text"])
                    await emit("session.created", session=session)
                    if self.fault == "missing_updated":
                        continue
                    if self.fault == "unconfirmed_modality":
                        session["output_modalities"] = ["audio"]
                    if self.fault == "unexpected_session_tools":
                        session["tools"] = [{"name": "external"}]
                    await emit("session.updated", session=session)
                    if self.fault=="unsolicited_diagnostics":
                        await emit("console.performance.response",trace={"id":"fixture","status":"completed"})
                elif kind == "session.close":
                    if self.fault == "missing_close_ack" or (self.fault=="unclosed_p04" and silent_case):
                        continue
                    explicit = True
                    self.active -= 1
                    self.closed_explicitly += 1
                    if self.fault=="late_on_p04_close" and silent_case:
                        await emit("response.created",response={"id":"unexpected-late-generation"})
                    await emit("session.closed", session_id=sid, reason="client_close")
                    await ws.close(code=1000)
                    return
                elif kind == "input_audio_buffer.append":
                    self.audio_frames += 1
                    raise AssertionError("blocked case sent audio")
                elif kind == "acceptance.unsupported_event":
                    if self.fault == "invalid_event_ignored":
                        continue
                    await ws.close(code=1008)
                    return
                elif kind == "conversation.item.create":
                    item_id = event["item"]["id"]
                    prompt = event["item"]["content"][0]["text"]
                    match = re.search(r"OD[A-F0-9]{12,16}", prompt)
                    if match:
                        remembered = match.group()
                    if self.fault == "missing_input_ack":
                        continue
                    item = dict(event["item"])
                    if self.fault == "foreign_user_ack":
                        item["id"] = "foreign"
                    if self.fault=="retired_alias":
                        await emit("conversation.item.created",item=item)
                        continue
                    await emit("conversation.item.added", item=item)
                    await emit("conversation.item.done", item={**item,"status":"completed"})
                elif kind == "response.create":
                    self.requests += 1
                    turn += 1
                    rid = f"{sid}-r{turn}"
                    if self.fault == "serialized":
                        await self.response_gate.acquire()
                        held_gate = True
                    answer = "42" if "17+25" in prompt else remembered
                    if "请记住本会话的校验码" in prompt:
                        answer = "OK"
                    elif "如果本会话前文提供了校验码" in prompt:
                        answer = remembered or "NONE"
                    if self.fault == "c03_recovery_wrong" and sid in self.c03_members and turn==2:
                        answer = "wrong"
                    if prompt.startswith("只输出以下内容，逐字复制"):
                        answer=prompt.split("：",1)[1]
                        await self.emit_cancel_case(ws,emit,sid,rid,item_id,answer)
                        continue
                    if self.fault == "wrong_answer":
                        answer = "43"
                    if self.fault == "other_answer":
                        answer = SECRET
                    if self.fault == "server_error":
                        await emit("error", error={"code": SECRET, "message": KEY+SECRET})
                        continue
                    if self.fault == "bad_order":
                        await emit("response.output_text.delta", delta=answer, response_id=rid)
                    out_id = "item_" + rid
                    response = {"id": rid, "status": "in_progress"}
                    if self.fault != "transcript_missing_mode":
                        response["output_modalities"] = ["text"]
                    await emit("response.created", response=response)
                    if self.fault!="missing_assistant_added":
                        await emit("conversation.item.added",item={"id":out_id,"type":"message","role":"assistant","content":[]})
                    await emit("response.output_item.added", response_id=rid,
                               item={"id": out_id, "type": "message", "role": "assistant"})
                    if self.fault and self.fault.startswith("transcript"):
                        # Reproduce the pinned Native text-only transcript projection:
                        # no audio part or PCM at creation, textual delta, marker,
                        # transcript final, terminal output_audio wrapper with text only.
                        await asyncio.sleep(.07)
                        await emit("response.output_audio_transcript.delta", response_id=rid,
                                   item_id=out_id, delta=answer)
                        if self.fault == "transcript_pcm":
                            await emit("response.output_audio.delta", response_id=rid,
                                       item_id=out_id, delta="AAAA")
                        if self.fault == "transcript_mixed":
                            await emit("response.output_text.delta", response_id=rid,
                                       item_id=out_id, delta=answer)
                        await emit("response.output_audio.done", response_id=rid, item_id=out_id)
                        if self.fault != "transcript_missing_done":
                            await emit("response.output_audio_transcript.done", response_id=rid,
                                       item_id=out_id, transcript="wrong" if self.fault == "transcript_mismatch" else answer)
                        part = {"type":"output_audio", "transcript": answer}
                        if self.fault == "transcript_media_part":
                            part["audio"] = "AAAA"
                        if self.fault == "transcript_duration":
                            part["audio_duration_ms"] = 10
                        item = {"id": out_id, "type": "message", "role": "assistant", "content": [part]}
                        await emit("response.output_item.done", response_id=rid, item=item)
                        await emit("conversation.item.done", item=item)
                        await emit("response.done", response={"id":rid,"status":"completed","output":[item]})
                        if self.fault == "transcript_late":
                            await emit("response.output_audio_transcript.delta", response_id=rid, item_id=out_id, delta="late")
                        continue
                    await emit("response.content_part.added", response_id=rid, item_id=out_id, part={"type": "output_text" if self.fault == "crossed_part_added" else "text", "text": ""})
                    # The two sessions' client-visible intervals overlap.
                    await asyncio.sleep(.07)
                    if self.fault == "unexpected_audio":
                        await emit("response.output_audio.delta", response_id=rid, delta="AAAA")
                    if self.fault == "unexpected_tool":
                        await emit("response.function_call_arguments.done", response_id=rid, name="external")
                    await emit("response.output_text.delta", response_id=rid if self.fault != "foreign_id" else "foreign",
                               input_item_id=item_id if self.fault != "foreign_input" else "foreign",
                               item_id=out_id if self.fault != "foreign_output_item" else "foreign",
                               delta=answer)
                    await emit("response.output_text.done", response_id=rid, item_id=out_id, text=answer)
                    if self.fault == "after_text_done":
                        await emit("response.output_text.delta", response_id=rid, item_id=out_id, delta="late")
                    await emit("response.content_part.done", response_id=rid, item_id=out_id,
                               part={"type": "output_text" if self.fault == "crossed_part_done" else "text", "text": "wrong" if self.fault == "part_mismatch" else answer})
                    await emit("response.output_item.done", response_id=rid,
                               item={"id": out_id, "type": "message", "role": "assistant",
                                     "content": [{"type": "text" if self.fault == "crossed_item_snapshot" else "output_text", "text": "wrong" if
                                                  self.fault == "item_mismatch" else answer}]})
                    if self.fault!="missing_assistant_done":
                        await emit("conversation.item.done",item={"id":out_id,"type":"message","role":"assistant",
                                   "content":[{"type":"output_text","text":answer}]})
                    final = "incorrect" if self.fault == "final_mismatch" else answer
                    await emit("response.done", response={"id": rid, "status": "completed" if self.fault != "failed_terminal" else "failed",
                               "output": [{"id": out_id, "type": "message", "content": [{"type": "output_text", "text": final}]}]})
                    if diagnostics and self.fault!="missing_diagnostics":
                        await emit("console.performance.response",trace={"id":"fixture-trace-"+rid,"status":"completed"})
                    if self.fault=="empty_rate_limit":
                        await emit("rate_limits.updated",rate_limits=[])
                    if held_gate:
                        self.response_gate.release()
                        held_gate = False
                    if self.fault == "late_delta":
                        await emit("response.output_text.delta", response_id=rid, delta="late")
                    if self.fault == "duplicate_terminal":
                        await emit("response.done", response={"id": rid, "status": "completed"})
        except ConnectionClosed:
            pass
        finally:
            if held_gate:
                self.response_gate.release()
            if not explicit:
                self.active -= 1
                if self.retain_detached:
                    self.detached += 1


    async def emit_cancel_case(self,ws,emit,sid,rid,input_id,answer):
        out_id="item_"+rid
        a=sid==self.c03_members[0]
        if a:
            self.c03_a_response=rid
        await emit("response.created",response={"id":rid,"status":"in_progress","output_modalities":["text"]})
        item={"id":out_id,"type":"message","role":"assistant","content":[]}
        await emit("conversation.item.added",item=item)
        await emit("response.output_item.added",response_id=rid,item=item)
        await emit("response.content_part.added",response_id=rid,item_id=out_id,part={"type":"text","text":""})
        if not a and self.fault=="c03_serialized":
            await self.c03_a_finished.wait()
            await asyncio.sleep(.02)
        prefix=answer[:8]
        await emit("response.output_text.delta",response_id=rid,item_id=out_id,input_item_id=input_id,delta=prefix)
        cancelled=False
        if self.fault!="c03_serialized":
            if a:
                event=json.loads(await ws.recv())
                assert event["type"]=="response.cancel" and event["response_id"]==rid
                self.c03_cancel_count+=1
                if self.fault=="c03_peer_finishes_early":
                    self.c03_cancelled.set()
                    await asyncio.sleep(.06)
                cancelled=self.fault!="c03_cancel_ignored"
            else:
                await self.c03_cancelled.wait()
                if self.fault!="c03_peer_finishes_early":
                    await asyncio.sleep(.04)
                cancelled=self.fault=="c03_cancel_everyone"
        guarded=(a and isinstance(self.fault,str) and self.fault.startswith("c03_guarded"))
        if self.fault=="c03_guarded_race" and a:
            cancelled=False
        if self.fault=="c03_guarded_peer" and not a:
            guarded=True
        text=prefix
        if guarded:
            # The actual Gateway guard suppresses streaming/part/output-item
            # events after explicit cancel; terminal snapshots may include
            # a newly formed (not forwarded) suffix.
            text=answer[:16] if cancelled else answer
        elif not cancelled:
            text=answer
            await emit("response.output_text.delta",response_id=(self.c03_a_response if
                       not a and self.fault=="c03_foreign_peer" else rid),item_id=out_id,delta=answer[8:])
        status="cancelled" if cancelled else "completed"
        if not guarded:
            await emit("response.output_text.done", response_id=rid,item_id=out_id,text=text)
            await emit("response.content_part.done",response_id=rid,item_id=out_id,part={"type":"text","text":text})
        item={**item,"status":("completed" if cancelled and self.fault=="c03_wrong_item_status" else status),
              "content":[{"type":"output_text","text":text}]}
        if not guarded:
            await emit("response.output_item.done",response_id=rid,item=item)
        if guarded and a and self.fault=="c03_guarded_bad_prefix":
            item={**item,"content":[{"type":"output_text","text":"invalid prefix"}]}
        if not (guarded and a and self.fault=="c03_guarded_missing_item"):
            await emit("conversation.item.done",item=item)
        if guarded and a and self.fault=="c03_guarded_late_delta":
            await emit("response.output_text.delta",response_id=rid,item_id=out_id,delta="late")
        output=item
        if guarded and a and self.fault=="c03_guarded_bad_snapshot":
            output={**item,"content":[{"type":"output_text","text":"different"}]}
        if guarded and a and self.fault=="c03_guarded_foreign_item":
            output={**item,"id":"foreign"}
        if guarded and a and self.fault=="c03_guarded_bad_status":
            output={**item,"status":"completed"}
        details={"type":"cancelled","reason":"semantic_early_interrupt" if self.fault in
                 ("c03_wrong_reason","c03_guarded_wrong_reason") else "client_cancelled"} if cancelled else None
        await emit("response.done",response={"id":rid,"status":status,"status_details":details,"output":[output]})
        if a:
            self.c03_cancelled.set()
            self.c03_a_finished.set()
            if self.fault=="c03_late_old":
                await emit("response.output_text.delta",response_id=rid,item_id=out_id,delta="late")
            if self.fault=="c03_late_item":
                await emit("conversation.item.done",item=item)


def args_for(*extra):
    return runner.parser().parse_args([
        "--url", "ws://127.0.0.1:8090/v1/realtime", "--mode", "staging",
        "--confirm-test-target", "--release-wait", "0.1", "--timeout", "2",
        "--global-timeout", "10", *extra,
    ])


class ContractTests(unittest.TestCase):
    def test_target_policy(self):
        for url in ("ws://example.com/v1/realtime", "wss://a:b@example.com/v1/realtime",
                    "wss://example.com/v1/realtime?token=secret",
                    "wss://example.com/v1/realtime?model=cascade&model=cascade",
                    "wss://example.com/wrong", "ws://localhost/v1/realtime",
                    "wss://example.com/v1/realtime#secret"):
            with self.subTest(url=url), self.assertRaises(runner.CheckError):
                runner.validate_url(url)
        runner.validate_url("wss://example.com/v1/realtime")
        runner.validate_url("ws://127.0.0.1:1234/v1/realtime?model=cascade")

    def test_expanded_suite_budgets_preserve_smoke(self):
        cases, turns, conns = runner.prepare(args_for("--suite", "smoke"))
        self.assertEqual((cases,turns,conns),(("P01","T01","C01","P02"),4,8))
        for suite, turns, conns in (("protocol",0,11),("voice",5,4),("tools",2,1),("full",11,19)):
            args = args_for("--suite",suite,"--max-turns",str(turns),"--max-connections",str(conns))
            chosen, planned_turns, planned_conns = runner.prepare(args)
            self.assertEqual((planned_turns,planned_conns),(turns,conns))
            self.assertNotIn("C03",chosen)
            self.assertNotIn("C02",chosen)
        with self.assertRaises(runner.PlanOverBudget):
            runner.prepare(args_for("--suite","full"))

    def test_unified_plan_caps_and_pending_cases(self):
        args=args_for("--suite","all","--expect-capacity","5","--max-turns","auto",
                      "--max-connections","auto","--timeout","60","--global-timeout","300")
        cases,turns,conns=runner.prepare(args)
        self.assertEqual((turns,conns,args.max_turns,args.max_connections),(33,47,33,47))
        self.assertEqual(cases[-4:],("R01","J04","V04","P02"))
        self.assertEqual(runner.report_base(args,cases,turns,conns)["profile"],"cascade-unified")
        with self.assertRaises(runner.PlanOverBudget):
            runner.prepare(args_for("--suite","all","--expect-capacity","5",
                                    "--max-turns","11","--max-connections","19"))
        with self.assertRaises(runner.CheckError):
            runner.prepare(args_for("--suite","all","--mode","live",
                                    "--max-turns","auto","--max-connections","auto"))
        with self.assertRaises(runner.CheckError):
            runner.prepare(args_for("--suite","smoke","--max-turns","auto"))

    def test_unified_capacity_ten_and_hard_bounds(self):
        for n,parallel,turns,connections in ((8,2,33,53),(10,2,33,57),(16,8,39,75)):
            with self.subTest(n=n,parallel=parallel):
                args=args_for("--suite","all","--expect-capacity",str(n),"--parallel",str(parallel),
                              "--max-turns","auto","--max-connections","auto")
                self.assertEqual(runner.prepare(args)[1:],(turns,connections))
                self.assertEqual((args.max_turns,args.max_connections),(turns,connections))
        args=args_for("--suite","all","--expect-capacity","10","--max-turns","23","--max-connections","50")
        with self.assertRaises(runner.PlanOverBudget):
            runner.prepare(args)
        for invalid in (0,17):
            args=args_for("--suite","all","--max-turns","auto","--max-connections","auto")
            args.expect_capacity=invalid
            with self.assertRaisesRegex(runner.CheckError,"declared_capacity_out_of_range"):
                runner.prepare(args)
        with self.assertRaisesRegex(runner.CheckError,"invalid_budget"):
            runner.prepare(args_for("--suite","all","--expect-capacity","16","--max-turns","auto",
                                    "--max-connections","76"))
        with self.assertRaisesRegex(runner.CheckError,"invalid_budget"):
            runner.prepare(args_for("--suite","smoke","--max-connections","65"))

    def test_full_missing_batch_key_does_not_block_valid_shared_fixture(self):
        import wave
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"probe.wav"
            with wave.open(str(path),"wb") as wav:
                wav.setnchannels(1); wav.setsampwidth(2); wav.setframerate(16000)
                wav.writeframes(b"\x01\x00" * 6400)
            args=args_for("--suite","full","--voice-wav",str(path),"--voice-expected-asr","fixture phrase",
                          "--max-turns","11","--max-connections","19")
            instance=runner.Runner(args,KEY,voice_keys={"streaming":"od_sk_streaming_fixture"})
            blocked=runner.full_case_preflight(instance,args,runner.SUITES["full"])
            self.assertEqual(blocked,{"V02":"voice_route_keys_required"})
            self.assertIsNotNone(instance.voice_fixture)
            self.assertEqual(instance.budget.connections,0)
            self.assertEqual(instance.budget.turns,0)

    def test_vad_readback_uses_actual_schema_location_and_fails_closed(self):
        expected = {"type":"server_vad", "create_response":False, "interrupt_response":False}
        for location, data in (
            ("top_level", {"turn_detection":dict(expected)}),
            ("audio_input", {"audio":{"input":{"turn_detection":dict(expected)}}}),
            ("both", {"turn_detection":dict(expected), "audio":{"input":{"turn_detection":dict(expected)}}}),
        ):
            checks = {}
            runner.validate_vad_readback(data,expected,checks)
            self.assertEqual(checks["vad_readback_location"],location)
            self.assertEqual(checks["vad_readback_result"],"confirmed")
        for data, outcome in (
            ({}, "missing"),
            ({"turn_detection":{"type":"server_vad", "create_response":False}},"mismatch"),
            ({"turn_detection":{**expected,"create_response":True}},"mismatch"),
            ({"turn_detection":{**expected,"create_response":0}},"mismatch"),
            ({"turn_detection":dict(expected),"audio":{"input":{"turn_detection":{**expected,"create_response":True}}}},"conflict"),
            ({"turn_detection":None,"audio":{"input":{"turn_detection":dict(expected)}}},"conflict"),
        ):
            checks={}
            with self.assertRaises(runner.CheckError) as error:
                runner.validate_vad_readback(data,expected,checks)
            self.assertEqual(error.exception.code,"vad_unconfirmed")
            self.assertTrue(error.exception.blocked)
            self.assertEqual(checks["vad_readback_result"],outcome)
        for data in ({"turn_detection":None},{"audio":{"input":{"turn_detection":None}}}):
            runner.validate_vad_readback(data,None,{})
        with self.assertRaises(runner.CheckError):
            runner.validate_vad_readback({},None,{})

    def test_invalid_json(self):
        for raw in (b"binary", '{"type":"x","type":"y"}', '{"type":"x","bad":NaN}', "null", "{}"):
            with self.assertRaises(runner.CheckError):
                runner.decode_event(raw)

    def test_budget_preflight(self):
        for args in (args_for("--max-turns", "3"), args_for("--parallel", "9"),
                     args_for("--max-connections", "5"), args_for("--timeout", "NaN"),
                     args_for("--suite", "capacity"), args_for("--case", "T01", "--case", "T01")):
            with self.assertRaises(runner.CheckError):
                runner.prepare(args)

    def test_budget_diagnostic_dry_run_and_zero_attempts(self):
        # Every individual over-limit case (and both) identifies its exact
        # required/configured budget, without raising the limits.
        for max_turns, max_connections, exceeded in (
            (4, 12, ["max_turns"]), (6, 9, ["max_connections"]),
            (4, 9, ["max_turns", "max_connections"]),
        ):
            with self.subTest(exceeded=exceeded), tempfile.TemporaryDirectory() as directory:
                result = subprocess.run([sys.executable, str(SCRIPT), "--dry-run",
                    "--parallel", "4", "--max-turns", str(max_turns),
                    "--max-connections", str(max_connections), "--report-dir", directory],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 2)
                report = json.loads(result.stdout)
                self.assertEqual(report["status"], "BLOCKED")
                self.assertEqual(report["reason"], "plan_over_budget")
                self.assertEqual(report["selected_cases"], ["P01", "T01", "C01", "P02"])
                self.assertEqual(report["parallel"], 4)
                self.assertEqual(report["planned_turns"], 6)
                self.assertEqual(report["max_turns"], max_turns)
                self.assertEqual(report["planned_connections"], 10)
                self.assertEqual(report["max_connections"], max_connections)
                self.assertEqual(report["over_budget"], exceeded)
                for name in ("actual_turn_send_attempts", "actual_response_create_attempts",
                             "actual_connection_attempts"):
                    self.assertEqual(report[name], 0)
                self.assertEqual(list(Path(directory).iterdir()), [])

    def test_dry_run_and_missing_key_cli(self):
        env = dict(os.environ)
        env.pop(runner.KEY_ENV, None)
        with tempfile.TemporaryDirectory() as directory:
            dry = subprocess.run([sys.executable, str(SCRIPT), "--dry-run", "--report-dir", directory],
                                 capture_output=True, text=True, env=env, check=True)
            report = json.loads(dry.stdout)
            self.assertEqual(report["status"], "PLANNED")
            self.assertEqual(report["planned_turns"], 4)
            self.assertEqual(report["actual_connection_attempts"], 0)
            self.assertEqual(list(Path(directory).iterdir()), [])
            blocked = subprocess.run([sys.executable, str(SCRIPT), "--mode", "staging", "--confirm-test-target",
                                      "--url", "ws://127.0.0.1:9/v1/realtime",
                                      "--report-dir", directory], capture_output=True, text=True, env=env)
            self.assertEqual(blocked.returncode, 2)
            report = json.loads(next(Path(directory).glob("run-*/report.json")).read_text())
            self.assertEqual(report["reason"], "missing_or_invalid_test_key")
            self.assertEqual(report["actual_connection_attempts"], 0)

    def test_requires_live_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, str(SCRIPT), "--url", "ws://127.0.0.1:9/v1/realtime",
                                     "--report-dir", directory], capture_output=True, text=True,
                                    env=dict(os.environ, **{runner.KEY_ENV: KEY}))
            self.assertEqual(result.returncode, 2)
            report = json.loads(next(Path(directory).glob("run-*/report.json")).read_text())
            self.assertEqual(report["reason"], "explicit_test_target_confirmation_required")
            self.assertNotIn(KEY, result.stdout)


class ReplayTests(unittest.IsolatedAsyncioTestCase):
    async def run_fixture(self, fixture, *extra, voice_keys=None, tool_key=None, process_request=None):
        args = args_for(*extra)
        async with serve(fixture, "127.0.0.1", 0, process_request=process_request) as server:
            port = server.sockets[0].getsockname()[1]
            args.url = f"ws://127.0.0.1:{port}/v1/realtime"
            cases, turns, connections = runner.prepare(args)
            report = runner.report_base(args, cases, turns, connections)
            # 'offline' evidence in unit tests, never claimed as a live pass.
            report["mode"] = "offline_fixture"
            code = await runner.execute(args, KEY, report, cases, voice_keys=voice_keys, tool_key=tool_key)
        self.assertEqual(fixture.active, 0)
        self.assertNotIn(KEY, json.dumps(report))
        self.assertNotIn(SECRET, json.dumps(report))
        return code, report

    async def test_direct_speech_bounded_whole_and_stream(self):
        from test_realtime_acceptance_playback import SID, receipt, voice_events

        class SpeechServer:
            active = 0

            async def __call__(self, ws):
                parts = []
                turn = 0
                async for raw in ws:
                    frame = json.loads(raw)
                    kind = frame["type"]
                    if kind == "session.update":
                        session = dict(frame["session"], id=SID, omniduplex_speech="buffered")
                        for name in ("session.created", "session.updated"):
                            await ws.send(json.dumps(dict(type=name, session=session)))
                    elif kind == "speech_text_buffer.append":
                        assert frame["seq"] == len(parts)
                        parts.append(frame["text"])
                        await ws.send(json.dumps(dict(type="speech_text_buffer.updated", state="buffering",
                                                 request_id=frame["request_id"], next_seq=len(parts), committed=False)))
                    elif kind == "speech_text_buffer.commit":
                        turn += 1
                        assert frame["seq"] == len(parts) == turn
                        rid = "private-" + str(turn)
                        for e in voice_events("".join(parts), rid):
                            if "response" in e:
                                e["response"]["metadata"] = dict(source="speech", request_id=frame["request_id"])
                            if "delta" in e and e["type"] == "response.output_audio.delta":
                                e["delta"] = "AQAC" * 32
                            await ws.send(json.dumps(e).replace("assistant-" + rid, "item_" + rid))
                        parts.clear()
                    elif kind == "playback.ack":
                        assert frame["committed_ms"] == 2
                        await ws.send(json.dumps(receipt(frame["response_id"], 2)))
                    elif kind == "session.close":
                        await ws.send(json.dumps(dict(type="session.closed", reason="client_close")))
                        return
                    else:
                        raise AssertionError(kind)

        code, report = await self.run_fixture(SpeechServer(), "--case", "S01", "--max-turns", "2")
        self.assertEqual(code, 0, report)
        self.assertEqual(report["actual_response_create_attempts"], 0)
        self.assertEqual(report["actual_turn_send_attempts"], 2)
        self.assertNotIn("private-", json.dumps(report))
        self.assertNotIn("欢迎来电", json.dumps(report, ensure_ascii=False))

    async def test_voice_preflight_blocks_all_network_before_any_case(self):
        fixture=Fixture()
        code,report=await self.run_fixture(fixture,"--case","P01","--case","V01")
        self.assertEqual(code,2,report)
        self.assertEqual(report["reason"],"voice_fixture_required")
        self.assertEqual(fixture.connections,0)
        self.assertEqual(report["actual_connection_attempts"],0)
        self.assertEqual(report["actual_turn_send_attempts"],0)

    async def test_full_continues_independent_blocked_cases_after_safe_cleanup(self):
        fixture = Fixture(full_protocol=True)
        code, report = await self.run_fixture(fixture,"--suite","full","--max-turns","11","--max-connections","19")
        cases={c["id"]:c for c in report["cases"]}
        self.assertEqual(code,2,report)
        self.assertEqual(report["status"],"BLOCKED")
        self.assertEqual(report["reason"],"independent_cases_blocked")
        self.assertIsNone(report["execution_stop_reason"])
        for cid in ("P01","P03","T01","C01","P02"):
            self.assertEqual(cases[cid]["status"],"PASS",report)
        self.assertEqual(cases["P04"]["reason"],"vad_unconfirmed")
        self.assertEqual(cases["P04"]["attempts"]["graceful_close_acks"],1)
        self.assertEqual(cases["P04"]["wire_traffic"]["upstream"].get("input_audio_buffer.append",{}).get("count",0),0)
        self.assertEqual(cases["V01"]["reason"],"voice_fixture_required")
        self.assertEqual(cases["V02"]["reason"],"voice_route_keys_required")
        self.assertEqual(cases["V03"]["reason"],"audio_format_unconfirmed")
        self.assertEqual(cases["F01"]["reason"],"tool_permission_unconfirmed")
        for cid in ("P04","V01","V02","V03","F01"):
            self.assertEqual(cases[cid]["blocked_scope"],"case")
            self.assertEqual(cases[cid]["attempts"]["input_turns"],0)
        self.assertEqual(report["actual_turn_send_attempts"],4)
        self.assertEqual(report["actual_response_create_attempts"],4)
        self.assertEqual(fixture.requests,4)
        self.assertEqual(fixture.audio_frames,0)
        self.assertLessEqual(report["actual_connection_attempts"],19)

    async def test_c03_real_loopback_cancel_isolation_and_strict_negative_mutations(self):
        for fault,expected in ((None,"PASS"),("c03_serialized","BLOCKED"),
                ("c03_peer_finishes_early","BLOCKED"),("c03_cancel_everyone","FAIL"),
                ("c03_foreign_peer","FAIL"),("c03_late_old","FAIL"),
                ("c03_late_item","FAIL"),("c03_recovery_wrong","FAIL"),
                ("c03_wrong_reason","FAIL"),("c03_wrong_item_status","FAIL"),
                ("c03_cancel_ignored","BLOCKED")):
            with self.subTest(fault=fault):
                fixture=Fixture(fault=fault)
                code,report=await self.run_fixture(fixture,"--suite","cancel",
                    "--max-turns","3","--max-connections","2","--timeout","4")
                row=report["cases"][0]
                self.assertEqual(row["status"],expected,row)
                self.assertEqual(report["actual_connection_attempts"],2)
                self.assertLessEqual(report["actual_turn_send_attempts"],3)
                self.assertLessEqual(report["actual_response_create_attempts"],3)
                if fault is None:
                    self.assertEqual(code,0)
                    self.assertEqual(fixture.c03_cancel_count,1)
                    self.assertEqual(fixture.requests,3)
                    self.assertTrue(row["checks"]["peer_output_after_cancel"])
                    self.assertTrue(row["checks"]["cancelled_session_recovered"])
                    self.assertEqual(row["attempts"]["graceful_close_acks"],2)
                elif fault=="c03_serialized":
                    self.assertEqual(fixture.c03_cancel_count,0)
                    self.assertEqual(row["reason"],"c03_active_overlap_not_observed")
                elif fault=="c03_peer_finishes_early":
                    self.assertEqual(fixture.c03_cancel_count,1)
                    self.assertFalse(row["checks"].get("peer_output_after_cancel",False))

    async def test_c03_actual_guarded_terminal_requires_exact_correlated_snapshots(self):
        for fault,expected in (("c03_guarded_valid","PASS"),("c03_guarded_race","BLOCKED"),
                ("c03_guarded_peer","FAIL"),("c03_guarded_bad_prefix","FAIL"),
                ("c03_guarded_bad_snapshot","FAIL"),("c03_guarded_foreign_item","FAIL"),
                ("c03_guarded_missing_item","FAIL"),("c03_guarded_bad_status","FAIL"),
                ("c03_guarded_wrong_reason","FAIL"),("c03_guarded_late_delta","FAIL")):
            with self.subTest(fault=fault):
                fixture=Fixture(fault=fault)
                code,report=await self.run_fixture(fixture,"--suite","cancel",
                    "--max-turns","3","--max-connections","2","--timeout","4")
                row=report["cases"][0]
                self.assertEqual(row["status"],expected,row)
                self.assertEqual(fixture.c03_cancel_count,1)
                self.assertLessEqual(fixture.requests,3)
                if expected=="PASS":
                    self.assertEqual(code,0)
                    self.assertTrue(row["checks"]["peer_output_after_cancel"])
                    self.assertTrue(row["checks"]["cancelled_session_recovered"])
                    self.assertEqual(sum(t.get("gateway_guarded_cancel_terminal",False)
                                         for t in row["turns"]),1)
                elif expected=="BLOCKED":
                    self.assertEqual(row["reason"],"c03_cancel_ack_not_observed")

    async def test_c03_unified_evidence_gap_cleanly_continues_but_not_pass(self):
        from scripts import realtime_acceptance_aggregate as aggregate, realtime_acceptance_judge_offline as judges
        f=Fixture(full_protocol=True,capacity=3,fault="c03_serialized")
        offline={"id":"R01","status":"PASS","tests_run":3,"real_provider_verified":False,
                 "reason":"isolated_fixture_assertions_passed"}
        with (patch.object(aggregate,"run_r01_offline",AsyncMock(return_value=offline)),
              patch.object(judges,"run_judges",AsyncMock(return_value=[]))):
            code,report=await self.run_fixture(f,"--suite","all","--expect-capacity","3",
                "--timeout","60","--global-timeout","120","--max-turns","auto","--max-connections","auto",
                voice_keys={"voice":"","streaming":"","batch":"","interrupt":""})
        rows={c["id"]:c for c in report["cases"]}
        self.assertEqual(code,2,report)
        self.assertEqual(rows["C03"]["status"],"BLOCKED")
        self.assertEqual(rows["C03"]["reason"],"c03_active_overlap_not_observed")
        self.assertEqual(rows["C03"]["blocked_scope"],"case")
        self.assertEqual(rows["P02"]["status"],"PASS")
        self.assertEqual(f.c03_cancel_count,0)
        self.assertEqual(f.requests,9)

    async def test_unified_aggregate_capacity_and_pending_are_not_false_pass(self):
        from scripts import realtime_acceptance_aggregate as aggregate, realtime_acceptance_judge_offline as judges
        f=Fixture(full_protocol=True,capacity=3)
        offline={"id":"R01","status":"PASS","tests_run":3,"real_provider_verified":False,
                 "reason":"isolated_fixture_assertions_passed"}
        with (patch.object(aggregate,"run_r01_offline",AsyncMock(return_value=offline)),
              patch.object(judges,"run_judges",AsyncMock(return_value=[]))):
            code,report=await self.run_fixture(f,"--suite","all","--expect-capacity","3",
                "--timeout","60","--global-timeout","120","--max-turns","auto","--max-connections","auto",
                voice_keys={"voice":"","streaming":"","batch":"","interrupt":""})
        rows={c["id"]:c for c in report["cases"]}
        self.assertEqual(code,2,report)
        self.assertEqual(report["status"],"BLOCKED")
        for cid in ("P01","P03","C02","R02","T01","T02","C01","P02"):
            self.assertEqual(rows[cid]["status"],"PASS",report)
        self.assertEqual(rows["C02"]["attempts"]["connections"],5)
        self.assertEqual(rows["R02"]["attempts"]["connections"],5) # immediate release
        self.assertEqual(rows["V04"]["attempts"]["connections"],0)
        self.assertEqual(rows["V04"]["reason"],"v04_fixture_route_unconfirmed")
        self.assertEqual(rows["C03"]["status"],"PASS")
        self.assertEqual(rows["R01"]["status"],"BLOCKED")
        self.assertEqual(report["offline_cases"],[offline])
        self.assertEqual(report["implemented_online_status"],"BLOCKED")
        self.assertFalse(report["offline_cases"][0]["real_provider_verified"])
        self.assertLessEqual(report["actual_connection_attempts"],report["planned_connections"])
        self.assertEqual(f.audio_frames,0)
        self.assertEqual(report["actual_turn_send_attempts"],10)

    async def test_full_missing_or_invalid_dedicated_keys_only_affect_their_cases(self):
        fixture=Fixture(full_protocol=True)
        code,report=await self.run_fixture(fixture,"--suite","full","--max-turns","11","--max-connections","19",
                voice_keys={"voice":"bad-secret-not-a-key","streaming":"bad-streaming-secret","batch":"od_sk_different"},tool_key="bad-tool-secret")
        self.assertEqual(code,2,report)
        rows={c["id"]:c for c in report["cases"]}
        for cid, reason in (("P04","invalid_voice_test_key"),("V01","invalid_voice_test_key"),
                ("V02","invalid_voice_route_test_key"),("V03","invalid_voice_test_key"),("F01","invalid_tool_test_key")):
            self.assertEqual(rows[cid]["reason"],reason)
            self.assertEqual(rows[cid]["attempts"]["connections"],0)
        self.assertEqual(rows["T01"]["status"],"PASS")
        self.assertEqual(rows["C01"]["status"],"PASS")
        self.assertEqual(rows["P02"]["status"],"PASS")
        self.assertNotIn("bad-secret",json.dumps(report))
        self.assertEqual(fixture.audio_frames,0)

    async def test_full_rejected_distinct_voice_key_not_retried(self):
        fixture=Fixture(full_protocol=True)
        voice_key="od_sk_fixture_voice_denied"
        denied=[]
        async def process_request(connection,request):
            if request.headers.get("Authorization")=="Bearer "+voice_key:
                denied.append(True)
                return Response(403,"Forbidden",Headers(),b"")
        code,report=await self.run_fixture(fixture,"--suite","full","--max-turns","11","--max-connections","19",
                voice_keys={"voice":voice_key},process_request=process_request)
        self.assertEqual(code,2,report)
        rows={c["id"]:c for c in report["cases"]}
        self.assertEqual(rows["P04"]["reason"],"handshake_rejected")
        self.assertEqual(rows["P04"]["blocked_scope"],"case")
        self.assertEqual(rows["V03"]["reason"],"specialized_key_rejected")
        self.assertEqual(rows["V03"]["attempts"]["connections"],0)
        self.assertEqual(len(denied),1)
        self.assertEqual(rows["P02"]["status"],"PASS")
        self.assertNotIn(voice_key,json.dumps(report))

    async def test_full_global_guards_stop_after_auth_capacity_protocol_or_cleanup_failure(self):
        for fault,case in (("auth_accepts","P01"),("capacity_p04","P04"),("unclosed_p04","P04"),("late_on_p04_close","P04"),("wrong_answer","T01")):
            with self.subTest(fault=fault):
                fixture=Fixture(full_protocol=True,fault=fault)
                code,report=await self.run_fixture(fixture,"--suite","full","--max-turns","11","--max-connections","19")
                self.assertNotEqual(code,0,report)
                rows={c["id"]:c for c in report["cases"]}
                self.assertEqual(rows[case]["blocked_scope"],"global")
                self.assertEqual(report["execution_stop_reason"],"prior_case_not_passed")
                self.assertEqual(rows["P02"]["reason"],"prior_case_not_passed")
                self.assertEqual(fixture.audio_frames,0)
                if case!="T01":self.assertEqual(fixture.requests,0)

    async def test_protocol_parameter_and_silence_probes(self):
        class ProtocolFixture:
            def __init__(self, fault=None):
                self.fault, self.active, self.frames, self.requests = fault, 0, 0, 0
                self.serial = 0
            async def __call__(self, ws):
                query = parse_qs(urlsplit(ws.request.path).query)
                if query.get("protocol") == ["legacy"] and self.fault != "legacy_accepted":
                    await ws.close(code=1008)
                    return
                self.active += 1
                self.serial += 1
                sid = f"fixture-{self.serial}"
                async def send(kind, **fields):
                    await ws.send(json.dumps({"type":kind, **fields}))
                try:
                    if query.get("protocol") == ["legacy"]:
                        await send("session.created", session={"id":sid})
                    async for raw in ws:
                        e = json.loads(raw)
                        kind = e["type"]
                        if kind == "session.update":
                            config = e["session"]
                            bad = (config.get("type") != "realtime" or
                                   config.get("extra_body",{}).get("acceptance_unknown_option") or
                                   config.get("audio",{}).get("input",{}).get("format",{}).get("rate") == 24000)
                            if bad and self.fault != "invalid_parameter_accepted":
                                await ws.close(code=1008)
                                return
                            session = {**config,"id":sid}
                            await send("session.created",session=session)
                            if self.fault == "missing_format" and "audio" in session:
                                del session["audio"]
                            if "audio" in session and self.fault != "nested_vad":
                                # Actual Gateway normalizes incoming GA turn_detection
                                # to top-level Native ACK, not nested audio.input.
                                turn = session["audio"]["input"].pop("turn_detection")
                                if self.fault != "missing_vad":
                                    session["turn_detection"] = turn
                                if self.fault == "wrong_vad":
                                    session["turn_detection"] = {**turn,"create_response":True}
                                if self.fault == "conflicting_vad":
                                    session["audio"]["input"]["turn_detection"] = {**turn,"create_response":True}
                            await send("session.updated",session=session)
                        elif kind == "input_audio_buffer.append":
                            self.frames += 1
                            assert len(__import__("base64").b64decode(e["audio"])) == 640
                            if self.fault == "silent_listen":
                                await send("response.listen",response={"metadata":{"reason":"silence_or_noise"}})
                        elif kind == "input_audio_buffer.clear":
                            if self.fault != "missing_clear_ack":
                                await send("input_audio_buffer.cleared")
                        elif kind == "session.close":
                            await send("session.closed", session_id=sid,reason="client_close")
                            await ws.close(code=1000)
                            return
                        elif kind == "response.create":
                            self.requests += 1
                            raise AssertionError("unexpected model request")
                except ConnectionClosed:
                    pass
                finally:
                    self.active -= 1
        fixture = ProtocolFixture()
        code,report = await self.run_fixture(fixture,"--case","P03","--case","P04","--max-turns","0")
        self.assertEqual(code,0,report)
        self.assertEqual(fixture.frames,50)
        self.assertEqual(report["actual_connection_attempts"],6)
        self.assertEqual(report["actual_turn_send_attempts"],0)
        self.assertEqual(fixture.requests,0)
        self.assertEqual(report["cases"][1]["checks"]["vad_readback_location"],"top_level")
        self.assertEqual(report["cases"][1]["checks"]["vad_readback_result"],"confirmed")
        fixture = ProtocolFixture("nested_vad")
        code,report=await self.run_fixture(fixture,"--case","P04","--max-turns","0")
        self.assertEqual(code,0,report)
        self.assertEqual(report["cases"][0]["checks"]["vad_readback_location"],"audio_input")
        for fault, case, expected, exit_code in (
            ("legacy_accepted","P03","legacy_protocol_accepted",1),
            ("invalid_parameter_accepted","P03","invalid_session_accepted",1),
            ("silent_listen","P04","silence_generated_event",1),
            ("missing_format","P04","audio_format_unconfirmed",2),
            ("missing_vad","P04","vad_unconfirmed",2),
            ("wrong_vad","P04","vad_unconfirmed",2),
            ("conflicting_vad","P04","vad_unconfirmed",2),
            ("missing_clear_ack","P04","case_timeout",1),
        ):
            with self.subTest(fault=fault):
                fixture=ProtocolFixture(fault)
                code,report=await self.run_fixture(fixture,"--case",case,"--max-turns","0","--timeout","3")
                self.assertEqual(code,exit_code,report)
                self.assertEqual(report["cases"][0]["reason"],expected)
                self.assertEqual(fixture.requests,0)
                if expected=="vad_unconfirmed":
                    self.assertEqual(fixture.frames,0)
                    self.assertEqual(report["actual_turn_send_attempts"],0)

    async def test_smoke_real_ws_fixture(self):
        fixture = Fixture()
        code, report = await self.run_fixture(fixture)
        self.assertEqual(code, 0, report)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(fixture.requests, 4)
        self.assertEqual(report["actual_turn_send_attempts"], 4)
        self.assertEqual(report["actual_response_create_attempts"], 4)
        self.assertEqual(fixture.connections, 8)
        self.assertEqual(report["actual_connection_attempts"], 8)
        c01 = next(c for c in report["cases"] if c["id"] == "C01")
        self.assertEqual(c01["checks"]["matching_distinct_answers"], 2)
        self.assertTrue(c01["checks"]["observed_response_overlap"])
        t01=next(c for c in report["cases"] if c["id"]=="T01")
        self.assertTrue(t01["checks"]["performance_diagnostics_observed"])
        self.assertEqual(t01["wire_traffic"]["downstream"]["console.performance.response"]["count"],2)
        self.assertNotIn("console.performance.response",c01["wire_traffic"]["downstream"])
        self.assertEqual(report["wire_traffic"]["upstream"]["response.create"]["count"],4)
        self.assertGreater(report["wire_traffic"]["upstream"]["response.create"]["utf8_bytes"],0)
        self.assertNotIn("fixture-session",json.dumps(report["wire_traffic"]))

    async def test_smoke_graceful_close_avoids_detached_capacity(self):
        fixture = Fixture(capacity=2, retain_detached=True, native_limit=True)
        code, report = await self.run_fixture(fixture)
        self.assertEqual(code, 0, report)
        self.assertEqual(fixture.requests, 4)
        self.assertEqual(fixture.connections, 8)
        # Six authenticated sessions; the deliberately rejected P02 socket
        # cannot explicitly close. It is isolated at the end of smoke.
        self.assertEqual(fixture.closed_explicitly, 5)
        self.assertEqual(fixture.detached, 1)
        self.assertEqual(sum(c["attempts"]["graceful_close_acks"] for c in report["cases"]), 5)

    async def test_native_admission_capacity_is_blocked_before_generation(self):
        fixture = Fixture(capacity=1, retain_detached=True, native_limit=True)
        code, report = await self.run_fixture(fixture, "--case", "C01")
        case = report["cases"][0]
        self.assertEqual(code, 2, report)
        self.assertEqual(case["server_error"], "resource_exhausted")
        self.assertEqual(case["server_errors"][0], {"code":"resource_exhausted", "phase":"session_update",
                                                    "capacity_scope":"head", "capacity_limit":1})
        self.assertEqual(case["attempts"]["connections"], 2)
        self.assertEqual(case["attempts"]["input_turns"], 0)
        self.assertEqual(fixture.requests, 0)

    async def test_missing_graceful_close_not_sequentially_reused(self):
        fixture = Fixture(fault="missing_close_ack", retain_detached=True)
        code, report = await self.run_fixture(fixture, "--timeout", "1")
        self.assertNotEqual(code, 0, report)
        self.assertEqual(report["cases"][0]["id"], "P01")
        self.assertEqual(report["cases"][0]["attempts"]["graceful_close_acks"], 0)
        self.assertEqual(fixture.requests, 0)

    async def test_capacity_and_release(self):
        fixture = Fixture(capacity=1)
        code, report = await self.run_fixture(fixture, "--suite", "capacity", "--expect-capacity", "1")
        self.assertEqual(code, 0, report)
        self.assertEqual(fixture.requests, 0)
        self.assertEqual(report["actual_connection_attempts"], 3)

    async def test_missing_or_broken_ack_no_generation(self):
        for fault, reason in (("missing_updated", "case_timeout"),
                              ("unconfirmed_modality", "text_modality_unconfirmed"),
                              ("unexpected_session_tools", "unexpected_session_tools")):
            fixture = Fixture(fault=fault)
            code, report = await self.run_fixture(fixture, "--case", "T01")
            self.assertNotEqual(code, 0)
            self.assertEqual(report["cases"][0]["reason"], reason)
            self.assertEqual(fixture.requests, 0)

    async def test_failure_regressions(self):
        for fault, reason in (
            ("bad_order", "response_out_of_order_or_foreign"),
            ("foreign_id", "response_out_of_order_or_foreign"),
            ("foreign_input", "foreign_input_reference"),
            ("foreign_output_item", "foreign_output_item_id"),
            ("after_text_done", "text_after_text_done"),
            ("wrong_answer", "answer_mismatch"),
            ("other_answer", "answer_mismatch"),
            ("final_mismatch", "answer_mismatch"),
            ("part_mismatch", "answer_mismatch"),
            ("item_mismatch", "answer_mismatch"),
            ("unexpected_audio", "unexpected_audio"),
            ("unexpected_tool", "unexpected_tool"),
            ("failed_terminal", "response_not_completed"),
            ("late_delta", "late_response_event"),
            ("duplicate_terminal", "late_response_event"),
            ("server_error", "server_error"),
        ):
            with self.subTest(fault=fault):
                fixture = Fixture(fault=fault)
                code, report = await self.run_fixture(fixture, "--case", "T01")
                self.assertEqual(code, 1, report)
                self.assertEqual(report["cases"][0]["reason"], reason)
                self.assertEqual(fixture.requests, 1)

    async def test_native_wrong_transcript_projection_is_no_longer_accepted(self):
        # Text-only replies must use canonical output_text, not the prior
        # audio-transcript workaround, even when no PCM arrives.
        for fault in ("transcript","transcript_pcm","transcript_mixed","transcript_mismatch",
                      "transcript_missing_done","transcript_media_part","transcript_duration","transcript_late"):
            with self.subTest(fault=fault):
                fixture=Fixture(fault=fault)
                code,report=await self.run_fixture(fixture,"--case","T01")
                self.assertEqual(code,1,report)
                self.assertEqual(report["cases"][0]["reason"],"unexpected_audio")
                self.assertEqual(fixture.requests,1)

    async def test_single_protocol_rejects_retired_alias_and_missing_lifecycle(self):
        for fault,reason,requests in (
            ("retired_alias","retired_protocol_event",0),
            ("crossed_part_added","unexpected_content_part",1),
            ("crossed_part_done","unexpected_content_part",1),
            ("crossed_item_snapshot","unexpected_content_part",1),
            ("transcript_missing_mode","unexpected_response_modalities",1),
            ("missing_assistant_added","output_item_out_of_order",1),
            ("missing_assistant_done","incomplete_response_lifecycle",1),
            ("missing_diagnostics","diagnostic_response_missing_or_duplicate",1),
            ("empty_rate_limit","empty_rate_limit_event",1),
        ):
            fixture=Fixture(fault=fault)
            code,report=await self.run_fixture(fixture,"--case","T01")
            self.assertEqual(code,1,report)
            self.assertEqual(report["cases"][0]["reason"],reason)
            self.assertEqual(fixture.requests,requests)
        fixture=Fixture(fault="unsolicited_diagnostics")
        code,report=await self.run_fixture(fixture,"--case","P01")
        self.assertEqual(code,1,report)
        self.assertEqual(report["cases"][0]["reason"],"unsolicited_diagnostics")
        self.assertEqual(fixture.requests,0)

    async def test_missing_or_foreign_input_ack_blocks_create(self):
        for fault, reason in (("missing_input_ack", "case_timeout"),
                              ("foreign_user_ack", "foreign_user_item")):
            fixture = Fixture(fault=fault)
            code, report = await self.run_fixture(fixture, "--case", "T01")
            self.assertEqual(code, 1, report)
            self.assertEqual(report["cases"][0]["reason"], reason)
            self.assertEqual(fixture.requests, 0)
            self.assertEqual(report["actual_response_create_attempts"], 0)

    async def test_concurrent_error_releases_siblings(self):
        code, report = await self.run_fixture(Fixture(fault="foreign_id"), "--case", "C01")
        self.assertEqual(code, 1, report)
        self.assertEqual(report["cases"][0]["reason"], "response_out_of_order_or_foreign")

    async def test_serial_lifecycles_not_claimed_as_overlap(self):
        code, report = await self.run_fixture(Fixture(fault="serialized"), "--case", "C01")
        self.assertEqual(code, 2, report)
        self.assertEqual(report["cases"][0]["reason"], "response_overlap_not_observed")
        self.assertEqual(report["cases"][0]["checks"]["matching_distinct_answers"], 2)

    async def test_invalid_auth_cannot_pass(self):
        code, report = await self.run_fixture(Fixture(fault="auth_accepts"), "--case", "P01")
        self.assertEqual(code, 1, report)
        self.assertEqual(report["cases"][0]["reason"], "unauthenticated_event")

    async def test_wrong_capacity_fails(self):
        # A target configured for two isn't a successful single-slot test.
        code, report = await self.run_fixture(Fixture(capacity=2), "--suite", "capacity",
                                              "--expect-capacity", "1", "--timeout", "1")
        self.assertEqual(code, 1, report)
        self.assertEqual(report["cases"][0]["reason"], "expected_capacity_rejection")

    async def test_fail_fast_before_model_calls(self):
        fixture = Fixture(fault="auth_accepts")
        code, report = await self.run_fixture(fixture)
        self.assertEqual(code, 1, report)
        self.assertEqual(report["actual_turn_send_attempts"], 0)
        self.assertEqual(fixture.requests, 0)
        self.assertEqual(len(report["cases"]), 4)
        self.assertEqual([r["status"] for r in report["cases"]], ["FAIL", "BLOCKED", "BLOCKED", "BLOCKED"])

    async def test_no_redirect_with_bearer(self):
        destination = Fixture()
        async with serve(destination, "127.0.0.1", 0) as other:
            target = f"ws://127.0.0.1:{other.sockets[0].getsockname()[1]}/v1/realtime"
            def reject(connection, request):
                return Response(302, "Found", Headers([("Location", target)]), b"")
            async def should_not_open(ws):
                self.fail("redirecting handshake upgraded")
            async with serve(should_not_open, "127.0.0.1", 0, process_request=reject) as first:
                args = args_for("--case", "T01")
                args.url = f"ws://127.0.0.1:{first.sockets[0].getsockname()[1]}/v1/realtime"
                cases, turns, conn = runner.prepare(args)
                report = runner.report_base(args, cases, turns, conn)
                code = await runner.execute(args, KEY, report, cases)
            self.assertEqual(code, 2, report)
            self.assertEqual(destination.connections, 0)
            self.assertEqual(report["actual_connection_attempts"], 1)
            self.assertEqual(report["actual_turn_send_attempts"], 0)

    async def test_cli_entrypoint_and_report(self):
        fixture = Fixture()
        with tempfile.TemporaryDirectory() as directory:
            async with serve(fixture, "127.0.0.1", 0) as server:
                port = server.sockets[0].getsockname()[1]
                child = await asyncio.create_subprocess_exec(sys.executable, str(SCRIPT),
                    "--mode", "staging", "--confirm-test-target",
                    "--url", f"ws://127.0.0.1:{port}/v1/realtime",
                    "--case", "T01", "--report-dir", directory,
                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                    env=dict(os.environ, **{runner.KEY_ENV: KEY}))
                stdout, stderr = await asyncio.wait_for(child.communicate(), 10)
            self.assertEqual(child.returncode, 0, stderr.decode())
            evidence = json.loads(next(Path(directory).glob("run-*/report.json")).read_text())
            self.assertEqual(evidence["status"], "PASS")
            self.assertEqual(evidence["actual_turn_send_attempts"], 2)
            self.assertNotIn(KEY, stdout.decode()+stderr.decode()+json.dumps(evidence))


class CompactMediaContractTests(unittest.TestCase):
    def test_media_delta_rejects_heavy_trace_at_all_canonical_locations(self):
        for kind in ("response.output_audio.delta","response.output_audio_transcript.delta"):
            for heavy in ("stage_metrics","omniduplex_request_trace"):
                for location in ("event","metadata","response","duplex"):
                    event={"type":kind,"delta":"fixture"}
                    box={"vllm_omni":{heavy:{"fixture":1},"omniduplex_input_item_id":"input"}}
                    if location=="event": event.update(box)
                    elif location=="metadata": event["metadata"]=box
                    elif location=="response": event["response"]={"metadata":box}
                    else: event["response"]={"metadata":{"duplex_event":box}}
                    evidence=runner.Evidence()
                    with self.assertRaises(runner.CheckError) as caught:
                        runner.receive_recorded(evidence,json.dumps(event))
                    self.assertEqual(caught.exception.code,"redundant_media_trace_snapshot")
                    self.assertEqual(evidence.wire_traffic["downstream"][kind]["count"],1)
                    box["vllm_omni"].pop(heavy)
                    self.assertEqual(runner.receive_recorded(evidence,json.dumps(event)),event)
                    box["vllm_omni"][heavy]={"fixture":1}
                    event["type"]="response.done"
                    self.assertEqual(runner.receive_recorded(evidence,json.dumps(event)),event)


if __name__ == "__main__":
    unittest.main()
