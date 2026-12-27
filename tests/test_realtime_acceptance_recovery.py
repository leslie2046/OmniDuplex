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
                 reject_close=1013, reject_message="fixture-private",
                 head_reject=None, head_message=None, head_created=False, peer_activity=None, duplicate_ids=False):
        self.capacity, self.retain, self.leak = capacity, retain, leak
        self.reject_code, self.reject_close = reject_code, reject_close
        self.reject_message = reject_message
        self.head_reject, self.head_message = head_reject, head_message
        self.head_created = head_created
        self.head_rejected = 0
        self.head_closed = 0
        self.active = 0
        self.serial = 0
        self.requests = 0
        self.aborts = 0
        self.closed = 0
        self.detached_until = 0
        self.previous = None
        self.peer_activity = peer_activity
        self.duplicate_ids = duplicate_ids
        self.admitted = {}
        self.peak_active = 0
        self.closed_serials = []
        self.aborted_serials = []

    async def __call__(self, ws):
        self.serial += 1
        serial = self.serial
        assert parse_qs(urlsplit(ws.request.path).query).get("protocol") == ["od-v2"]
        assert ws.request.headers["Authorization"] == "Bearer " + KEY
        retained = asyncio.get_running_loop().time() < self.detached_until
        if ((self.peer_activity == "precondition" and self.active >= self.capacity)
            or (self.peer_activity == "recovery" and retained)) and self.admitted:
            # First admitted socket is a retained peer on N>=2. Unsolicited
            # old activity must be rejected before another probe or success.
            peer = self.admitted[min(self.admitted)]
            await peer.send(json.dumps({"type":"response.created","response":{"id":"fixture-private"}}))
        if retained and self.head_reject is not None and self.active == self.capacity - 1:
            # Gateway admitted the WebSocket; Native responds only to its
            # session.update, without acquiring a session in the real case.
            e = json.loads(await ws.recv())
            assert e["type"] == "session.update"
            self.head_rejected += 1
            if self.head_created:
                await ws.send(json.dumps({"type":"session.created","session":{
                    "id":"fixture-unexpected-acquired-session","type":"realtime",
                    "output_modalities":["text"]}}))
            await ws.send(json.dumps({"type":"error","error":{"code":self.head_reject,
                                                             "message":self.head_message}}))
            if self.head_created:
                e = json.loads(await ws.recv())
                assert e["type"] == "session.close"
                await ws.send(json.dumps({"type":"session.closed","reason":"client_close",
                    "session_id":"fixture-unexpected-acquired-session"}))
                await ws.close(code=1000)
            else:
                # No 1013: a Native session-update rejection may leave the
                # socket open. The runner must release the Gateway connection.
                await ws.wait_closed()
            self.head_closed += 1
            return
        if self.active >= self.capacity or retained:
            await ws.send(json.dumps({"type":"error","error":{"code":self.reject_code,
                                                             "message":self.reject_message}}))
            await ws.close(code=self.reject_close)
            return
        sid = "repeat-fixture-session-" + ("duplicate" if self.duplicate_ids else str(serial))
        self.active += 1
        self.admitted[serial] = ws
        self.peak_active = max(self.peak_active, self.active)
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
                    self.closed_serials.append(serial)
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
            self.admitted.pop(serial, None)
            if not explicit and ws.close_code == 1006:
                self.aborts += 1
                self.aborted_serials.append(serial)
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

    async def test_r02_head_retained_after_gateway_released(self):
        with patch.object(probes,"RECOVERY_WAIT_SECONDS",.2):
            for retain, expected_code, expected_rejected in ((.09,0,1),(10,1,2)):
                with self.subTest(retain=retain):
                    fixture=Gateway(retain=retain,head_reject="resource_exhausted",
                        head_message="duplex_session_capacity_exhausted: limit=1")
                    code,report=await self.execute(fixture,"recovery","--expect-capacity","1",
                        "--timeout","45","--global-timeout","60","--max-turns","0","--max-connections","4")
                    self.assertEqual(code,expected_code,report)
                    self.assertEqual(report["actual_connection_attempts"],4)
                    self.assertEqual(report["actual_turn_send_attempts"],0)
                    self.assertEqual(report["actual_response_create_attempts"],0)
                    self.assertEqual(fixture.aborts,1)
                    self.assertEqual(fixture.requests,0)
                    self.assertEqual(fixture.head_rejected,expected_rejected)
                    self.assertEqual(fixture.head_closed,expected_rejected)
                    row=report["cases"][0]
                    self.assertTrue(row["checks"]["occupied_slot_rejected"])
                    self.assertTrue(row["checks"]["abnormal_disconnect_observed"])
                    self.assertFalse(row["checks"]["first_post_drop_admitted"])
                    self.assertEqual(row["checks"]["first_post_drop_rejection_scope"],"head")
                    self.assertIn({"code":"resource_exhausted","phase":"session_update",
                        "capacity_scope":"head","capacity_limit":1},row["server_errors"])
                    if code == 0:
                        self.assertEqual(row["checks"]["recovery_observation"],"deferred_release")
                        self.assertEqual(row["attempts"]["ready_connections"],2)
                        self.assertEqual(row["attempts"]["graceful_close_acks"],1)
                        self.assertFalse(row["checks"]["lease_expiry_cause_verified"])
                    else:
                        self.assertEqual(row["reason"],"slot_not_released_within_recovery_window")
                        self.assertEqual(row["checks"]["late_post_drop_rejection_scope"],"head")
                        self.assertFalse(row["checks"].get("slot_readmitted",False))

    async def test_r02_other_native_rejections_never_retry(self):
        with patch.object(probes,"RECOVERY_WAIT_SECONDS",.2):
            for code_value, message, created in (
                    ("resource_exhausted","duplex_session_capacity_exhausted: limit=5",False),
                    ("resource_exhausted","replica_capacity_exhausted: no replica group has capacity on every stage",False),
                    ("resource_exhausted","fixture-private",False),
                    ("internal_error","duplex_session_capacity_exhausted: limit=1",False),
                    ("resource_exhausted","duplex_session_capacity_exhausted: limit=1",True)):
                with self.subTest(code=code_value,message=message,created=created):
                    f=Gateway(retain=10,head_reject=code_value,head_message=message,head_created=created)
                    code,report=await self.execute(f,"recovery","--expect-capacity","1",
                        "--timeout","45","--global-timeout","60","--max-turns","0","--max-connections","4")
                    self.assertNotEqual(code,0,report)
                    self.assertEqual(report["actual_connection_attempts"],3)
                    self.assertEqual(report["actual_turn_send_attempts"],0)
                    self.assertEqual(f.head_closed,1)
                    self.assertFalse(report["cases"][0]["checks"].get("slot_readmitted",False))

    async def test_r02_wrong_target_and_rejection_do_not_abort_owner(self):
        for fixture in (Gateway(capacity=2),Gateway(reject_code="authorization_error"),
                        Gateway(reject_close=1008),
                        Gateway(reject_code="resource_exhausted",
                                reject_message="duplex_session_capacity_exhausted: limit=1")):
            with self.subTest(capacity=fixture.capacity, reject_code=fixture.reject_code):
                code,report=await self.execute(fixture,"recovery","--expect-capacity","1",
                    "--timeout","45","--global-timeout","60","--max-turns","0","--max-connections","4")
                self.assertNotEqual(code,0,report)
                self.assertEqual(fixture.aborts,0)
                self.assertEqual(fixture.requests,0)
                self.assertEqual(report["actual_connection_attempts"],2)
                self.assertGreaterEqual(fixture.closed,1)

    async def test_multi_slot_c02_releases_only_selected_owner(self):
        for n in (3, 5, 8, 10, 16):
            with self.subTest(n=n):
                f=Gateway(capacity=n)
                code,report=await self.execute(f,"capacity","--expect-capacity",str(n),
                    "--max-turns","0","--max-connections",str(n+2),"--release-wait","0")
                self.assertEqual(code,0,report)
                self.assertEqual(report["actual_connection_attempts"],n+2)
                self.assertEqual(report["actual_turn_send_attempts"],0)
                self.assertEqual(report["actual_response_create_attempts"],0)
                self.assertEqual(f.peak_active,n)
                self.assertEqual(f.closed,n+1)
                self.assertEqual(f.closed_serials[:2],[n,n+2])
                self.assertEqual(f.aborts,0)
                self.assertEqual(f.requests,0)
                row=report["cases"][0]
                self.assertEqual(row["checks"]["retained_idle_peers"],n-1)
                self.assertTrue(row["checks"]["distinct_replacement_confirmed"])
                self.assertEqual(row["attempts"]["graceful_close_acks"],n+1)

    async def test_multi_slot_r02_immediate_or_exact_head_retained(self):
        with patch.object(probes,"RECOVERY_WAIT_SECONDS",.3):
            for n in (3,5,10,16):
                for retain in (0,.15):
                    with self.subTest(n=n,retain=retain):
                        f=Gateway(capacity=n,retain=retain,
                            head_reject="resource_exhausted",
                            head_message=f"duplex_session_capacity_exhausted: limit={n}")
                        code,report=await self.execute(f,"recovery","--expect-capacity",str(n),
                            "--timeout","45","--global-timeout","60","--max-turns","0",
                            "--max-connections",str(n+3))
                        self.assertEqual(code,0,report)
                        self.assertEqual(report["actual_connection_attempts"],n+(3 if retain else 2))
                        self.assertEqual(report["actual_turn_send_attempts"],0)
                        self.assertEqual(report["actual_response_create_attempts"],0)
                        self.assertEqual(f.peak_active,n)
                        self.assertEqual(f.aborted_serials,[n])
                        self.assertEqual(f.closed,n)
                        self.assertEqual(f.closed_serials[0],n+(3 if retain else 2))
                        self.assertEqual(f.requests,0)
                        self.assertEqual(f.head_rejected,1 if retain else 0)
                        row=report["cases"][0]
                        self.assertEqual(row["checks"]["retained_idle_peers"],n-1)
                        self.assertEqual(row["attempts"]["graceful_close_acks"],n)

    async def test_multi_slot_wrong_capacity_or_stale_precondition_never_abort(self):
        for suite in ("capacity","recovery"):
            for f in (Gateway(capacity=2),Gateway(capacity=4),Gateway(capacity=3,duplicate_ids=True),
                      Gateway(capacity=3,peer_activity="precondition")):
                with self.subTest(suite=suite,actual=f.capacity,activity=f.peer_activity,duplicate=f.duplicate_ids):
                    code,report=await self.execute(f,suite,"--expect-capacity","3","--timeout","45",
                        "--global-timeout","60","--max-turns","0","--max-connections","6","--release-wait","0")
                    self.assertNotEqual(code,0,report)
                    self.assertEqual(f.aborts,0)
                    self.assertEqual(f.requests,0)
                    self.assertEqual(report["actual_turn_send_attempts"],0)
                    self.assertFalse(report["cases"][0]["checks"].get("slot_readmitted",False))
                    # A duplicate ID is rejected by Session.ready before
                    # adopting the untrusted lease identity. Do not send a
                    # session.close for it; the already verified owner closes.
                    self.assertEqual(f.closed, 1 if f.duplicate_ids else f.peak_active)
                    self.assertEqual(f.admitted,{})

    async def test_multi_slot_nonexact_head_or_peer_activity_prevents_retry(self):
        with patch.object(probes,"RECOVERY_WAIT_SECONDS",.2):
            for f in (Gateway(capacity=3,retain=10,head_reject="resource_exhausted",
                                head_message="duplex_session_capacity_exhausted: limit=5"),
                      Gateway(capacity=3,retain=10,head_reject="resource_exhausted",
                                head_message="replica_capacity_exhausted: no replica group has capacity on every stage"),
                      Gateway(capacity=3,retain=10,head_reject="resource_exhausted",
                                head_message="fixture-private"),
                      Gateway(capacity=3,retain=10,peer_activity="recovery")):
                with self.subTest(message=f.head_message,activity=f.peer_activity):
                    code,report=await self.execute(f,"recovery","--expect-capacity","3","--timeout","45",
                        "--global-timeout","60","--max-turns","0","--max-connections","6")
                    self.assertNotEqual(code,0,report)
                    self.assertEqual(report["actual_connection_attempts"],5)
                    self.assertEqual(f.aborted_serials,[3])
                    self.assertEqual(f.closed,2)
                    self.assertEqual(f.requests,0)
                    self.assertFalse(report["cases"][0]["checks"].get("slot_readmitted",False))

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
