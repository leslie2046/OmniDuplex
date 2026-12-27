"""V04 runs the actual SDK runner against local deterministic wire fixtures."""
from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import realtime_acceptance_interrupt as interrupt
from realtime_acceptance_voice import VoiceFixture
from test_realtime_acceptance_voice import voice_events, event, item, require, Rejected


def load_runner():
    spec = importlib.util.spec_from_file_location("interrupt_actual_runner", ROOT / "scripts/realtime-acceptance.py")
    runner = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = runner
    spec.loader.exec_module(runner)
    return runner


KEY = "od_sk_fixture_interrupt_private"
BASE = "od_sk_fixture_base_private"
POSITIVE = "stop tell me the time"
NEGATIVE = "yes understood"
OLD = "private old response"
NEW = "private new response"


def fixtures():
    return interrupt.InterruptFixtures(VoiceFixture(b"\1\0" * 16000, POSITIVE.replace(" ", "")),
                                       VoiceFixture(b"\2\0" * 16000, NEGATIVE.replace(" ", "")))


def state_events(iid, text, *, pending):
    content = [{"type": "input_audio", "transcript": ""}]
    return [event("input_audio_buffer.speech_stopped", item_id=iid, audio_end_ms=1000),
            event("conversation.item.added", item=item(iid, "user", content)),
            event("input_audio_buffer.committed", item_id=iid, event={"semantic_interrupt_pending": pending}),
            event("conversation.item.done", item=item(iid, "user", content))]


