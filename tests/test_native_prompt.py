import unittest
import json
from omniduplex_native.api_profile import REQUEST_KEY, api_prompt
from omniduplex_native.prompt import native_prompt, llm_prompt_budget
from types import SimpleNamespace
from omniduplex_native.text import speech_prefix

class FakeTokenizer:
    def apply_chat_template(self, messages, **kwargs):
        self.messages = messages
        self.kwargs = kwargs
        return " ".join(str(m.get("content", "")) for m in messages)
    def encode(self, text, **kwargs):
        return text.split()

class NativePromptTests(unittest.TestCase):
    def test_trim_complete_turns(self):
        tokenizer = FakeTokenizer()
        native_prompt(tokenizer, "system", [
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": "old answer"},
            {"role": "user", "content": "new question"},
        ], [], budget=3)
        self.assertEqual([m["content"] for m in tokenizer.messages], ["system", "new question"])
        self.assertFalse(tokenizer.kwargs["enable_thinking"])

    def test_reject_oversize_current(self):
        with self.assertRaises(ValueError):
            native_prompt(FakeTokenizer(), "system", [{"role":"user","content":"one two"}], [], budget=2)

    def test_history_limit_preserves_whole_turns_and_current_tool_exchange(self):
        tokenizer = FakeTokenizer()
        history = [
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": "old answer"},
            {"role": "user", "content": "recent question"},
            {"role": "assistant", "content": "recent answer"},
            {"role": "user", "content": "current question"},
        ]
        exchanges = [[{"call_id": "weather-1", "name": "weather", "arguments": "{}", "output": "sunny"}]]
        for limit, expected_history in ((0, history[-1:]), (1, history[-3:])):
            with self.subTest(limit=limit):
                native_prompt(tokenizer, "system", history, [], exchanges, budget=100, history_turns=limit)
                info = {"instructions": "system", "cascade_history_turns": limit, "cascade_prompt_budget": 1024}
                prompt = api_prompt(info, history, exchanges)
                api_messages = json.loads(prompt["additional_information"][REQUEST_KEY])["messages"]
                for messages in (tokenizer.messages, api_messages):
                    self.assertEqual(messages[1:-2], expected_history)
                    self.assertEqual(messages[-1]["tool_call_id"], "weather-1")
                    self.assertEqual(messages[-1]["content"], "sunny")

    def test_partial_markers(self):
        self.assertEqual(speech_prefix("hello<thi"), "hello")
        self.assertEqual(speech_prefix("<think>secret"), "")
        self.assertEqual(speech_prefix("hello<tool_ca"), "hello")


class PromptBudgetTests(unittest.TestCase):
    def test_judged_audio_uses_llm_not_asr_budget(self):
        params = tuple(SimpleNamespace(max_tokens=n) for n in (256, 1, 512, 4096, 65536))
        self.assertEqual(llm_prompt_budget({"stage_sampling_params": params}, 2, 4096), 3584)

    def test_plain_cascade(self):
        params = [SimpleNamespace(max_tokens=n) for n in (256, 1024, 4096, 65536)]
        self.assertEqual(llm_prompt_budget({"stage_sampling_params": params}, 1, 8192), 7168)

    def test_invalid_or_missing_snapshot(self):
        with self.assertRaises(ValueError):
            llm_prompt_budget({}, 2, 4096)
        with self.assertRaises(ValueError):
            llm_prompt_budget({"stage_sampling_params": SimpleNamespace(max_tokens=256)}, 2, 4096)
        with self.assertRaises(ValueError):
            llm_prompt_budget({"stage_sampling_params": [SimpleNamespace(max_tokens=4096)]}, 0, 4096)

class ToolContextBudgetTests(unittest.TestCase):
    def test_parallel_observations_are_compacted_without_losing_call_ids(self):
        class CharTokenizer(FakeTokenizer):
            def encode(self, text, **kwargs):
                return list(text)

        tok = CharTokenizer()
        batch = [
            {"call_id": "weather", "name": "weather", "arguments": "{}",
             "output": json.dumps({"city": "Nanjing", "weather": "sunny", "data": "x" * 4000})},
            {"call_id": "oil", "name": "oil", "arguments": "{}",
             "output": json.dumps({"city": "Nanjing", "price": 7.5, "data": "y" * 4000})},
        ]
        result = native_prompt(tok, "system", [{"role": "user", "content": "weather and oil"}],
                               [], [batch], budget=800)
        self.assertLessEqual(len(result), 800)
        calls = next(m for m in tok.messages if "tool_calls" in m)["tool_calls"]
        self.assertEqual([c["id"] for c in calls], ["weather", "oil"])
        outputs = [m for m in tok.messages if m["role"] == "tool"]
        self.assertEqual([m["tool_call_id"] for m in outputs], ["weather", "oil"])
        for m in outputs:
            self.assertTrue(json.loads(m["content"])["truncated"])
        self.assertIn("sunny", outputs[0]["content"])
        self.assertIn("7.5", outputs[1]["content"])
        self.assertEqual(len(batch[0]["output"]) > 4000, True)

    def test_small_observation_is_preserved_exactly(self):
        tok = FakeTokenizer()
        batch = [{"call_id": "a", "name": "weather", "arguments": "{}", "output": '{"ok":true}'}]
        native_prompt(tok, "system", [{"role": "user", "content": "weather"}],
                      [], [batch], budget=100)
        self.assertEqual(tok.messages[-1]["content"], batch[0]["output"])
