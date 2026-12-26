"""CPU deployment config and verified streaming-tool envelope tests."""
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import yaml

from omniduplex_native.tool_parser_config import FIELD, declared_parser, supports_streaming_speech


class ToolParserConfigTests(unittest.TestCase):
    def test_default_yaml_declares_actual_adapter(self):
        root=Path(__file__).resolve().parents[1]
        cfg=yaml.safe_load((root/"deploy/native/cascade_judge_9b.yaml").read_text())
        llm=cfg["stages"][2]
        lookup=Mock(return_value=object)
        self.assertEqual(declared_parser(SimpleNamespace(hf_overrides=llm["hf_overrides"]),lookup=lookup),"qwen3_xml")
        lookup.assert_called_once_with("qwen3_xml")

    def test_unknown_model_has_no_guess_and_override_is_explicit(self):
        lookup=Mock(return_value=object)
        model=SimpleNamespace(model="anything-qwen3.5",model_arch="Qwen3_5ForConditionalGeneration",hf_overrides={})
        self.assertIsNone(declared_parser(model, lookup=lookup))
        lookup.assert_not_called()
        model.hf_overrides={FIELD:"qwen3_xml"}
        self.assertEqual(declared_parser(model, override="hermes",lookup=lookup),"hermes")
        lookup.assert_called_once_with("hermes")

    def test_invalid_declaration_and_registry_rejected(self):
        for invalid in ("", " qwen3_xml", True, {"name":"hermes"}, "openai_api"):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                declared_parser(SimpleNamespace(hf_overrides={FIELD:invalid}), lookup=Mock())
        with self.assertRaisesRegex(ValueError,"not registered"):
            declared_parser(SimpleNamespace(hf_overrides={FIELD:"missing"}),lookup=Mock(side_effect=KeyError))
        self.assertIsNone(declared_parser(SimpleNamespace(hf_overrides={FIELD:None}),lookup=Mock()))

    def test_stream_safety_is_parser_contract_not_model_name(self):
        for name in ("qwen3_xml","qwen3_json","openai_api"):
            self.assertTrue(supports_streaming_speech(name))
        for name in ("hermes","qwen3_unknown","custom",None):
            self.assertFalse(supports_streaming_speech(name))
