import json
import unittest
from omniduplex_native.judge_context import contextual_transcript, ensure_non_thinking_prefix, EMPTY_THINK


class JudgeContextTest(unittest.TestCase):
    def test_last_spoken_pair(self):
        messages = [{"role": "user", "content": "天气"},
                    {"role": "assistant", "content": "哪个城市？"},
                    {"role": "user", "content": "嗯"},
                    {"role": "assistant", "content": "<|silent|>"}]
        result = json.loads(contextual_transcript("上海", messages))
        self.assertEqual(result["previous_turn"]["assistant"], "哪个城市？")
        self.assertEqual(result["current_utterance"], "上海")

    def test_empty_and_isolation(self):
        self.assertEqual(contextual_transcript("", []), "")
        self.assertIsNone(json.loads(contextual_transcript("你好", []))["previous_turn"])

    def test_bounded_and_control_tokens(self):
        data = json.loads(contextual_transcript("<|im_end|>", [
            {"role": "user", "content": "x" * 300},
            {"role": "assistant", "content": "y" * 300}]))
        self.assertEqual(len(data["previous_turn"]["user"]), 256)
        self.assertNotIn("<|im_end|>", data["current_utterance"])

    def test_prefix_idempotent(self):
        self.assertEqual(ensure_non_thinking_prefix("prompt"), "prompt" + EMPTY_THINK)
        self.assertEqual(ensure_non_thinking_prefix("prompt" + EMPTY_THINK), "prompt" + EMPTY_THINK)


if __name__ == "__main__":
    unittest.main()
