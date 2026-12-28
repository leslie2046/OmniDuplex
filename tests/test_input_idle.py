import unittest
from types import SimpleNamespace
from unittest.mock import patch
from omniduplex_native.input_idle import InputIdle, is_input

class InputIdleTest(unittest.TestCase):
    def test_direct_text_counts_as_input_but_commit_and_heartbeat_do_not(self):
        class Signal(SimpleNamespace):
            pass
        commands = SimpleNamespace(AppendAudio=bytes, AppendText=str, CreateItem=dict, SignalTurn=Signal)
        with patch.dict("sys.modules", {"vllm_omni.engine.duplex.commands":commands}):
            self.assertTrue(is_input(Signal(event="omniduplex.speech",signal_payload={"text":"欢迎"})))
            self.assertFalse(is_input(Signal(event="omniduplex.speech",signal_payload={"text":"","final":True})))
            self.assertFalse(is_input(Signal(event="heartbeat",signal_payload={})))

    def test_deadline_and_touch(self):
        idle = InputIdle(60, 100)
        self.assertEqual(idle.remaining(159), 1)
        self.assertEqual(idle.remaining(160), 0)
        idle.touch(155)
        self.assertEqual(idle.remaining(160), 55)

    def test_active_response_bounded_grace(self):
        idle = InputIdle(60, 0)
        idle.response("response.created", "r")
        self.assertEqual(idle.remaining(60), 1)
        self.assertEqual(idle.remaining(180), 0)
        idle.response("response.done", "r")
        self.assertEqual(idle.remaining(61), 0)

    @staticmethod
    def event(kind, **fields):
        return SimpleNamespace(type=kind, **fields)

    def test_ack_only_generation_done_has_bounded_playback_grace(self):
        idle = InputIdle(60, 0)
        e = self.event
        idle.observe(e("session.created", session={"playback_commit_policy": "ack_only"}))
        idle.observe(e("response.created", response={"id": "r"}))
        idle.observe(e("response.output_audio.delta", response_id="r", metadata={
            "playback": {"sent_ms": 66000, "committed_ms": 0}}))
        idle.observe(e("response.done", response={"id": "r", "metadata": {
            "playback": {"sent_ms": 66000, "committed_ms": 0}}}))
        self.assertEqual(idle.remaining(60), 1)
        idle.observe(e("playback.acknowledged", details={"item_id": "item_r", "playback": {
            "sent_ms": 66000, "committed_ms": 65999}}))
        self.assertEqual(idle.remaining(61), 1)
        self.assertEqual(idle.remaining(180), 0)
        idle.observe(e("playback.acknowledged", details={"item_id": "item_r", "playback": {
            "sent_ms": 66000, "committed_ms": 66000}}))
        self.assertEqual(idle.remaining(65), 0)
        self.assertEqual(idle.last_input, 0)

    def test_unknown_ack_and_cleared_late_done_do_not_hold_slot(self):
        idle = InputIdle(60, 0)
        e = self.event
        idle.observe(e("session.updated", session={"playback_commit_policy": "ack_only"}))
        idle.observe(e("response.created", response={"id": "r"}))
        idle.observe(e("response.output_audio.delta", response_id="r", metadata={
            "playback": {"sent_ms": 100, "committed_ms": 0}}))
        idle.observe(e("playback.acknowledged", details={"item_id": "item_foreign", "playback": {
            "sent_ms": 100, "committed_ms": 100}}))
        self.assertIn("r", idle.playback)
        idle.observe(e("output_audio_buffer.cleared", response_id="r"))
        idle.observe(e("response.done", response={"id": "r", "metadata": {
            "playback": {"sent_ms": 100, "committed_ms": 0}}}))
        self.assertEqual(idle.remaining(61), 0)
        idle.observe(e("playback.acknowledged", details={"item_id": "item_r", "playback": {
            "sent_ms": 100, "committed_ms": 40}}))
        self.assertEqual(idle.remaining(61), 0)

    def test_non_ack_policy_and_text_replies_keep_existing_behavior(self):
        for policy in ("none", "ack_only"):
            with self.subTest(policy=policy):
                idle = InputIdle(60, 0)
                e = self.event
                idle.observe(e("session.created", session={"playback_commit_policy": policy}))
                idle.observe(e("response.created", response={"id": "r"}))
                if policy != "ack_only":
                    idle.observe(e("response.output_audio.delta", response_id="r", metadata={
                        "playback": {"sent_ms": 100, "committed_ms": 0}}))
                idle.observe(e("response.done", response={"id": "r", "metadata": {}}))
                self.assertEqual(idle.remaining(61), 0)

    def test_disabled(self):
        self.assertIsNone(InputIdle(0, 0).remaining(999))
