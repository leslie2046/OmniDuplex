import json
import unittest
import httpx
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

    def test_config(self):
        with self.assertRaises(ValueError):
            ApiLLMConfig("http://user:secret@router/v1", "model")
        self.assertNotIn("secret", repr(ApiLLMConfig("http://router/v1", "model", "secret")))
