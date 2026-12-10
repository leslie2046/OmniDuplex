import unittest
from types import SimpleNamespace
from omniduplex_native.text import clean_asr, render_prompt, speech_prefix
from omniduplex_native.pcm import CommitBuffer
from omniduplex_native.projection import parse_calls
from omniduplex_native.cascade import CascadeDuplexPlugin
from omniduplex_native.topology import build_pipeline


class IndependentCascadeTests(unittest.TestCase):
    def test_topologies(self):
        for judged in (False, True):
            pipeline = build_pipeline(judged)
            roles = [s.model_stage for s in pipeline.stages]
            self.assertEqual(roles, ["asr"] + (["response_judge"] if judged else []) + ["llm", "qwen3_tts", "code2wav"])
            self.assertFalse(pipeline.get_validation_errors())
            plugin = CascadeDuplexPlugin(lambda *_: None)
            plugin.configure_pipeline(pipeline)
            self.assertEqual(plugin.input_stage_id({"type": "conversation"}), roles.index("llm"))
            self.assertEqual(plugin.input_stage_id({"audio": "AAAAAA=="}), 0)

    def test_pcm_rollback(self):
        buf = CommitBuffer()
        buf.prepare_append({"audio": "AAAAAA==", "sample_rate_hz": 16000, "format": "pcm_f32le"},
                           operation_id="a", chunk_period_ms=1000, allow_emit=False)
        reservation = buf.prepare_commit(operation_id="b", chunk_period_ms=1000)
        self.assertEqual(reservation.byte_count, 4)
        reservation.rollback()
        self.assertEqual(buf.pending_byte_count, 4)
        self.assertTrue(buf.had_speech)

    def test_text_and_tool_boundaries(self):
        self.assertEqual(clean_asr("language Chinese<asr_text>你好"), "你好")
        self.assertEqual(speech_prefix("你好<tool_ca"), "你好")
        self.assertEqual(speech_prefix("<think>hidden</think>你好"), "你好")
        tools = [{"function": {"name": "weather"}}]
        calls = parse_calls('<tool_call>{"name":"weather","arguments":{"city":"上海"}}</tool_call>', "req", tools)
        self.assertEqual(len(calls), 1)
        self.assertEqual(parse_calls('<tool_call>{"name":"unknown","arguments":{}}</tool_call>', "req", tools), [])
        self.assertIn("你好", render_prompt("system", [{"role": "user", "content": "你好"}], []))


if __name__ == "__main__":
    unittest.main()
