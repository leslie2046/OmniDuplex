"""The native consumer must see terminal events before marking the request closed."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from omniduplex_native.projection import CascadeDataPlane


class ProjectionTerminalTest(unittest.TestCase):
    def setUp(self):
        self.plane = CascadeDataPlane(lambda *args: "encoded")
        self.plane.configure(2, 4)
        self.rid = "test-request"
        self.plane.set_request(self.rid, ("text", "audio"), [])

    def output(self, stage, audio=None):
        return SimpleNamespace(
            request_id=self.rid, stage_id=stage, finished=True,
            multimodal_output={} if audio is None else {"audio": audio, "sr": 24000},
        )

    def consume(self, output, decision=None):
        with patch("omniduplex_native.projection.get_duplex_output_decision", return_value=decision), patch(
            "omniduplex_native.projection.duplex_turn_id_from_request_id", return_value=0
        ):
            terminals = []
            for event in self.plane.project_output(output, None):
                # Mirror the upstream model_channel guard at the actual yield.
                self.assertFalse(self.plane.is_terminal(self.rid))
                if event.get("end_of_turn"):
                    terminals.append(event)
                    self.plane.mark_terminal(self.rid)
            self.assertEqual(len(terminals), 1)
            self.assertTrue(self.plane.is_terminal(self.rid))
            self.assertEqual(list(self.plane.project_output(output, None)), [])
            return terminals[0]

    def test_empty_codec_terminal_after_audio(self):
        self.plane.requests[self.rid].audio_sent = True
        with patch("omniduplex_native.projection.completion", return_value=None):
            event = self.consume(self.output(4))
        self.assertTrue(event["audio_complete"])

    def test_codec_terminal_with_audio(self):
        event = self.consume(self.output(4, np.zeros(240, dtype=np.float32)))
        self.assertTrue(event["audio_complete"])
        self.assertEqual(event["audio_data"], "encoded")

    def test_judge_rejection_terminal(self):
        event = self.consume(self.output(1), SimpleNamespace(
            metadata={"model_listen": True, "listen_source": "response_judge"}
        ))
        self.assertTrue(event["is_listen"])

    def test_text_only_terminal(self):
        self.plane.set_request(self.rid, ("text",), [])
        with patch("omniduplex_native.projection.output_text", return_value="hello"), patch(
            "omniduplex_native.projection.extract_native_calls", return_value=[]
        ):
            event = self.consume(self.output(2))
        self.assertTrue(event["end_of_turn"])


if __name__ == "__main__":
    unittest.main()