class Fixture:
    def __init__(self, fault=None):
        self.fault = fault
        self.keys = []
        self.closes = []
        self.creates = []
        self.acks = []
        self.errors = []

    async def __call__(self, ws):
        try:
            key = ws.request.headers.get("Authorization")
            self.keys.append(key)
            positive = len(self.keys) == 1
            sid = "private-semantic-session-" + str(len(self.keys))
            rid = sid + "-old"
            iid = sid + "-voice-input"
            user = None
            state = None
            frames = 0
            old = voice_events(OLD, rid)
            ref = {"response_id": rid, "item_id": old[4]["item_id"], "output_index": 0, "content_index": 0}
            # Fractional PCM frame ACKs must be cumulative samples, not
            # each chunk rounded independently (11 then +20 -> 1ms).
            old[4]["delta"] = base64.b64encode(b"\1\0" * 11).decode()
            next_audio = event("response.output_audio.delta", delta=base64.b64encode(b"\1\0" * 20).decode(),
                               format="pcm16", sample_rate_hz=24000, **ref)
            async def send(e):
                await ws.send(json.dumps(e))
            async for raw in ws:
                msg = json.loads(raw)
                k = msg["type"]
                if k == "session.update":
                    state = dict(msg["session"], id=sid, omniduplex_semantic_interrupt=True)
                    if self.fault == "semantic_ack_missing":
                        state.pop("omniduplex_semantic_interrupt")
                    if self.fault == "semantic_ack_false":
                        state["omniduplex_semantic_interrupt"] = False
                    if self.fault == "wrong_semantic":
                        state["overlap_policy"] = "listen_only"
                    await send(event("session.created", session=state))
                    await send(event("session.updated", session=state))
                elif k == "conversation.item.create":
                    user = msg["item"]
                    await send(event("conversation.item.added", item=user))
                    await send(event("conversation.item.done", item=user))
                elif k == "response.create":
                    self.creates.append(sid)
                    for e in old[:6]:
                        await send(e)
                    if self.fault == "old_already_done":
                        for e in old[6:]:
                            await send(e)
                elif k == "input_audio_buffer.append":
                    frames += 1
                    if frames == 3:
                        await send(event("input_audio_buffer.speech_started", item_id=iid, audio_start_ms=0))
                        text = "stop" if positive else NEGATIVE
                        if self.fault != "no_partial":
                            await send(event("conversation.item.input_audio_transcription.partial", item_id=iid,
                                             partial_transcript=text, revision=1, discarded=False, content_index=0))
                    if positive and frames == 4 and self.fault == "old_output_budget":
                        for _ in range(2):
                            await send(event("response.output_audio.delta", delta=base64.b64encode(b"\1\0"*182100).decode(),
                                             format="pcm16", sample_rate_hz=24000, **ref))
                    if positive and frames == 10 and self.fault not in ("after_commit", "no_partial", "old_output_budget"):
                        await send(next_audio)
                        terminal = old[6:]
                        reason = ("semantic_interrupt_accepted" if self.fault == "wrong_reason"
                                  else "semantic_early_interrupt")
                        terminal[-1]["response"].update(status="cancelled", status_details={"type":"cancelled", "reason":reason})
                        for e in terminal:
                            await send(e)
                        if self.fault == "stale":
                            await send(next_audio)
                    if positive and frames == 20:
                        if self.fault != "no_partial":
                            await send(event("conversation.item.input_audio_transcription.partial", item_id=iid,
                                             partial_transcript=POSITIVE, revision=2, discarded=False, content_index=0))
                    if not positive and frames == 38 and self.fault != "negative_no_continued":
                        await send(next_audio)
                    if frames == 50:
                        for e in state_events(iid, POSITIVE if positive else NEGATIVE, pending=not positive):
                            await send(e)
                        if positive:
                            if self.fault in ("after_commit", "no_partial"):
                                terminal = old[6:]
                                terminal[-1]["response"].update(status="cancelled", status_details={
                                    "type": "cancelled", "reason": "semantic_early_interrupt"})
                                for e in terminal:
                                    await send(e)
                            await send(event("conversation.item.input_audio_transcription.completed", item_id=iid,
                                             transcript=("unexpected" if self.fault == "wrong_final" else POSITIVE)))
                            new_events = voice_events(NEW, sid + "-new")
                            if self.fault == "new_output_budget":
                                new_delta = dict(new_events[4], delta=base64.b64encode(b"\1\0"*182100).decode())
                                new_events[4:5] = [new_delta, new_delta]
                            for e in new_events:
                                await send(e)
                        else:
                            await send(event("conversation.item.input_audio_transcription.partial", item_id=iid,
                                             partial_transcript="", revision=2, discarded=True))
                            if self.fault != "negative_no_restore":
                                await send(event("overlap.decision", action="listen", reason="semantic_interrupt_restore",
                                                 metadata={"input_item_id":iid, "response_id":rid}))
                            if self.fault not in ("negative_no_continued","negative_no_post_restore"):
                                post_restore = event("response.output_audio.delta",
                                    delta=base64.b64encode(b"\1\0"*29).decode(),
                                    format="pcm16", sample_rate_hz=24000, **ref)
                                await send(post_restore)
                            if self.fault == "negative_cancels":
                                old[-1]["response"].update(status="cancelled", status_details={
                                    "type":"cancelled","reason":"semantic_early_interrupt"})
                            for e in old[6:]:
                                await send(e)
                elif k == "playback.ack":
                    self.acks.append((sid, msg["response_id"], msg["committed_ms"]))
                elif k == "session.close":
                    self.closes.append(sid)
                    await send(event("session.closed", session_id=sid, reason="client_close"))
                    await ws.close()
                    return
                else:
                    raise AssertionError("unexpected request")
        except Exception as exc:
            self.errors.append(type(exc).__name__)


