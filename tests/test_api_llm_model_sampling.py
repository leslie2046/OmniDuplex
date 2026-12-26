"""Trusted declared model sampling capabilities, with real adapter payloads."""
import unittest

from omniduplex_native.api_llm import ApiLLMConfig
from omniduplex_native.api_minimax import messages_payload
from omniduplex_native.api_providers import chat_payload
from omniduplex_native.llm_model_profiles import sampling_profile

MESSAGES = [{"role":"user","content":"weather"}]
TOOLS = [{"type":"function","function":{"name":"weather","parameters":{}}}]
STAGE = {"temperature":.7,"max_tokens":1024,"top_p":.8,"presence_penalty":1.5,
         "frequency_penalty":0.0,"top_k":20}


class ModelSamplingTests(unittest.TestCase):
    def test_selected_deepseek_model_default_vs_explicit_valid(self):
        cfg=ApiLLMConfig("", "deepseek-v4-flash","test",provider="deepseek")
        output=chat_payload(cfg,MESSAGES,TOOLS,STAGE)
        self.assertEqual(output["tools"],TOOLS)
        self.assertEqual(output["max_tokens"],1024)
        self.assertEqual(output["temperature"],.7)
        self.assertNotIn("presence_penalty",output)
        self.assertNotIn("frequency_penalty",output)
        self.assertNotIn("top_p",output)  # .8 is below this model declaration's .95
        output=chat_payload(cfg,MESSAGES,TOOLS,{**STAGE,"top_p":.98})
        self.assertEqual(output["top_p"],.98)

    def test_thinking_keeps_model_intersection(self):
        cfg=ApiLLMConfig("", "deepseek-v4-flash","test",provider="deepseek",enable_thinking=True)
        output=chat_payload(cfg,MESSAGES,[],{**STAGE,"top_p":.97})
        self.assertEqual(output["thinking"],{"type":"enabled"})
        self.assertEqual(output["max_tokens"],1024)
        self.assertEqual(output["top_p"],.97)
        self.assertNotIn("temperature",output)
        reasoner=ApiLLMConfig("", "deepseek-reasoner","test",provider="deepseek",enable_thinking=True)
        self.assertNotIn("top_p",chat_payload(reasoner,MESSAGES,[],{**STAGE,"top_p":.97}))

    def test_minimax_model_declared_and_required_wire_field(self):
        cfg=ApiLLMConfig("", "MiniMax-M3","test",provider="minimax")
        output=messages_payload(cfg,MESSAGES,TOOLS,STAGE)
        self.assertEqual(output["max_tokens"],1024)
        self.assertNotIn("temperature",output)
        self.assertNotIn("top_p",output)
        self.assertEqual(output["tools"][0]["name"],"weather")
        self.assertEqual(messages_payload(cfg,MESSAGES,[],{"max_tokens":1e20})["max_tokens"],1024)

    def test_exact_casefold_alias_and_provider_scope(self):
        canonical=ApiLLMConfig("", "Qwen/Qwen3.5-9B",provider="vllm")
        alias=ApiLLMConfig("", "qwen3.5-9b",provider="vllm")
        self.assertEqual(sampling_profile(canonical),sampling_profile(alias))
        output=chat_payload(alias,MESSAGES,[],STAGE)
        self.assertEqual(output["presence_penalty"],1.5)
        self.assertNotIn("frequency_penalty",output)
        self.assertNotIn("top_k",output)

    def test_unknown_model_fallback_adapter_and_invalid_implicit(self):
        cfg=ApiLLMConfig("", "custom-model","test",provider="siliconflow")
        output=chat_payload(cfg,MESSAGES,TOOLS,STAGE)
        self.assertEqual(output["temperature"],.7)
        self.assertEqual(output["top_p"],.8)
        self.assertEqual(output["max_tokens"],1024)
        self.assertNotIn("presence_penalty",output)
        cfg=ApiLLMConfig("", "custom-model",provider="vllm")
        output=chat_payload(cfg,MESSAGES,TOOLS,{"temperature":float("nan"),"max_tokens":10**400,
                                              "presence_penalty":True,"top_p":.5})
        self.assertNotIn("temperature",output)
        self.assertNotIn("max_tokens",output)
        self.assertNotIn("presence_penalty",output)
        self.assertEqual(output["top_p"],.5)
