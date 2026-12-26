import unittest
from types import SimpleNamespace
from unittest.mock import patch
from omniduplex_native.tool_parser import extract_native_calls, parser_name_for_config


class NativeToolParserTests(unittest.TestCase):
    def test_dispatch(self):
        self.assertEqual(parser_name_for_config(SimpleNamespace(hf_overrides={"omniduplex_tool_parser":"qwen3_xml"})), "qwen3_xml")
        self.assertEqual(parser_name_for_config(SimpleNamespace(hf_overrides={"omniduplex_tool_parser":"qwen3_json"})), "qwen3_json")
        self.assertEqual(parser_name_for_config(SimpleNamespace(hf_overrides={"omniduplex_tool_parser":"qwen3_xml"}), "hermes"), "hermes")
        self.assertIsNone(parser_name_for_config(SimpleNamespace(model="Qwen/Qwen3.5-9B", hf_overrides={})))

    def test_official_parser_and_allowlist(self):
        tools = [{"type": "function", "function": {"name": "weather", "parameters": {"type": "object"}}}]
        calls = [SimpleNamespace(function=SimpleNamespace(name=name, arguments=args))
                 for name, args in [("weather", '{"city":"Shanghai"}'), ("unknown", "{}"), ("weather", "[]")]]
        result = SimpleNamespace(tools_called=True, tool_calls=calls)
        with patch("omniduplex_native.tool_parser.ToolParserManager.get_tool_parser") as registry:
            registry.return_value.return_value.extract_tool_calls.return_value = result
            first = extract_native_calls("raw", "request", tools, object(), "qwen3_xml")
            second = extract_native_calls("raw", "request", tools, object(), "qwen3_xml")
            self.assertEqual(len(first), 1)
            self.assertEqual(first, second)
            self.assertEqual(first[0]["name"], "weather")
            registry.assert_called_with("qwen3_xml")

    def test_no_tools(self):
        self.assertEqual(extract_native_calls("text", "req", [], None, None), [])
