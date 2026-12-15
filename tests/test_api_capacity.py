import os
import unittest
from unittest.mock import patch

from omniduplex_native.api_capacity import capacity_from_env, validate_capacity
from omniduplex_native.api_asr_worker import create_app as asr_app
from omniduplex_native.api_worker import create_app as llm_app


class CapacityTests(unittest.TestCase):
    def test_defaults_and_independent_overrides(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(capacity_from_env("OMNI_ASR_API_MAX_CONCURRENT"), 4)
            self.assertEqual(capacity_from_env("OMNI_LLM_API_MAX_CONCURRENT"), 4)
        with patch.dict(os.environ, {"OMNI_ASR_API_MAX_CONCURRENT": "8",
                                     "OMNI_LLM_API_MAX_CONCURRENT": "16"}):
            self.assertEqual(capacity_from_env("OMNI_ASR_API_MAX_CONCURRENT"), 8)
            self.assertEqual(capacity_from_env("OMNI_LLM_API_MAX_CONCURRENT"), 16)

    def test_invalid_values_fail_closed(self):
        for value in ("", "0", "-1", "129", "1.5", "abc", " 4", "999999999"):
            with self.subTest(value=value), patch.dict(os.environ, {"LIMIT": value}):
                with self.assertRaises(ValueError):
                    capacity_from_env("LIMIT")
        for value in (True, 0, 129, 1.5, "4"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    validate_capacity(value)
                with self.assertRaises(ValueError):
                    asr_app(None, max_concurrent=value)
                with self.assertRaises(ValueError):
                    llm_app(None, max_concurrent=value)

    def test_valid_boundaries(self):
        for value in (1, 4, 128):
            self.assertEqual(validate_capacity(value), value)
            self.assertIsNotNone(asr_app(None, max_concurrent=value))
            self.assertIsNotNone(llm_app(None, max_concurrent=value))
