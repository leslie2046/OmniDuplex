"""Actual runner entry point against isolated loopback recovery/history oracle."""
import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from test_realtime_acceptance import runner, args_for, KEY
from scripts import realtime_acceptance_recovery as probes
from scripts import realtime_test_config as config

ROOT = Path(__file__).resolve().parents[1]


class Gateway:
    def __init__(self, *, capacity=1, retain=0, leak=False, reject_code="capacity_exhausted",
                 reject_close=1013):
        self.capacity, self.retain, self.leak = capacity, retain, leak
        self.reject_code, self.reject_close = reject_code, reject_close
        self.active = 0
        self.serial = 0
        self.requests = 0
        self.aborts = 0
        self.closed = 0
        self.detached_until = 0
        self.previous = None

    async def __call__(self, ws):
        self.serial += 1
        assert parse_qs(urlsplit(ws.request.path).query).get("protocol") == ["od-v2"]
        assert ws.request.headers["Authorization"] == "Bearer " + KEY
        if self.active >= self.capacity or asyncio.get_running_loop().time() < self.detached_until:
            await ws.send(json.dumps({"type":"error","error":{"code":self.reject_code,
                                                             "message":"fixture-private"}}))
            await ws.close(code=self.reject_close)
            return
        sid = "repeat-fixture-session-" + str(self.serial)
        self.active += 1
        explicit = False
        marker = self.previous if self.leak else None
        item_id = prompt = None
        async def emit(kind, **fields):
            await ws.send(json.dumps({"type":kind, **fields}, ensure_ascii=False))
        try:
            async for raw in ws:
                e = json.loads(raw)
                kind = e["type"]
                if kind == "session.update":
                    cfg = e["session"]
                    assert cfg["type"] == "realtime" and cfg["output_modalities"] == ["text"]
                    for ack in ("session.created", "session.updated"):
                        await emit(ack, session={"id":sid, "model":"cascade",
                                                "type":"realtime", "output_modalities":["text"],
                                                "turn_detection":None, "tools":[]})
                elif kind == "session.close":
                    explicit = True
                    self.closed += 1
                    await emit("session.closed", session_id=sid, reason="client_close")
                    await ws.close(code=1000)
                    return
                elif kind == "conversation.item.create":
                    item = e["item"]
                    item_id = item["id"]
                    prompt = item["content"][0]["text"]
                    found = re.search(r"OD[A-F0-9]{12}", prompt)
                    if found:
                        marker = self.previous = found.group()
                    await emit("conversation.item.added", item=item)
                    await emit("conversation.item.done", item={**item,"status":"completed"})
                elif kind == "response.create":
                    self.requests += 1
                    rid = sid + "-response-" + str(self.requests)
                    out = rid + "-item"
                    answer = "OK" if "只输出 OK" in prompt else marker or "NONE"
                    item = {"id":out,"type":"message","role":"assistant","content":[]}
                    await emit("response.created", response={"id":rid,"status":"in_progress",
                                                            "output_modalities":["text"]})
                    await emit("conversation.item.added", item=item)
                    await emit("response.output_item.added", response_id=rid,item=item,output_index=0)
                    await emit("response.content_part.added",response_id=rid,item_id=out,
                               part={"type":"text","text":""})
                    await emit("response.output_text.delta",response_id=rid,item_id=out,
                               input_item_id=item_id,delta=answer)
                    await emit("response.output_text.done",response_id=rid,item_id=out,text=answer)
                    await emit("response.content_part.done",response_id=rid,item_id=out,
                               part={"type":"text","text":answer})
                    terminal = {**item,"content":[{"type":"output_text","text":answer}]}
                    await emit("response.output_item.done",response_id=rid,item=terminal)
                    await emit("conversation.item.done",item=terminal)
                    await emit("response.done",response={"id":rid,"status":"completed","output":[terminal]})
                else:
                    raise AssertionError("unexpected fixture event")
        except ConnectionClosed:
            pass
        finally:
            self.active -= 1
            if not explicit and ws.close_code == 1006:
                self.aborts += 1
                self.detached_until = asyncio.get_running_loop().time() + self.retain


