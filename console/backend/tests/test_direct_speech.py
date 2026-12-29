import base64
import json
from types import SimpleNamespace as Box
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from app.direct_speech import SpeechLane, capability, PREFIX
from app.performance import Collector
from app.protocol import native_event


class DirectSpeechTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tick = 1
        self.grant = Box(model="cascade", tts_binding=None)
        self.send, self.publish = AsyncMock(), AsyncMock()
        self.authorized = AsyncMock(return_value=True)
        self.lane = SpeechLane(self.grant, self.send, self.publish, self.authorized, lambda: self.tick)
        await self.negotiate()

    async def negotiate(self, ready=True, audio=True, supported=True):
        session = {"_omniduplex_speech_v1": supported, "modalities": ["audio"] if audio else ["text"],
                   "playback_commit_policy": "ack_only", "omniduplex_speech": "forged"}
        await self.lane.observe({"type": "session.updated", "session": session}, ready)
        self.assertNotIn("_omniduplex_speech_v1", session)
        return session.get("omniduplex_speech")

    async def upload(self, kind="append", key="one", **fields):
        await self.lane.upload({"type": PREFIX + kind, "request_id": key, **fields})
        return self.publish.await_args.args[0]

    async def receive(self, kind, **fields):
        return await self.lane.observe({"type": kind, **fields}, True)

    async def created(self, rid="r"):
        await self.receive("response.created", response={"id": rid, "metadata": {"source": "speech", "request_id": "one"}})

    async def audio(self, rid="r"):
        return await self.receive("response.output_audio.delta", response_id=rid, item_id="item_" + rid,
                                  delta=base64.b64encode(bytes(4800)).decode())

    def test_declared_model_only_and_no_private_signal(self):
        self.assertEqual(capability(self.grant), "buffered")
        for model, mode in [("x5_clone", "incremental"), ("x6_clone", "buffered"), ("unknown", "disabled")]:
            self.grant.tts_binding = Box(model_id=model)
            self.grant.tts_profile = (Box(model_id=model), "xfyun_clone")
            self.assertEqual(capability(self.grant), mode)
        self.grant.model = "minicpm-o"
        self.assertEqual(capability(self.grant), "disabled")
        with self.assertRaises(ValueError):
            native_event({"type":"turn.signal","event":"omniduplex.speech"})
        with self.assertRaises(ValueError):
            native_event({"type":"response.create","response":{"metadata":{"source":"speech"}}})

    async def test_deadline_is_checked_even_before_next_timer_tick(self):
        await self.upload(seq=0,text="test")
        self.tick += 30
        self.assertEqual((await self.upload("commit",seq=1))["error"]["code"], "speech_timeout")
        await self.lane.pump()
        self.send.assert_not_awaited()
        self.assertIsNone(self.lane.pending)

    async def test_no_false_success_and_no_replay_after_timeout(self):
        await self.upload(seq=0,text="test")
        await self.upload("commit",seq=1)
        await self.lane.pump()
        await self.created()
        self.tick += 60
        await self.lane.pump()
        await self.lane.pump()
        self.assertEqual(self.send.await_count,2)
        self.assertEqual(self.publish.await_args.args[0]["error"]["code"],"speech_timeout")
        self.assertFalse(await self.audio())
        await self.receive("response.done",response={"id":"r","status":"cancelled"})
        self.assertIsNone(self.lane.active)
        self.assertEqual((await self.upload(seq=0,text="again"))["error"]["code"],"speech_conflict")

    async def test_text_create_and_old_generation_hold_independent_claims(self):
        await self.receive("response.created", response={"id":"old"})
        self.lane.client_event({"type":"response.create"})
        await self.receive("overlap.decision", reason="text_listen")
        self.assertTrue(self.lane.busy)
        self.lane.client_event({"type":"response.create"})
        await self.receive("overlap.decision", reason="text_judging")
        await self.receive("response.done", response={"id":"old", "status":"completed"})
        self.assertTrue(self.lane.busy)
        await self.receive("overlap.decision", reason="text_listen")
        self.assertFalse(self.lane.busy)
        self.lane.client_event({"type":"response.create"})
        await self.receive("error", error={"code":"response_already_active"})
        self.assertFalse(self.lane.busy)

    async def test_authority_and_socket_isolation(self):
        self.assertIsNone(await self.negotiate(supported=False))
        self.assertEqual(await self.negotiate(ready=False), "disabled")
        self.assertEqual(await self.negotiate(audio=False), "disabled")
        result = await self.upload(text="test", seq=0)
        self.assertEqual(result["error"]["code"], "speech_unavailable")
        await self.negotiate()
        for extra in [{"session_id":"other"}, {"voice":"other"}, {"model":"other"}, {"role":"assistant"},
                      {"api_key":"secret"}, {"busy":"interrupt"}, {"text":"  "}, {"text":"\udfff"}]:
            result = await self.upload(**{"text":"test", "seq":0, **extra})
            self.assertEqual(result["error"]["code"], "speech_invalid")
            self.assertNotIn("secret", str(result))
        await self.upload(text="test", seq=0)
        other = SpeechLane(self.grant, self.send, self.publish, self.authorized)
        other.mode = "buffered"
        await other.upload({"type": PREFIX+"clear", "request_id":"one"})
        self.assertEqual(self.publish.await_args.args[0]["error"]["code"], "speech_conflict")
        await self.upload("commit", seq=1)
        self.authorized.return_value = False
        self.assertEqual(await self.lane.pump(), ("revoked", 1008))
        self.send.assert_not_called()

    async def test_order_limits_cancel_during_recheck(self):
        for seq in (1, -1, 0.0, False, None):
            self.assertEqual((await self.upload(seq=seq, text="x"))["error"]["code"], "speech_conflict")
        self.assertEqual((await self.upload(seq=0,text="a"*513))["error"]["code"], "speech_limit")
        for seq in range(4):
            await self.upload(seq=seq, text="中"*512)
        self.assertEqual((await self.upload(seq=4,text="a"))["error"]["code"], "speech_limit")
        await self.lane.pump()
        self.send.assert_not_called()
        await self.upload("commit", seq=4)
        for kind, fields in [("commit",{}), ("append", {"text":"late"})]:
            error = await self.upload(kind, seq=4, **fields)
            self.assertEqual(error["error"]["code"], "speech_conflict")
        async def cancel():
            await self.upload("clear")
            return True
        self.authorized.side_effect = cancel
        await self.lane.pump()
        self.send.assert_not_called()
        self.assertEqual((await self.upload(seq=0,text="a"))["error"]["code"], "speech_conflict")
        for seq in range(64):
            await self.upload(key="two",seq=seq,text="a")
        self.assertEqual((await self.upload(key="two",seq=64,text="a"))["error"]["code"],"speech_limit")
        self.tick += 30
        await self.lane.pump()
        self.assertIsNone(self.lane.pending)

    async def test_buffered_wait_releases_only_on_playback_confirmation(self):
        await self.upload(seq=0,text="Hello ")
        await self.upload(seq=1,text="there.")
        await self.lane.pump()
        self.send.assert_not_called()
        await self.upload("commit",seq=2)
        await self.lane.pump()
        self.assertEqual(json.loads(self.send.await_args.args[0])["payload"],
                         {"text":"Hello there.", "start":True, "final":True, "request_id":"one"})
        await self.created()
        await self.audio()
        response = {"id":"r","status":"completed"}
        await self.receive("response.done",response=response)
        self.assertEqual(response["metadata"], {"source":"speech","request_id":"one"})
        self.assertEqual((await self.upload(key="two",seq=0,text="wait"))["error"]["code"],"speech_busy")
        self.assertEqual((await self.upload(key="two",seq=0,text="wait",busy="wait"))["state"],"queued")
        await self.upload("commit",key="two",seq=1)
        self.assertEqual((await self.upload(key="three",seq=0,text="x",busy="wait"))["error"]["code"],"speech_busy")
        for item,ms in [("other",100),("item_r",99)]:
            await self.receive("playback.acknowledged",event={"item_id":item,"committed_ms":ms})
            await self.lane.pump()
            self.assertEqual(self.send.await_count,1)
        await self.receive("playback.acknowledged",event={"item_id":"item_r","committed_ms":100})
        await self.lane.pump()
        self.assertEqual(self.send.await_count,2)
        self.assertFalse(await self.audio())

    async def test_incremental_commit_once_and_cancellation_fence(self):
        self.lane.mode = "incremental"
        await self.upload(seq=0,text="first")
        await self.lane.pump()
        await self.upload(seq=1,text=" second")
        await self.created()
        await self.lane.pump()
        await self.upload("commit",seq=2)
        await self.lane.pump()
        self.assertEqual([(v["text"],v["start"],v["final"]) for v in
                          (json.loads(c.args[0])["payload"] for c in self.send.await_args_list)],
                         [("first",True,False),(" second",False,False),("",False,True)])
        self.tick += 20
        await self.upload("clear")
        self.assertIsNone(await self.lane.pump())
        self.assertEqual(json.loads(self.send.await_args.args[0]),{"type":"output_audio_buffer.clear","response_id":"r"})
        self.assertFalse(await self.audio())
        done = {"id":"r","status":"completed"}
        await self.receive("response.done",response=done)
        self.assertEqual(done["status"],"cancelled")
        self.assertFalse(await self.audio())
        self.assertFalse(self.lane.busy)
        await self.receive("response.created",response={"id":"next"})
        self.assertTrue(await self.audio("next"))

    async def test_queued_timeout_hot_switch_and_error_recovery(self):
        await self.receive("input_audio_buffer.speech_started")
        await self.upload(seq=0,text="test",busy="wait")
        self.tick += 10
        await self.lane.pump()
        self.assertEqual(self.publish.await_args.args[0]["error"]["code"],"speech_timeout")
        await self.upload(key="two",seq=0,text="test",busy="wait")
        await self.negotiate(audio=False)
        self.assertIsNone(self.lane.pending)
        await self.negotiate()
        await self.receive("input_audio_buffer.cleared")
        await self.upload(key="three",seq=0,text="test")
        await self.upload("commit",key="three",seq=1)
        await self.lane.pump()
        signal = json.loads(self.send.await_args.args[0])["event_id"]
        self.assertFalse(await self.receive("error",error={"event_id":signal,"code":"speech_busy"}))
        self.assertFalse(self.lane.busy)
        self.assertEqual(self.publish.await_args.args[0]["error"]["request_id"],"three")


def test_direct_usage_not_assigned_to_input_or_language_model():
    events = []
    c = Collector("session", events.append)
    c.observe({"type":"response.created","response":{"id":"r","metadata":{"source":"speech","request_id":"private"}}}, 2)
    c.observe({"type":"response.output_audio.delta","response_id":"r","delta":"AAAAAA=="}, 3)
    c.observe({"type":"response.output_audio.delta","response_id":"r","delta":"AAAAAA=="}, 4)
    c.speech_timing("r",1,1.5,1.2)
    c.observe({"type":"response.done","response":{"id":"r","status":"completed",
               "usage":{"input_tokens":9,"output_tokens":9}}}, 5)
    row = events[-1][1]
    assert row["origin"] == "speech" and "private" not in str(row)
    assert all(row[key] is None for key in ("ttft_ms","ttfa_ms","input_ref","input_tokens","output_tokens"))
    assert row["trace_detail"]["speech"] == {
        "source":"speech","audio_samples":4,"confirmed_ms":0,"playback_ack_ms":None,"submit_ms":500,"commit_ms":200,"end_ms":4000,
        "accepted_to_first_audio_ms":2000,"accepted_to_last_audio_ms":3000,"first_audio_ms":1000,"last_audio_ms":2000}
