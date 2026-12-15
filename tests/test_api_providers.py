import json
import os
import unittest
from unittest.mock import patch

import httpx

from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMError, chat_messages, stream_chat
from omniduplex_native.api_profile import config_from_env


def sse(events):
    return "".join("data: " + json.dumps(event) + "\n\n" for event in events)


TOOLS = [{"type": "function", "function": {"name": "weather", "description": "weather",
         "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}}]
MESSAGES = chat_messages("system", [{"role": "user", "content": "weather?"}])


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def collect(self, config, handler, *, tools=(), messages=MESSAGES):
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return [out async for out in stream_chat(config, messages, tools=tools,
                    sampling={"temperature": .7, "top_p": .8, "max_tokens": 1024,
                              "presence_penalty": 1.5}, client=client)]

    async def test_official_chat_endpoints_and_provider_parameters(self):
        cases = [
            ("siliconflow", "https://api.siliconflow.cn/v1/chat/completions", {"enable_thinking": False}),
            ("deepseek", "https://api.deepseek.com/chat/completions", {"thinking": {"type": "disabled"}}),
            ("xinference", "http://127.0.0.1:9997/v1/chat/completions", {"enable_thinking": False}),
            ("vllm", "http://127.0.0.1:8000/v1/chat/completions", {"chat_template_kwargs": {"enable_thinking": False}}),
            ("qwen", "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions", {"enable_thinking": False}),
        ]
        for provider, url, fields in cases:
            with self.subTest(provider=provider):
                config = ApiLLMConfig("", "test-model", "test-key", provider=provider, enable_thinking=False)

                def handler(request):
                    self.assertEqual(str(request.url), url)
                    self.assertEqual(request.headers["Authorization"], "Bearer test-key")
                    payload = json.loads(request.content)
                    self.assertEqual(payload["model"], "test-model")
                    self.assertEqual(payload["tools"], TOOLS)
                    for key, value in fields.items():
                        self.assertEqual(payload[key], value)
                    if provider == "siliconflow":
                        self.assertNotIn("stream_options", payload)
                        self.assertNotIn("presence_penalty", payload)
                    else:
                        self.assertEqual(payload["stream_options"], {"include_usage": True})
                    return httpx.Response(200, text=sse([
                        {"choices": [{"delta": {"reasoning_content": "private"}}]},
                        {"choices": [{"delta": {"content": "Hi"}, "finish_reason": "null" if provider == "qwen" else None}]},
                        {"choices": [{"delta": {}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 8, "completion_tokens": 2}},
                    ]) + "data: [DONE]\n\n")
                outputs = await self.collect(config, handler, tools=TOOLS)
                self.assertEqual([o.text for o in outputs], ["Hi", "Hi"])
                self.assertEqual(outputs[-1].completion_tokens, 2)
                self.assertIsNone(outputs[-1].reasoning_content)
                self.assertIsNone(outputs[0].reasoning_observed)
                self.assertIs(outputs[-1].reasoning_observed, True)

    async def test_deepseek_tool_safe_default_and_usage_terminal(self):
        config = ApiLLMConfig("", "deepseek-flash", "test-key", provider="deepseek")
        def handler(request):
            self.assertEqual(json.loads(request.content)["thinking"], {"type": "disabled"})
            return httpx.Response(200, text=sse([
                {"choices": [{"delta": {"content": "Hello"}, "finish_reason": "stop"}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}],
                 "usage": {"prompt_tokens": 9, "completion_tokens": 1}}
            ]))
        result = await self.collect(config, handler, tools=TOOLS)
        self.assertEqual(result[-1].prompt_tokens, 9)
        self.assertIs(result[-1].reasoning_observed, False)
        enabled = ApiLLMConfig("", "deepseek-flash", "test-key", provider="deepseek", enable_thinking=True)
        with self.assertRaisesRegex(ApiLLMError, "Unsupported API LLM provider configuration"):
            await self.collect(enabled, handler, tools=TOOLS)

    async def test_minimax_tool_loop_preserves_blocks_without_speaking_thinking(self):
        config = ApiLLMConfig("https://api.minimaxi.com/v1", "MiniMax-M3", "test-key",
                              provider="minimax", enable_thinking=True)
        start = {"type": "message_start", "message": {"content": [], "usage": {"input_tokens": 12}}}
        def block_start(index, block):
            return {"type": "content_block_start", "index": index, "content_block": block}
        def delta(index, kind, **data):
            return {"type": "content_block_delta", "index": index, "delta": {"type": kind, **data}}
        def stop(index):
            return {"type": "content_block_stop", "index": index}
        def terminal(reason):
            return [{"type": "message_delta", "delta": {"stop_reason": reason}, "usage": {"output_tokens": 5}},
                    {"type": "message_stop"}]
        thinking = {"type": "thinking", "thinking": "private reasoning", "signature": "opaque"}
        text = {"type": "text", "text": "Checking."}
        tool = {"type": "tool_use", "id": "toolu_provider", "name": "weather", "input": {"city": "Tokyo"}}
        first = [
            start, block_start(0, {"type": "thinking", "thinking": ""}),
            delta(0, "thinking_delta", thinking="private "), delta(0, "thinking_delta", thinking="reasoning"),
            delta(0, "signature_delta", signature="opaque"), stop(0),
            block_start(1, {"type": "text", "text": ""}), delta(1, "text_delta", text="Checking."), stop(1),
            block_start(2, {"type": "tool_use", "id": "toolu_provider", "name": "weather", "input": {}}),
            delta(2, "input_json_delta", partial_json='{"city":'),
            delta(2, "input_json_delta", partial_json='"Tokyo"}'), stop(2), *terminal("tool_use")]
        second = [start, block_start(0, {"type": "text", "text": ""}),
                  delta(0, "text_delta", text="Sunny."), stop(0), *terminal("end_turn")]

        def handler(request):
            self.assertEqual(str(request.url), "https://api.minimaxi.com/anthropic/v1/messages")
            self.assertEqual(request.headers["x-api-key"], "test-key")
            self.assertEqual(request.headers["anthropic-version"], "2023-06-01")
            payload = json.loads(request.content)
            self.assertEqual(payload["system"], "system")
            self.assertEqual(payload["thinking"], {"type": "adaptive"})
            self.assertEqual(payload["tools"][0]["input_schema"], TOOLS[0]["function"]["parameters"])
            self.assertNotIn("presence_penalty", payload)
            if len(payload["messages"]) == 1:
                return httpx.Response(200, text=sse(first))
            self.assertEqual(payload["messages"][-2], {"role": "assistant", "content": [thinking, text, tool]})
            self.assertEqual(payload["messages"][-1], {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "toolu_provider", "content": "sunny"}]})
            return httpx.Response(200, text=sse(second))

        result = await self.collect(config, handler, tools=TOOLS)
        self.assertEqual([o.text for o in result], ["Checking.", "Checking."])
        final = result[-1]
        self.assertEqual(final.provider_blocks, [thinking, text, tool])
        self.assertIs(final.reasoning_observed, True)
        self.assertIsNone(result[0].provider_blocks)
        self.assertEqual(final.prompt_tokens, 12)
        self.assertEqual(final.completion_tokens, 5)
        call = final.tool_calls[0]
        batch = [{"call_id": "native", "name": call["name"], "arguments": call["arguments"],
                  "output": "sunny", "api_context": {"id": call["id"], "assistant": {
                      "content": final.text, "provider_blocks": final.provider_blocks}}}]
        history = [{"role": "user", "content": "weather?"}, {"role": "assistant", "content": "Checking."}]
        continued = await self.collect(config, handler, tools=TOOLS,
                                       messages=chat_messages("system", history, [batch]))
        self.assertEqual(continued[-1].text, "Sunny.")
        self.assertEqual(continued[-1].finish_reason, "stop")
        self.assertIs(continued[-1].reasoning_observed, False)

    async def test_thinking_observed_without_retaining_private_content(self):
        config = ApiLLMConfig("", "test-model", "test-key", provider="deepseek", enable_thinking=True)
        def handler(request):
            payload = json.loads(request.content)
            self.assertEqual(payload["thinking"], {"type": "enabled"})
            self.assertNotIn("temperature", payload)
            return httpx.Response(200, text=sse([
                {"choices": [{"delta": {"reasoning_content": "private-reasoning"}}]},
                {"choices": [{"delta": {"content": "42"}, "finish_reason": "stop"}]},
            ]))
        outputs = await self.collect(config, handler)
        self.assertEqual(outputs[-1].text, "42")
        self.assertIs(outputs[-1].reasoning_observed, True)
        self.assertIsNone(outputs[-1].reasoning_content)
        self.assertNotIn("private-reasoning", repr(outputs))

    async def test_minimax_truncated_or_error_stream(self):
        config = ApiLLMConfig("", "MiniMax-M3", "test-key", provider="minimax")
        for events in ([{"type": "message_start", "message": {"content": []}}],
                       [{"type": "error", "error": {"message": "secret provider body"}}]):
            with self.assertRaises(ApiLLMError) as caught:
                await self.collect(config, lambda _: httpx.Response(200, text=sse(events)))
            self.assertNotIn("secret provider body", str(caught.exception))

    def test_provider_selection_is_server_owned_and_validated(self):
        spec = {"base_url_env": "OMNI_LLM_API_BASE_URL", "model_env": "OMNI_LLM_API_MODEL",
                "api_key_env": "OMNI_LLM_API_KEY"}
        with patch.dict(os.environ, {"OMNI_LLM_API_PROVIDER": "qwen", "OMNI_LLM_API_BASE_URL": "",
                "OMNI_LLM_API_MODEL": "qwen-plus", "OMNI_LLM_API_KEY": "test-key",
                "OMNI_LLM_API_ENABLE_THINKING": "false"}):
            config = config_from_env(spec)
            self.assertEqual(config.provider, "qwen")
            self.assertFalse(config.enable_thinking)
        self.assertRaises(ValueError, ApiLLMConfig, "", "model", provider="unknown")
        self.assertRaises(ValueError, ApiLLMConfig, "", "model", provider="deepseek")
        self.assertRaises(ValueError, ApiLLMConfig, "http://router/v1", "model", "test-key", provider="deepseek")
        self.assertRaises(ValueError, ApiLLMConfig, "https://proxy.example/v1", "model", "test-key", provider="minimax")
        self.assertEqual(ApiLLMConfig("http://router/v1", "model").endpoint, "http://router/v1/chat/completions")
