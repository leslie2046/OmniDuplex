"""Actual acceptance runner over numeric-loopback deterministic OD-v2 socket."""
import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

from test_realtime_acceptance_voice import event, voice_events

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("judges_actual_runner", ROOT/"scripts/realtime-acceptance.py")
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)
from scripts import realtime_acceptance_judges as judges
from scripts import realtime_acceptance_judge_offline as offline


class Fixture:
    def __init__(self, fault=None):
        self.fault, self.connections, self.creates, self.errors = fault, 0, 0, []

    async def __call__(self, ws):
        self.connections += 1
        n = self.connections
        sid = f"private-session-{n}"
        current = None
        old = None
        async def send(e):
            await ws.send(json.dumps(e))
        async def decision(reason, iid, rid=None):
            await send(event("overlap.decision", reason=reason,
                             action="barge_in" if reason=="text_interrupt" else "listen",
                             metadata={"input_item_id":iid,"response_id":rid}))
        try:
            async for raw in ws:
                msg = json.loads(raw)
                kind = msg["type"]
                if kind=="session.update":
                    state = dict(msg["session"], id=sid)
                    if self.fault=="readback":
                        state["overlap_policy"]="listen_only"
                    await send(event("session.created",session=state))
                    await send(event("session.updated",session=state))
                elif kind=="conversation.item.create":
                    current=msg["item"]
                    await send(event("conversation.item.added",item=current))
                    await send(event("conversation.item.done",item=current))
                elif kind=="response.create":
                    self.creates+=1
                    text=current["content"][0]["text"]
                    iid=current["id"]
                    rid=old[0]["response"]["id"] if old else None
                    if self.fault!="missing_judge":
                        await decision("text_judging",iid,rid)
                    if text==judges.OLD_PROMPT:
                        await decision("text_released",iid)
                        old=voice_events("一二三",sid+"-old")
                        for e in old[:6]:
                            await send(e)
                    elif text==judges.NO_PROMPT:
                        if self.fault=="fallback":
                            await decision("text_fallback",iid,rid)
                        else:
                            await decision("text_listen","foreign" if self.fault=="foreign" else iid,rid)
                        if old:
                            if self.fault=="negative_cancel":
                                old[-1]["response"].update(status="cancelled",status_details={"reason":"text_interrupt"})
                            await send(old[4])
                            for e in old[6:]:
                                await send(e)
                    elif text==judges.YES_PROMPT:
                        if self.fault=="fallback_idle_yes":
                            await decision("text_fallback",iid,rid)
                            # Reproduce the deployed fallback release racing
                            # the runner's graceful session cleanup.
                            await decision("text_released",iid,rid)
                            for e in voice_events("PRIVATE_FALLBACK_REPLY",sid+"-fallback")[:4]:
                                await send(e)
                            continue
                        if self.fault=="unknown_reason":
                            await decision("PRIVATE_ARBITRARY_REASON",iid,rid)
                            continue
                        if self.fault=="false_ignore":
                            await decision("text_listen",iid,rid)
                            continue
                        if old:
                            old[-1]["response"].update(status="cancelled",status_details={
                                "reason":"wrong" if self.fault=="wrong_cancel" else "text_interrupt"})
                            for e in old[6:]:
                                await send(e)
                            await decision("text_interrupt",iid,rid)
                        await decision("text_released",iid,rid)
                        for e in voice_events("你好",sid+"-new"):
                            await send(e)
                    else:
                        raise AssertionError("unexpected fixture prompt")
                elif kind=="playback.ack":
                    pass
                elif kind=="session.close":
                    await send(event("session.closed",session_id=sid,reason="client_close"))
                    return
                else:
                    raise AssertionError("unexpected request kind")
        except Exception as exc:
            self.errors.append(type(exc).__name__)


class JudgesTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_socket_controls_and_false_evidence(self):
        from websockets.asyncio.server import serve
        for fault, status, reason in (
            (None,"PASS","all_assertions_passed"),
            ("readback","BLOCKED","semantic_interrupt_unconfirmed"),
            ("missing_judge","FAIL","judge_decision_order"),
            ("fallback","BLOCKED","judge_final_decision_unconfirmed"),
            ("fallback_idle_yes","BLOCKED","judge_final_decision_unconfirmed"),
            ("unknown_reason","FAIL","judge_unexpected_text_decision"),
            ("foreign","FAIL","judge_foreign_decision"),
            ("false_ignore","FAIL","judge_expected_reply"),
            ("wrong_cancel","FAIL","judge_old_not_semantically_cancelled"),
            ("negative_cancel","FAIL","judge_unexpected_negative_cancel"),
        ):
            with self.subTest(fault=fault):
                fixture=Fixture(fault)
                async with serve(fixture,"127.0.0.1",0) as server:
                    url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                    args=runner.parser().parse_args(["--case","J04","--url",url,"--mode","staging",
                                                    "--confirm-test-target","--max-turns","6","--max-connections","4"])
                    run=runner.Runner(args,"",voice_keys={"streaming":"od_sk_fake_test_key"})
                    result=await run.case("J04")
                self.assertEqual((result["status"],result["reason"]),(status,reason),result)
                self.assertEqual(fixture.errors,[])
                self.assertLessEqual(fixture.creates,6)
                self.assertNotIn("private-session",json.dumps(result))
                if fault is None:
                    self.assertEqual(result["attempts"]["input_turns"],6)
                    self.assertEqual(result["attempts"]["graceful_close_acks"],4)
                    self.assertEqual(len(result["checks"]["judge_controls"]),4)
                    self.assertTrue(all(r["status"]=="PASS" for r in result["checks"]["judge_controls"].values()))
                if fault=="readback":
                    self.assertEqual(fixture.creates,0)
                if fault=="fallback_idle_yes":
                    records = result["checks"]["judge_controls"]
                    self.assertEqual(records["idle_yes"]["status"],"BLOCKED")
                    self.assertEqual(records["idle_yes"]["phase"],"await_final_decision")
                    self.assertEqual(records["idle_yes"]["decisions"],{"text_judging":1,"text_fallback":1})
                    self.assertEqual(records["idle_yes"]["cleanup_decisions"],{"text_released":1})
                    self.assertGreater(records["idle_yes"]["cleanup_response_events"],0)
                    self.assertTrue(result["checks"]["cleanup_late_response_observed"])
                    self.assertTrue(all(records[key]["status"]=="NOT_RUN" for key in ("idle_no","overlap_yes","overlap_no")))
                    self.assertNotIn("PRIVATE_FALLBACK_REPLY",json.dumps(result))
                if fault=="unknown_reason":
                    self.assertEqual(result["checks"]["judge_controls"]["idle_yes"]["decisions"].get("other"),1)
                    self.assertNotIn("PRIVATE_ARBITRARY_REASON",json.dumps(result))

    def test_plan_and_disjoint_offline_coverage(self):
        args=runner.parser().parse_args(["--suite","judge","--mode","staging",
                                       "--max-turns","10","--max-connections","6","--dry-run"])
        cases, turns, conns=runner.prepare(args)
        self.assertEqual((cases,turns,conns),(("J04","V04"),10,6))
        report=runner.report_base(args,cases,turns,conns)
        self.assertEqual(report["selected_offline_cases"],["J01","J02","J03"])
        self.assertTrue(all(n for _,n in offline.GROUPS.values()))
        self.assertNotIn("J01",runner.CASES)
        args=runner.parser().parse_args(["--suite","judge-text","--mode","staging",
                                       "--max-turns","auto","--max-connections","auto","--dry-run"])
        cases, turns, conns=runner.prepare(args)
        self.assertEqual((cases,turns,conns),(("J04",),6,4))
        self.assertEqual(runner.report_base(args,cases,turns,conns)["selected_offline_cases"],[])


if __name__ == "__main__":
    unittest.main()
