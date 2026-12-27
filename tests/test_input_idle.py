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

    def test_disabled(self):
        self.assertIsNone(InputIdle(0, 0).remaining(999))
