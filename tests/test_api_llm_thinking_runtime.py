"""GPU-free runtime proof, provider payload and request-local cache isolation."""
import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMOutput, ApiLLMError, stream_chat
from omniduplex_native.api_providers import chat_payload
from omniduplex_native.api_minimax import messages_payload
from omniduplex_native.api_worker import create_app
from omniduplex_native.llm_thinking_profiles import apply_thinking, MODE, EFFORT, BUDGET
from omniduplex_native.api_routes import LLM_THINKING_CLAIM

MESSAGES = [{"role": "user", "content": "fixture"}]
TOOLS = [{"type": "function", "function": {"name": "fixture"}}]


class RuntimeThinking(unittest.IsolatedAsyncioTestCase):
    def test_unset_wire_preserves_each_adapter_and_false_is_explicit(self):
        fixtures = [
            ("deepseek", "deepseek-v4-flash", "https://api.deepseek.com", {"thinking": {"type": "disabled"}}),
            ("qwen", "qwen3.8-flash", "https://dashscope.aliyuncs.com/compatible-mode/v1", {}),
            ("siliconflow", "unknown-fixture", "https://api.siliconflow.cn/v1", {}),
            ("minimax", "unknown-fixture", "https://api.minimax.io/anthropic", {}),
            ("openai", "unknown-fixture", "http://fixture/v1", {}),
            ("vllm", "unknown-fixture", "http://fixture/v1", {}),
            ("xinference", "unknown-fixture", "http://fixture/v1", {}),
        ]
        for provider, model, endpoint, expected in fixtures:
            with self.subTest(provider=provider):
                config = ApiLLMConfig(endpoint, model, "fixture-key", provider=provider)
                adapter = messages_payload if provider == "minimax" else chat_payload
                self.assertIs(apply_thinking(config, {}), config)
                self.assertEqual(adapter(apply_thinking(config, {}), MESSAGES, (), {}), adapter(config, MESSAGES, (), {}))
                body = adapter(config, MESSAGES, (), {})
                for key in ("thinking", MODE, EFFORT, BUDGET, "chat_template_kwargs", "output_config"):
                    self.assertEqual(body.get(key), expected.get(key))
        config = ApiLLMConfig("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.8-flash",
                              "fixture-key", provider="qwen", enable_thinking=True)
        self.assertEqual(chat_payload(apply_thinking(config, {MODE: False}), MESSAGES, (), {})[MODE], False)
        self.assertEqual(chat_payload(config, MESSAGES, (), {})[MODE], True)

    def test_deepseek_guard_and_declared_budget(self):
        cfg = ApiLLMConfig("https://api.deepseek.com", "deepseek-v4-flash", "fixture", provider="deepseek")
        thinking = apply_thinking(cfg, {MODE: True, EFFORT: "max"})
        body = chat_payload(thinking, MESSAGES, (), {"temperature": 0.7})
        self.assertEqual(body["thinking"], {"type":"enabled"})
        self.assertEqual(body[EFFORT], "max")
        self.assertNotIn("temperature", body)
        with self.assertRaises(ValueError):
            chat_payload(thinking, MESSAGES, TOOLS, {})
        with self.assertRaises(ApiLLMError):
            apply_thinking(cfg, {MODE: False, EFFORT: "max"})
        with self.assertRaises(ApiLLMError):
            apply_thinking(cfg, {BUDGET: 1024})
        qwen = ApiLLMConfig("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.8-flash", "fixture", provider="qwen")
        body = chat_payload(apply_thinking(qwen, {MODE: True, BUDGET: 64}), MESSAGES, (), {})
        self.assertEqual(body[BUDGET], 64)

    async def test_worker_interleaves_three_apps_with_same_cached_model(self):
        config = ApiLLMConfig("https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen3.8-flash",
                              "fixture", provider="qwen")
        resolver = AsyncMock()
        resolver.select.return_value = config
        bodies = {}
        async def provider(selected, messages, *, tools, sampling):
            name = messages[-1]["content"]
            bodies[name] = chat_payload(selected, messages, tools, sampling)
            await asyncio.sleep(0)
            yield ApiLLMOutput("visible")
            yield ApiLLMOutput("visible", finish_reason="stop")
        app = create_app(resolver, provider, max_concurrent=4)
        route = {"route": "odm_" + "a"*60, "connection_ref": "model:one", "model_id": config.model}
        async with app.router.lifespan_context(app), httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://worker") as client:
            async def run(name, values=None):
                data = {"messages": [{"role":"user", "content": name}], "tools": [], "route":route}
                if values is not None:
                    data[LLM_THINKING_CLAIM] = values
                return await client.post("/generate", json=data)
            results = await asyncio.gather(run("one", {MODE: True, BUDGET: 64}), run("two", {MODE: False}), run("three"))
            self.assertTrue(all("visible" in result.text for result in results))
            self.assertEqual(bodies["one"][MODE], True)
            self.assertEqual(bodies["one"][BUDGET], 64)
            self.assertEqual(bodies["two"][MODE], False)
            self.assertNotIn(BUDGET, bodies["two"])
            self.assertNotIn(MODE, bodies["three"])
            self.assertEqual(resolver.select.await_count, 3)
            self.assertIsNone(config.enable_thinking)
            self.assertEqual(config.thinking_parameters, ())
            bad = await run("bad", {MODE: 1})
            self.assertEqual(bad.status_code, 400)
            denied = await run("unknown", {MODE: False, BUDGET: 64})
            self.assertIn("Unsupported application thinking parameters", denied.text)
            self.assertNotIn("unknown", bodies)

    async def test_reasoning_only_chunks_do_not_become_spoken_text(self):
        config = ApiLLMConfig("https://api.deepseek.com", "deepseek-v4-flash", "fixture", provider="deepseek")
        events = [{"choices":[{"delta":{"reasoning_content":"private-only"}}]},
                  {"choices":[{"delta":{"content":"visible"},"finish_reason":"stop"}]}]
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200,
                text="".join("data: "+json.dumps(e)+"\n\n" for e in events)))) as client:
            outputs = [o async for o in stream_chat(apply_thinking(config,{MODE:True}), MESSAGES, client=client)]
        self.assertEqual([o.text for o in outputs if o.api_reasoning_display is None], ["visible","visible"])
        self.assertEqual([o.text for o in outputs if o.api_reasoning_display is not None], ["", ""])
        self.assertTrue(all(o.reasoning_content is None for o in outputs))
