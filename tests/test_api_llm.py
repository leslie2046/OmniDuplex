import asyncio
from contextlib import aclosing
import json
import unittest
import httpx
from unittest.mock import patch
from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMError, chat_messages, stream_chat


class ApiLLMTests(unittest.IsolatedAsyncioTestCase):
    async def collect(self, events, *, tools=(), status=200):
        config = ApiLLMConfig("http://router:8099/v1", "remote-model", "secret")
        def handler(request):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            self.assertEqual(request.headers["Authorization"], "Bearer secret")
            self.assertEqual(json.loads(request.content)["model"], "remote-model")
            return httpx.Response(status, text="".join(
                "data: " + json.dumps(e) + "\n\n" for e in events) + "data: [DONE]\n\n")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return [o async for o in stream_chat(config, chat_messages("system", [
                {"role": "user", "content": "hello"}]), tools=tools, client=client)]

    async def test_text_and_usage(self):
        result = await self.collect([
            {"choices": [{"delta": {"reasoning_content": "hidden", "content": "Hello"}}]},
            {"choices": [{"delta": {"content": " world"}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"prompt_tokens": 8, "completion_tokens": 2}}])
        self.assertEqual([o.text for o in result], ["Hello", "Hello world", "Hello world"])
        self.assertEqual(result[-1].completion_tokens, 2)
        self.assertEqual(result[-1].finish_reason, "stop")

    async def test_fragmented_tool_call(self):
        tools = [{"type": "function", "function": {"name": "weather"}}]
        result = await self.collect([
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call_1",
                "function": {"name": "weather", "arguments": '{"city":'}}]}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0,
                "function": {"arguments": '"Tokyo"}'}}]}, "finish_reason": "tool_calls"}]}],
            tools=tools)
        self.assertEqual(len(result), 1)
        self.assertEqual(json.loads(result[0].tool_calls[0]["arguments"]), {"city": "Tokyo"})
        batch = [{**result[0].tool_calls[0], "call_id": "call_1", "output": "sunny"}]
        messages = chat_messages("system", [{"role": "user", "content": "weather"}], [batch])
        self.assertEqual(messages[-1]["tool_call_id"], messages[-2]["tool_calls"][0]["id"])

    async def test_truncated_stream_and_http_error(self):
        with self.assertRaises(ApiLLMError):
            await self.collect([{"choices": [{"delta": {"content": "partial"}}]}])
        with self.assertRaisesRegex(ApiLLMError, "HTTP 401"):
            await self.collect([], status=401)

    async def test_tool_continuation_replays_provider_id_text_and_metadata(self):
        tools = [{"type": "function", "function": {"name": "current_datetime"}}]
        signature = {"google": {"thought_signature": "opaque"}}
        original = [{"role": "user", "content": "What time is it?"}]

        def handler(request):
            messages = json.loads(request.content)["messages"]
            if messages[-1]["role"] == "tool":
                assistant = messages[-2]
                call = assistant["tool_calls"][0]
                if assistant.get("reasoning_content") != "private thought":
                    return httpx.Response(400, json={"error": {"message": "reasoning_content required; private provider detail"}})
                self.assertEqual(assistant["content"], "Let me check.")
                self.assertEqual(messages[-3]["role"], "user")
                self.assertEqual(call["id"], "provider-original")
                self.assertEqual(call["extra_content"], signature)
                self.assertEqual(messages[-1]["tool_call_id"], "provider-original")
                self.assertEqual(messages[-1]["content"], "12:34")
                events = [{"choices": [{"delta": {"content": "It is 12:34."}, "finish_reason": "stop"}]}]
            else:
                events = [
                    {"choices": [{"delta": {"reasoning_content": "private ", "content": "Let me check."}}]},
                    {"choices": [{"delta": {"reasoning_content": "thought", "tool_calls": [
                        {"index": 0, "id": "provider-original", "extra_content": signature,
                         "function": {"name": "current_datetime", "arguments": "{}"}}]},
                        "finish_reason": "tool_calls"}]},
                ]
            return httpx.Response(200, text="".join("data: " + json.dumps(event) + "\n\n" for event in events))

        config = ApiLLMConfig("http://router/v1", "model")
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            first = [o async for o in stream_chat(config, original, tools=tools, client=client)]
            self.assertIsNone(first[0].reasoning_content)
            final = first[-1]
            call = final.tool_calls[0]
            batch = [{"call_id": "native-id", "name": call["name"], "arguments": call["arguments"],
                      "output": "12:34",
                      "api_context": {"id": call["id"], "extra_content": call["extra_content"],
                                      "assistant": {"content": final.text, "reasoning_content": final.reasoning_content}}}]
            broken = chat_messages("system", original, [[{**batch[0], "api_context": {}}]])
            with self.assertRaisesRegex(ApiLLMError, r"^Remote LLM HTTP 400 \(reasoning_content\)$"):
                _ = [o async for o in stream_chat(config, broken, tools=tools, client=client)]
            spoken_history = [*original, {"role": "assistant", "content": "Let me check."}]
            resumed = chat_messages("system", spoken_history, [batch])
            answer = [o async for o in stream_chat(config, resumed, tools=tools, client=client)]
            self.assertEqual(answer[-1].text, "It is 12:34.")

    async def test_stream_limits_and_malformed_events(self):
        for body in (b"data: " + b"x" * 2048,
                     (b"data: " + b"x" * 700 + b"\n") * 2 + b"\n",
                     b"data: []\n\n", b"data: \xff\n\n"):
            config = ApiLLMConfig("http://router/v1", "model")
            async with httpx.AsyncClient(transport=httpx.MockTransport(
                    lambda _: httpx.Response(200, content=body))) as client:
                with patch("omniduplex_native.api_llm.MAX_SSE_EVENT_BYTES", 1024):
                    with self.assertRaises(ApiLLMError):
                        _ = [o async for o in stream_chat(config, [
                            {"role": "user", "content": "hello"}], client=client)]

    async def test_small_delta_immediate_and_stream_close_on_cancel(self):
        released = asyncio.Event()
        waiting = asyncio.Event()

        class SlowStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                event = {"choices": [{"delta": {"content": "first"}}]}
                yield ("data: " + json.dumps(event) + "\n\n").encode()
                waiting.set()
                await asyncio.Event().wait()

            async def aclose(self):
                released.set()

        config = ApiLLMConfig("http://router/v1", "model")
        async with httpx.AsyncClient(transport=httpx.MockTransport(
                lambda _: httpx.Response(200, stream=SlowStream()))) as client:
            first_seen = asyncio.Event()

            async def consume():
                async with aclosing(stream_chat(config, [
                        {"role": "user", "content": "hello"}], client=client)) as stream:
                    first = await anext(stream)
                    self.assertEqual(first.text, "first")
                    self.assertIsNone(first.finish_reason)
                    first_seen.set()
                    await anext(stream)

            task = asyncio.create_task(consume())
            try:
                await asyncio.wait_for(first_seen.wait(), 1)
                await asyncio.wait_for(waiting.wait(), 1)
            finally:
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertTrue(released.is_set())
            self.assertFalse(client.is_closed)

    def test_config(self):
        with self.assertRaises(ValueError):
            ApiLLMConfig("http://user:secret@router/v1", "model")
        self.assertNotIn("secret", repr(ApiLLMConfig("http://router/v1", "model", "secret")))