class InterruptTests(unittest.IsolatedAsyncioTestCase):
    def test_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = Path(tmp) / "private-a.wav"
            b = Path(tmp) / "private-b.wav"
            for i, p in enumerate((a,b), start=1):
                with wave.open(str(p), "wb") as w:
                    w.setparams((1, 2, 16000, 16000, "NONE", "not compressed"))
                    w.writeframes(bytes([i,0])*16000)
            args = SimpleNamespace(interrupt_positive_wav=a, interrupt_positive_expected_asr=POSITIVE,
                                   interrupt_negative_wav=b, interrupt_negative_expected_asr=NEGATIVE)
            with self.assertRaisesRegex(Rejected, "interrupt_api_key_required"):
                interrupt.preflight(args, {}, require)
            valid = interrupt.preflight(args, {"streaming":KEY}, require)
            self.assertNotEqual(valid.positive.pcm, valid.negative.pcm)
            args.interrupt_negative_wav = a
            with self.assertRaisesRegex(Rejected, "interrupt_controls_must_differ"):
                interrupt.preflight(args, {"streaming":KEY}, require)

    async def _run(self, fault=None):
        from websockets.asyncio.server import serve
        api = load_runner()
        f = Fixture(fault)
        async with serve(f, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            args = api.parser().parse_args(["--url", f"ws://127.0.0.1:{port}/v1/realtime", "--mode", "staging",
                                           "--confirm-test-target", "--max-turns","4","--max-connections","2"])
            args.timeout = 5
            r = api.Runner(args, BASE, voice_keys={"streaming":KEY})
            r.interrupt_fixtures = fixtures()
            ev = api.Evidence()
            failure = None
            try:
                async with asyncio.timeout(8):
                    await interrupt.semantic_interruption(r, ev, api.require)
            except api.CheckError as exc:
                failure = exc
            return r, ev, f, failure

    async def test_controlled_wrong_route_blocks_at_first_pcm_before_mic(self):
        import socket
        from websockets.asyncio.server import serve
        api=load_runner()
        f=Fixture()
        with socket.socket() as reserved:
            reserved.bind(("127.0.0.1",0))
            fixture_port=reserved.getsockname()[1]
        async with serve(f,"127.0.0.1",0) as server:
            port=server.sockets[0].getsockname()[1]
            args=api.parser().parse_args(["--url",f"ws://127.0.0.1:{port}/v1/realtime",
                "--mode","staging","--confirm-test-target","--max-turns","4","--max-connections","2"])
            args.timeout=5
            r=api.Runner(args,BASE,voice_keys={"interrupt":KEY})
            r.interrupt_fixtures=fixtures()
            r.fixture_config=api.extension("realtime_acceptance_fixture").preflight(
                mode="staging",confirmed=1,api_key=KEY,reserved_keys=(BASE,),
                token="od_fixture_"+"a"*64,port=fixture_port,require=api.require)
            ev=api.Evidence()
            with self.assertRaises(api.CheckError) as failure:
                await r.streaming_semantic_interruption(ev)
            self.assertTrue(failure.exception.blocked)
            self.assertEqual(failure.exception.code,"v04_fixture_utterance_unobserved")
            self.assertEqual((r.budget.connections,r.budget.turns,r.budget.response_creates),(1,1,1))
            self.assertEqual(ev.checks["positive_input_samples_sent"],0)
            self.assertEqual(ev.graceful_close_acks,1)
            self.assertEqual(ev.checks["fixture_proof"]["accepted_utterances"],0)
            self.assertTrue(ev.checks["fixture_proof"]["closed"])
            self.assertNotIn(KEY,json.dumps(ev.checks))
            self.assertNotIn("od_fixture_",json.dumps(ev.checks))

    async def test_actual_socket_positive_and_negative(self):
        r, ev, f, error = await self._run()
        self.assertIsNone(error)
        self.assertEqual(f.errors, [])
        self.assertEqual(f.keys, ["Bearer "+KEY]*2)
        self.assertEqual(len(f.creates), 2)
        self.assertEqual(len(f.closes), 2)
        self.assertEqual((r.budget.connections,r.budget.turns,r.budget.response_creates),(2,4,2))
        self.assertEqual(ev.graceful_close_acks, 2)
        self.assertTrue(ev.checks["positive_early_cancel_observed"])
        self.assertTrue(ev.checks["positive_post_cancel_fixture_sent"])
        self.assertTrue(ev.checks["positive_same_input_partial_after_cancel"])
        self.assertTrue(ev.checks["positive_new_response_completed"])
        self.assertTrue(ev.checks["negative_associated_restore_observed"])
        self.assertTrue(ev.checks["negative_old_audio_after_reference_window"])
        self.assertTrue(ev.checks["negative_old_audio_after_restore"])
        self.assertTrue(ev.checks["negative_final_not_observed"])
        self.assertTrue(ev.checks["negative_private_keep_not_observed"])
        self.assertEqual([v["status"] for v in ev.turns], ["cancelled","completed","completed"])
        # The regressed 11+20 sample ACK cannot be 0+0. Cumulative cursor
        # reaches 1ms without claiming physical playback.
        self.assertEqual([n for sid,rid,n in f.acks if rid.endswith("-old")], [0,1,0,1,2])
        pos = ev.checks["positive_milestones_ms"]
        neg = ev.checks["negative_milestones_ms"]
        self.assertLess(pos["first_old_audio_ms"], pos["first_uplink_attempt_ms"])
        self.assertLessEqual(pos["speech_onset_ms"], pos["first_valid_partial_ms"])
        self.assertLess(pos["first_valid_partial_ms"], pos["old_cancelled_ms"])
        self.assertLess(pos["old_cancelled_ms"], pos["input_commit_ms"])
        self.assertLessEqual(pos["first_new_audio_ms"], pos["new_terminal_ms"])
        self.assertIsNone(pos["restore_ms"])
        self.assertLessEqual(neg["input_commit_ms"], neg["restore_ms"])
        self.assertLessEqual(neg["restore_ms"], neg["old_terminal_ms"])
        self.assertIsNone(neg["first_new_audio_ms"])
        self.assertIsNone(neg["old_cancelled_ms"])
        self.assertLessEqual(pos["first_old_audio_ms"],pos["last_old_audio_ms"])
        self.assertLessEqual(pos["last_old_audio_ms"],pos["old_terminal_ms"])
        self.assertLessEqual(pos["first_new_audio_ms"],pos["last_new_audio_ms"])
        self.assertEqual(ev.checks["positive_fixture_samples"],16000)
        self.assertGreaterEqual(ev.checks["positive_input_duration_ms"],1000)
        self.assertEqual(ev.checks["positive_old_audio_samples"],31)
        self.assertEqual(ev.checks["positive_old_audio_duration_ms"],1.292)
        safe=json.dumps({"checks":ev.checks,"turns":ev.turns})
        for raw in (POSITIVE,NEGATIVE,OLD,NEW,KEY,BASE,"private-semantic-session-"):
            self.assertNotIn(raw, safe)

    async def test_actual_runner_entry_and_preflight_zero_network(self):
        from websockets.asyncio.server import serve
        api = load_runner()
        fake = Fixture()
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp)/"private-positive.wav", Path(tmp)/"private-negative.wav"]
            for i,p in enumerate(paths,start=1):
                with wave.open(str(p),"wb") as w:
                    w.setparams((1,2,16000,16000,"NONE","not compressed"))
                    w.writeframes(bytes([i,0])*16000)
            async with serve(fake,"127.0.0.1",0) as ws:
                port=ws.sockets[0].getsockname()[1]
                args=api.parser().parse_args(["--url",f"ws://127.0.0.1:{port}/v1/realtime","--mode","staging",
                    "--confirm-test-target","--suite","interrupt","--max-turns","4","--max-connections","2",
                    "--interrupt-positive-wav",str(paths[0]),"--interrupt-positive-expected-asr",POSITIVE,
                    "--interrupt-negative-wav",str(paths[1]),"--interrupt-negative-expected-asr",NEGATIVE])
                cases, turns, connections = api.prepare(args)
                self.assertEqual((cases,turns,connections),(("V04",),4,2))
                missing=api.report_base(args,cases,turns,connections)
                self.assertEqual(await api.execute(args,BASE,missing,cases,voice_keys={}),2)
                self.assertEqual(missing["actual_turn_send_attempts"],0)
                self.assertEqual(missing["actual_connection_attempts"],0)
                self.assertEqual(fake.keys,[])
                report=api.report_base(args,cases,turns,connections)
                self.assertEqual(await api.execute(args,BASE,report,cases,voice_keys={"streaming":KEY}),0,
                                 json.dumps(report,ensure_ascii=False))
                self.assertEqual(report["status"],"PASS")
                self.assertEqual((report["actual_connection_attempts"],report["actual_turn_send_attempts"],
                                  report["actual_response_create_attempts"]),(2,4,2))
                serialized=api.write_report(Path(tmp)/"results",report).read_text()
                for raw in (str(paths[0]),str(paths[1]),POSITIVE,NEGATIVE,OLD,NEW,KEY,BASE,"private-semantic-session-"):
                    self.assertNotIn(raw, serialized)
                args.max_turns=3
                with self.assertRaises(api.PlanOverBudget):
                    api.prepare(args)
                self.assertEqual(fake.keys,["Bearer "+KEY]*2)

    async def test_budget_failure_reports_observed_pcm_and_milestones(self):
        for fault, response in (("old_output_budget", "old"), ("new_output_budget", "new")):
            with self.subTest(fault=fault):
                r, ev, f, error = await self._run(fault)
                self.assertEqual(error.code, "voice_output_budget_exhausted")
                self.assertFalse(error.blocked)
                prefix = "positive_" + response
                self.assertEqual(ev.checks[prefix+"_audio_bytes"],728400 + (22 if response == "old" else 0))
                self.assertGreater(ev.checks[prefix+"_audio_duration_ms"],15000)
                marks = ev.checks["positive_milestones_ms"]
                self.assertIsNotNone(marks["first_"+response+"_audio_ms"])
                self.assertIsNone(marks[response+"_terminal_ms"])
                self.assertLessEqual(marks["first_"+response+"_audio_ms"],marks["last_"+response+"_audio_ms"])
                self.assertEqual(ev.checks["positive_fixture_samples"],16000)
                self.assertEqual(ev.checks["positive_input_duration_ms"],ev.checks["positive_input_samples_sent"]/16)
                self.assertIsNotNone(marks["first_valid_partial_ms"])
                self.assertGreater(ev.checks["positive_input_samples_sent"],0)
                if response == "old":
                    self.assertEqual(ev.checks["positive_new_audio_bytes"],0)
                    self.assertIsNone(marks["old_cancelled_ms"])
                else:
                    self.assertEqual(ev.checks["positive_old_audio_bytes"],62)
                    self.assertLess(marks["old_cancelled_ms"],marks["first_new_audio_ms"])
                self.assertEqual((r.budget.connections,r.budget.turns,r.budget.response_creates),(1,2,1))
                serialized=json.dumps(ev.checks)
                for raw in (POSITIVE, NEGATIVE, OLD, NEW, KEY, BASE, "private-semantic-session-"):
                    self.assertNotIn(raw, serialized)

    async def test_positive_wrong_reason_or_late_pcm_or_bad_final(self):
        for fault, reason in (("wrong_reason","interrupt_wrong_cancel_reason"),
                              ("stale","interrupt_late_old_event"),
                              ("wrong_final","interrupt_asr_transcript_mismatch"),
                              ("after_commit","interrupt_cancel_not_early")):
            with self.subTest(fault=fault):
                r, ev, f, error = await self._run(fault)
                self.assertIsNotNone(error)
                self.assertEqual(error.code, reason)
                self.assertFalse(error.blocked)
                self.assertEqual(len(f.keys),1)

    async def test_negative_absence_is_blocked_not_pass(self):
        for fault in ("negative_no_continued","negative_no_restore","negative_no_post_restore"):
            with self.subTest(fault=fault):
                r, ev, f, error = await self._run(fault)
                self.assertIsNotNone(error)
                self.assertEqual(error.code,"interrupt_negative_evidence_missing")
                self.assertTrue(error.blocked)
                self.assertEqual(len(f.keys),2)
        r, ev, f, error = await self._run("negative_cancels")
        self.assertEqual(error.code,"interrupt_negative_cancelled")
        self.assertFalse(error.blocked)

    async def test_missing_overlap_or_semantic_readback(self):
        for fault, reason in (("wrong_semantic","semantic_interrupt_unconfirmed"),
                              ("semantic_ack_missing","semantic_interrupt_unconfirmed"),
                              ("semantic_ack_false","semantic_interrupt_unconfirmed"),
                              ("old_already_done","interrupt_overlap_not_observed"),
                              ("no_partial","interrupt_overlap_not_observed")):
            with self.subTest(fault=fault):
                r, ev, f, error = await self._run(fault)
                self.assertIsNotNone(error)
                self.assertEqual(error.code,reason)
                self.assertTrue(error.blocked)
                self.assertEqual(len(f.keys),1)
                if fault in ("wrong_semantic","semantic_ack_missing","semantic_ack_false"):
                    self.assertEqual((r.budget.turns,r.budget.response_creates),(0,0))
                    self.assertEqual(f.creates, [])
                    self.assertEqual(f.acks, [])


if __name__ == "__main__":
    unittest.main()
