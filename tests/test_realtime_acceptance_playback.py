"""V05 actual no-argument acceptance entry and pinned public ACK projection."""
from __future__ import annotations

import asyncio
import base64
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import realtime_acceptance_playback as playback
import realtime_test_config as config
from test_realtime_acceptance_voice import event, input_events, voice_events, require, Rejected

KEY = "od_sk_" + "v" * 40
REF = "private fixture ASR"
SID = "private-playback-session"


def receipt(rid, cursor, **overrides):
    fields = dict(type="playback.acknowledged", session_id=SID, epoch=0, item_id="item_"+rid,
                  played_ms=cursor, committed_ms=cursor, truncate=False, history_committed=True,
                  playback=dict(generated_ms=cursor,sent_ms=cursor,played_ms=cursor,committed_ms=cursor))
    fields.update(overrides)
    return event("playback.acknowledged", event=fields)


class Server:
    def __init__(self, fault=None):
        self.fault = fault
        self.connections = 0
        self.acks = []
        self.frames = []
        self.closed = 0
        self.errors = []
        self.responses = 0

    async def __call__(self, ws):
        self.connections += 1
        frames = 0
        terminal_tick = None
        try:
            assert ws.request.headers["Authorization"] == "Bearer "+KEY
            async def send(e):
                await ws.send(json.dumps(e))
            async for raw in ws:
                msg = json.loads(raw)
                k=msg["type"]
                if k=="session.update":
                    d=dict(msg["session"],id=SID)
                    if self.fault=="no_policy":
                        d.pop("playback_commit_policy",None)
                    if self.fault=="wrong_overlap":
                        d["overlap_policy"]="semantic_interrupt"
                    await send(event("session.created",session=d))
                    await send(event("session.updated",session=d))
                elif k=="input_audio_buffer.append":
                    idx=len(self.acks)+1
                    assert idx<=2
                    if idx==2 and frames==0 and self.fault=="stale":
                        await send(event("response.output_audio.delta", response_id="private-response-1",
                            item_id="item_private-response-1",delta="AQACAA==",output_index=0,content_index=0))
                        continue
                    frames+=1
                    iid="private-input-"+str(idx)
                    source=input_events()
                    for e in source:
                        if "item_id" in e:
                            e["item_id"]=iid
                        if "item" in e:
                            e["item"]["id"]=iid
                        if e["type"].endswith("transcription.completed"):
                            e["transcript"]=REF
                    if frames==1:
                        await send(source[0])
                    if frames==15:
                        rid="private-response-"+str(idx)
                        resp=voice_events("private answer",rid)
                        aid="item_"+rid
                        for e in resp:
                            if "item_id" in e:
                                e["item_id"]=aid
                            if "item" in e:
                                e["item"]["id"]=aid
                            if e["type"]=="response.done":
                                e["response"]["output"][0]["id"]=aid
                        # 11 + 20 + 29 samples = 2ms floor. Each packet floor
                        # separately is just 1ms, so the fixture catches that bug.
                        resp[4:5]=[dict(resp[4],delta=base64.b64encode(b"\1\0"*n).decode())
                                   for n in (11,20,29)]
                        for e in source[1:-1]+resp[:4]+source[-1:]+resp[4:]:
                            await send(e)
                        terminal_tick=time.monotonic()
                        self.frames.append(frames)
                        self.responses+=1
                elif k=="playback.ack":
                    idx=len(self.acks)+1
                    assert terminal_tick is not None and time.monotonic()-terminal_tick>=.20
                    rid="private-response-"+str(idx)
                    assert msg["response_id"]==rid and msg["item_id"]=="item_"+rid
                    assert msg["played_ms"]==msg["committed_ms"]==2
                    self.acks.append(msg)
                    frames=0
                    terminal_tick=None
                    e=receipt(rid,2)
                    if self.fault=="wrong_item":
                        e["event"]["item_id"]="private-other"
                    if self.fault=="wrong_cursor":
                        e["event"]["playback"]["sent_ms"]=3
                    if self.fault!="missing_ack":
                        await send(e)
                    if self.fault=="duplicate_ack":
                        await send(e)
                elif k=="session.close":
                    self.closed+=1
                    await send(event("session.closed",session_id=SID,reason="client_close"))
                    await ws.close()
                    return
                else:
                    raise AssertionError("unexpected SDK event")
        except Exception as exc:
            self.errors.append(type(exc).__name__)


class PlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self,fault=None,*,omit_fixture=False):
        from websockets.asyncio.server import serve
        fake=Server(fault)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            scripts=root/"scripts"
            scripts.mkdir()
            for filename in ("realtime-acceptance.py","realtime_test_config.py",
                             "realtime_acceptance_voice.py","realtime_acceptance_playback.py"):
                shutil.copyfile(ROOT/"scripts"/filename,scripts/filename)
            wav=root/"private.wav"
            if not omit_fixture:
                with wave.open(str(wav),"wb") as w:
                    w.setparams((1,2,16000,4800,"NONE","not compressed"))
                    w.writeframes(b"\1\0"*4800)
            async with serve(fake,"127.0.0.1",0) as server:
                port=server.sockets[0].getsockname()[1]
                env=root/".env.test"
                env.write_text(f"""OD_TEST_ENDPOINT=ws://127.0.0.1:{port}/v1/realtime
OD_TEST_RUN=1
OD_TEST_CONFIRM_TARGET=1
OD_TEST_MODE=staging
OD_PERF_LOCAL_KEY={KEY}
OD_ACCEPTANCE_SUITE=playback
OD_ACCEPTANCE_MAX_TURNS=2
OD_ACCEPTANCE_MAX_CONNECTIONS=1
OD_ACCEPTANCE_TIMEOUT=4
OD_ACCEPTANCE_GLOBAL_TIMEOUT=8
OD_ACCEPTANCE_VOICE_WAV={wav}
OD_ACCEPTANCE_VOICE_EXPECTED_ASR={REF}
""")
                env.chmod(0o600)
                proc=await asyncio.create_subprocess_exec(sys.executable,"scripts/realtime-acceptance.py",
                    cwd=root,env={k:v for k,v in os.environ.items() if k not in config.ALLOWED},
                    stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.PIPE)
                stdout,stderr=await asyncio.wait_for(proc.communicate(),12)
                reports=list((root/"test-results"/"acceptance").glob("*/report.json"))
                self.assertEqual(len(reports),1,(stdout.decode(),stderr.decode()))
                raw=reports[0].read_text()
                for value in (REF,KEY,str(wav),SID,"private-response-","private answer","private-input-"):
                    self.assertNotIn(value,raw)
                return proc.returncode,json.loads(raw),fake

    async def test_no_args_two_turns_same_socket_final_ack(self):
        code,report,fake=await self._run()
        self.assertEqual(code,0,report)
        self.assertEqual(report["status"],"PASS")
        self.assertEqual((report["actual_connection_attempts"],report["actual_turn_send_attempts"],
                          report["actual_response_create_attempts"]),(1,2,0))
        self.assertEqual((fake.connections,fake.responses,fake.closed,len(fake.acks)),(1,2,1,2))
        self.assertEqual(fake.errors,[])
        checks=report["cases"][0]["checks"]
        self.assertTrue(checks["playback_two_turns_same_socket"])
        self.assertFalse(checks["physical_playback_observed"])
        self.assertTrue(checks["playback_turn_1_receipt_confirmed"])
        self.assertTrue(checks["playback_turn_2_receipt_confirmed"])
        self.assertEqual(checks["playback_turn_1_expected_cursor_ms"],2)
        self.assertEqual(checks["playback_turn_2_expected_cursor_ms"],2)

    async def test_faults_stop_without_second_input(self):
        for fault,reason in (("wrong_item","playback_receipt_identity"),("wrong_cursor","playback_receipt_cursor"),
                            ("duplicate_ack","unexpected_playback_receipt"),("missing_ack","case_timeout")):
            with self.subTest(fault=fault):
                code,report,fake=await self._run(fault)
                self.assertEqual(code,1,report)
                self.assertEqual(report["cases"][0]["reason"],reason,report)
                self.assertEqual(report["actual_turn_send_attempts"],1)
                self.assertEqual(fake.responses,1)
                self.assertEqual(fake.connections,1)

    async def test_stale_and_preconditions(self):
        code,report,fake=await self._run("stale")
        self.assertEqual(code,1,report)
        self.assertEqual(report["cases"][0]["reason"],"late_previous_playback_event",report)
        self.assertEqual(fake.responses,1)
        for fault in ("no_policy","wrong_overlap"):
            code,report,fake=await self._run(fault)
            self.assertEqual(code,2,report)
            self.assertEqual(report["cases"][0]["reason"],"playback_policy_unconfirmed")
            self.assertEqual(report["actual_turn_send_attempts"],0)
            self.assertEqual(fake.responses,0)
        code,report,fake=await self._run(omit_fixture=True)
        self.assertEqual(code,2,report)
        self.assertEqual(fake.connections,0)

    def test_pinned_producer_to_gateway_receipt(self):
        pin=os.environ.get("OMNI_WIRE_PINNED_SOURCE")
        if not pin:
            self.skipTest("set OMNI_WIRE_PINNED_SOURCE to exact upstream vllm_omni source")
        from test_realtime_wire_projection import exec_module, without_engine_imports
        root=Path(pin)
        wire=runpy.run_path(str(root/"protocol/realtime/events.py"))
        duplex=exec_module("od_playback_duplex_wire",without_engine_imports((root/"protocol/duplex/events.py").read_text()),
            **{k:v for k,v in wire.items() if not k.startswith("__")},
            realtime_events=SimpleNamespace(**wire),REALTIME_ERROR_TYPES_BY_CODE={})
        # Exact public typed producer's serialization from the pinned package,
        # with the details shape of playback_ledger.apply_playback_ack.
        details=receipt("private-response-1",2)["event"]
        native=duplex.PlaybackAcknowledged(details=details).to_realtime()
        profile=runpy.run_path(str(ROOT/"console/backend/app/wire_profile.py"))["WireProfile"]()
        projected=profile.project(json.dumps(native),native["type"])
        self.assertIsNotNone(projected)
        playback.confirm_receipt(json.loads(projected),session_id=SID,item_id="item_private-response-1",
                                 expected=2,require=require)
        details["playback"]["sent_ms"]=3
        with self.assertRaises(Rejected):
            playback.confirm_receipt(duplex.PlaybackAcknowledged(details=details).to_realtime(),
                session_id=SID,item_id="item_private-response-1",expected=2,require=require)


if __name__=="__main__":
    unittest.main()