class RecoveryAcceptance(unittest.IsolatedAsyncioTestCase):
    async def execute(self, fixture, suite, *extra):
        async with serve(fixture,"127.0.0.1",0) as server:
            args = args_for("--suite",suite,"--url",
                f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime",*extra)
            cases, turns, connections = runner.prepare(args)
            report = runner.report_base(args,cases,turns,connections)
            report["mode"]="offline_fixture"
            status=await runner.execute(args,KEY,report,cases)
        self.assertEqual(fixture.active,0)
        serialized=json.dumps(report)
        self.assertNotIn(KEY,serialized)
        self.assertNotIn("fixture-private",serialized)
        if fixture.previous:
            self.assertNotIn(fixture.previous,serialized)
        return status,report

    async def test_t02_history_isolation_and_leak_rejected(self):
        for leak in (False,True):
            with self.subTest(leak=leak):
                fixture=Gateway(leak=leak)
                code,report=await self.execute(fixture,"history","--max-turns","3","--max-connections","2")
                self.assertEqual(code,1 if leak else 0,report)
                self.assertEqual(fixture.requests,3)
                self.assertEqual(fixture.aborts,0)
                self.assertEqual(fixture.closed,2)
                self.assertEqual(report["actual_connection_attempts"],2)
                self.assertEqual(report["actual_turn_send_attempts"],3)
                row=report["cases"][0]
                self.assertEqual(row["reason"],"answer_mismatch" if leak else "all_assertions_passed")
                if not leak:
                    self.assertTrue(row["checks"]["fresh_history_isolated"])

    async def test_r02_immediate_deferred_and_no_release(self):
        with patch.object(probes,"RECOVERY_WAIT_SECONDS",.2):
            for retain, expected_code, expected_attempts in ((0,0,3),(.09,0,4),(10,1,4)):
                with self.subTest(retain=retain):
                    fixture=Gateway(retain=retain)
                    code,report=await self.execute(fixture,"recovery","--expect-capacity","1",
                        "--timeout","45","--global-timeout","60","--max-turns","0","--max-connections","4")
                    self.assertEqual(code,expected_code,report)
                    self.assertEqual(fixture.aborts,1)
                    self.assertEqual(fixture.requests,0)
                    self.assertEqual(report["actual_connection_attempts"],expected_attempts)
                    self.assertEqual(report["actual_turn_send_attempts"],0)
                    self.assertEqual(report["actual_response_create_attempts"],0)
                    row=report["cases"][0]
                    self.assertTrue(row["checks"]["abnormal_disconnect_observed"])
                    if code == 0:
                        self.assertTrue(row["checks"]["slot_readmitted"])
                        self.assertFalse(row["checks"]["lease_expiry_cause_verified"])
                        self.assertEqual(row["checks"]["recovery_observation"],
                                         "deferred_release" if retain else "first_probe")
                        self.assertEqual(row["attempts"]["graceful_close_acks"],1)
                    else:
                        self.assertEqual(row["reason"],"slot_not_released_within_recovery_window")

    async def test_r02_wrong_target_and_rejection_do_not_abort_owner(self):
        for fixture in (Gateway(capacity=2),Gateway(reject_code="authorization_error"),
                        Gateway(reject_close=1008)):
            with self.subTest(capacity=fixture.capacity, reject_code=fixture.reject_code):
                code,report=await self.execute(fixture,"recovery","--expect-capacity","1",
                    "--timeout","45","--global-timeout","60","--max-turns","0","--max-connections","4")
                self.assertNotEqual(code,0,report)
                self.assertEqual(fixture.aborts,0)
                self.assertEqual(fixture.requests,0)
                self.assertEqual(report["actual_connection_attempts"],2)
                self.assertGreaterEqual(fixture.closed,1)

    async def test_history_no_args_entry_and_role_preflight(self):
        fixture=Gateway()
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            scripts=root/"scripts"
            scripts.mkdir()
            for name in ("realtime-acceptance.py","realtime_test_config.py","realtime_acceptance_recovery.py"):
                shutil.copyfile(ROOT/"scripts"/name,scripts/name)
            async with serve(fixture,"127.0.0.1",0) as server:
                url=f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/realtime"
                env=root/".env.test"
                env.write_text(f"OD_TEST_ENDPOINT={url}\nOD_REALTIME_TEST_API_KEY={KEY}\n"
                               "OD_ACCEPTANCE_SUITE=history\nOD_ACCEPTANCE_MAX_TURNS=3\n"
                               "OD_ACCEPTANCE_MAX_CONNECTIONS=2\nOD_TEST_RUN=1\nOD_TEST_CONFIRM_TARGET=1\n")
                env.chmod(0o600)
                proc=await asyncio.create_subprocess_exec(
                    os.sys.executable,str(scripts/"realtime-acceptance.py"),cwd=root,
                    env={k:v for k,v in os.environ.items() if k not in config.ALLOWED},
                    stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                out,err=await asyncio.wait_for(proc.communicate(),15)
                self.assertEqual(proc.returncode,0,(out,err))
                self.assertNotIn(KEY,out.decode()+err.decode())
            self.assertEqual(fixture.requests,3)
            self.assertEqual(fixture.closed,2)
            report=json.loads(next((root/"test-results/acceptance").glob("run-*/report.json")).read_text())
            self.assertEqual(report["status"],"PASS")

    def test_plans_and_safety_guards(self):
        for extra in (("--suite","recovery"),("--suite","recovery","--expect-capacity","1"),
                      ("--suite","recovery","--expect-capacity","1","--timeout","60",
                       "--global-timeout","60","--mode","live"),
                      ("--case","R02","--case","T02","--expect-capacity","1","--timeout","60",
                       "--global-timeout","60")):
            with self.subTest(extra=extra),self.assertRaises(runner.CheckError):
                runner.prepare(args_for(*extra))
        args=args_for("--suite","recovery","--expect-capacity","1","--timeout","45",
                      "--global-timeout","60","--max-turns","0","--max-connections","4")
        self.assertEqual(runner.prepare(args),(("R02",),0,4))
        self.assertEqual(runner.prepare(args_for("--suite","history")),(("T02",),3,2))
        self.assertEqual(runner.prepare(args_for("--suite","interrupt")),(("V04",),4,2))
        self.assertEqual(runner.prepare(args_for("--suite","full","--max-turns","11","--max-connections","19"))[1:],
                         (11,19))
        self.assertEqual(config.acceptance_key_names(("V04",)),("OD_PERF_API_KEY",))
        self.assertEqual(config.acceptance_key_names(("T02","R02")),("OD_REALTIME_TEST_API_KEY",))


if __name__ == "__main__":
    unittest.main()
