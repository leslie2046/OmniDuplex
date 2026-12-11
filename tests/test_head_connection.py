import unittest
from omniduplex_native.head_connection import HeadConnection


class HeadConnectionTests(unittest.TestCase):
    def test_timeout_and_new_generation_never_means_ready(self):
        now = [0]
        reply = ["a"]
        def probe():
            if reply[0] is None:
                raise TimeoutError()
            return reply[0]
        monitor = HeadConnection(probe, "a", clock=lambda: now[0])
        self.assertEqual(monitor.tick(), "CONNECTED")
        reply[0] = None
        now[0] = 9
        self.assertEqual(monitor.tick(), "CONNECTED")
        now[0] = 10
        self.assertEqual(monitor.tick(), "RECONNECTING")
        for _ in range(100):
            now[0] += 2
            self.assertEqual(monitor.tick(), "RECONNECTING")
        reply[0] = "b"
        self.assertEqual(monitor.tick(), "REBIND_REQUIRED")
        self.assertEqual(monitor.generation, "a")
        self.assertEqual(monitor.tick(), "REBIND_REQUIRED")

    def test_same_generation_reconnect(self):
        now = [0]
        reply = ["a"]
        monitor = HeadConnection(lambda: reply[0], "a", clock=lambda: now[0])
        reply[0] = None
        now[0] = 12
        self.assertEqual(monitor.tick(), "RECONNECTING")
        reply[0] = "a"
        self.assertEqual(monitor.tick(), "CONNECTED")
