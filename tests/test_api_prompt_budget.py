import unittest
from types import SimpleNamespace

from plugins.omniduplex_native.prompt import llm_prompt_budget


class ApiBudgetTests(unittest.TestCase):
    def test_remote_output_is_independent_of_local_window(self):
        for limit in (4096, 8192):
            config = {"stage_sampling_params": [None, None, SimpleNamespace(max_tokens=8192)]}
            self.assertEqual(llm_prompt_budget(config, 2, limit, remote=True), 8192)
            with self.assertRaisesRegex(ValueError, "exceeds context budget"):
                llm_prompt_budget(config, 2, limit)
            config["stage_sampling_params"][2].max_tokens = 512
            self.assertEqual(llm_prompt_budget(config, 2, limit), limit - 512)

    def test_invalid_remote_sampling_is_rejected(self):
        for value in (None, True, 0, -1):
            config = {"stage_sampling_params": [SimpleNamespace(max_tokens=value)]}
            with self.assertRaisesRegex(ValueError, "positive integer"):
                llm_prompt_budget(config, 0, 8192, remote=True)
