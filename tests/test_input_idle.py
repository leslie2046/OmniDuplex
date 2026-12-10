import unittest
from omniduplex_native.input_idle import InputIdle

class InputIdleTest(unittest.TestCase):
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
