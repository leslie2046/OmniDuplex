import unittest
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
