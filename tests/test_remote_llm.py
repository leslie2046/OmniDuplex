import asyncio
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import httpx
from omniduplex_native.remote_llm import (ApiConfig, RemoteLLMError, StreamDecoder,
    api_prompt, build_body, request_payload, stream_chat)


class Tokenizer:
    def encode(self, text, **kwargs):
        return list(text)


def config():
    return ApiConfig("http://example.test/v1", "remote-model", "secret", 2)


def params():
    return SimpleNamespace(n=1, temperature=0.7, top_p=0.8, max_tokens=64, top_k=20)


TOOLS = [{"type": "function", "function": {"name": "weather", "parameters": {"type": "object"}}}]


def event(delta, finish=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def sse(*chunks):
    return "".join("data: " + json.dumps(c) + "\n\n" for c in chunks) + "data: [DONE]\n\n"


class RemoteLLMTests(unittest.IsolatedAsyncioTestCase):
    def test_config(self):
        with patch.dict(os.environ, {"OMNI_LLM_API_BASE_URL": "http://host/v1",
                                     "OMNI_LLM_API_MODEL": "model"}, clear=True):
            self.assertEqual(ApiConfig.from_env().model, "model")
        with patch.dict(os.environ, {"OMNI_LLM_API_BASE_URL": "http://user:secret@host/v1",
                                     "OMNI_LLM_API_MODEL": "model"}, clear=True):
            with self.assertRaises(ValueError):
                ApiConfig.from_env()

    def test_history(self):
        exchange = [[{"call_id": "call_test", "name": "weather", "arguments": '{"city":"Tokyo"}',
                      "output": '{"temperature":20}'}]]
        prompt = api_prompt(Tokenizer(), {"instructions": "system"}, [{"role": "user", "content": "weather"}],
                            TOOLS, exchange, budget=2000)
        self.assertEqual(prompt["prompt_token_ids"], [0])
        payload = request_payload(SimpleNamespace(**prompt))
        body = build_body(config(), payload, params())
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user", "assistant", "tool"])
        self.assertEqual(body["messages"][-1]["tool_call_id"], "call_test")
        self.assertNotIn("top_k", body)
        self.assertEqual(body["model"], "remote-model")

    def test_budget(self):
        history = [{"role": "user", "content": "old" * 300},
                   {"role": "assistant", "content": "old answer"},
                   {"role": "user", "content": "new"}]
        prompt = api_prompt(Tokenizer(), {"instructions": "system"}, history, [], budget=200)
        payload = request_payload(SimpleNamespace(**prompt))
        self.assertEqual([m["content"] for m in payload["messages"]], ["system", "new"])

    async def test_stream_content_tools_usage(self):
        chunks = sse(event({"reasoning_content": "never speak"}), event({"content": "hello."}),
                     event({"tool_calls": [{"index": 0, "function": {"name": "weather", "arguments": '{"ci'}}]}),
                     event({"tool_calls": [{"index": 0, "function": {"arguments": 'ty":"Tokyo"}'}}]}, "tool_calls"),
                     {"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 7}})
        def handler(request):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(request.headers["authorization"], "Bearer secret")
            self.assertTrue(json.loads(request.content)["stream"])
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=chunks)
        events = [e async for e in stream_chat(config(), {"messages": [], "tools": TOOLS}, params(),
                                              "r1", transport=httpx.MockTransport(handler))]
        self.assertEqual([e.text for e in events], ["hello.", "hello."])
        self.assertEqual(events[-1].finish, "tool_calls")
        self.assertEqual(json.loads(events[-1].calls[0]["arguments"]), {"city": "Tokyo"})
        self.assertEqual(events[-1].usage, {"prompt_tokens": 12, "completion_tokens": 7})

    async def test_http_error_and_truncation(self):
        for status, body in ((401, "private provider body"), (200, sse(event({"content": "incomplete"})))):
            transport = httpx.MockTransport(lambda req: httpx.Response(status,
                headers={"content-type": "text/event-stream"}, text=body))
            with self.assertRaises(RemoteLLMError) as caught:
                async for _ in stream_chat(config(), {"messages": []}, params(), "r", transport=transport):
                    pass
            self.assertNotIn("private", str(caught.exception))
            self.assertNotIn("secret", str(caught.exception))

    def test_undeclared_tool(self):
        d = StreamDecoder("r", TOOLS)
        d.feed(event({"tool_calls": [{"index": 0, "function": {"name": "unknown", "arguments": "{}"}}]}, "tool_calls"))
        with self.assertRaises(RemoteLLMError):
            d.terminal()

    async def test_cancel(self):
        class Slow(httpx.AsyncByteStream):
            closed = False
            async def __aiter__(self):
                yield b'data: {"choices":[{"delta":{"content":"a"},"finish_reason":null}]}\n\n'
                await asyncio.Event().wait()
            async def aclose(self):
                self.closed = True
        slow = Slow()
        transport = httpx.MockTransport(lambda req: httpx.Response(200,
            headers={"content-type": "text/event-stream"}, stream=slow))
        started = asyncio.Event()
        async def consume():
            async for _ in stream_chat(config(), {"messages": []}, params(), "r", transport=transport):
                started.set()
        task = asyncio.create_task(consume())
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(slow.closed)


if __name__ == "__main__":
    unittest.main()
