import asyncio
import unittest
from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMOutput, ApiLLMError
from omniduplex_native.api_stage_client import ApiStageClient


class ApiStageClientTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self, stream):
        client = ApiStageClient(ApiLLMConfig("http://router/v1", "model"), stream=stream)
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_interleaved_requests(self):
        async def stream(config, messages, **kwargs):
            yield ApiLLMOutput(messages[0])
            await asyncio.sleep(0)
            yield ApiLLMOutput(messages[0], finish_reason="stop")
        client = self.make_client(stream)
        await client.add_request_async("a", ["first"])
        await client.add_request_async("b", ["second"])
        events = [await asyncio.wait_for(client.get_output_async(), 1) for _ in range(4)]
        self.assertEqual({e.request_id for e in events}, {"a", "b"})
        self.assertEqual(sum(e.output.finish_reason == "stop" for e in events), 2)

    async def test_cancel_fences_queued_output_and_reuse(self):
        started = asyncio.Event()
        closed = asyncio.Event()
        async def stream(config, messages, **kwargs):
            try:
                yield ApiLLMOutput(messages[0])
                started.set()
                if messages[0] == "old":
                    await asyncio.Event().wait()
                yield ApiLLMOutput(messages[0], finish_reason="stop")
            finally:
                closed.set()
        client = self.make_client(stream)
        await client.add_request_async("a", ["old"])
        await asyncio.wait_for(started.wait(), 1)
        await client.abort_requests_async(["a"])
        self.assertTrue(closed.is_set())
        await client.add_request_async("a", ["new"])
        event = await asyncio.wait_for(client.get_output_async(), 1)
        self.assertEqual(event.output.text, "new")
        self.assertEqual((await asyncio.wait_for(client.get_output_async(), 1)).output.finish_reason, "stop")

    async def test_error(self):
        async def stream(config, messages, **kwargs):
            raise ApiLLMError("Remote LLM HTTP 503")
            yield
        client = self.make_client(stream)
        await client.add_request_async("a", [])
        self.assertEqual((await asyncio.wait_for(client.get_output_async(), 1)).error, "Remote LLM HTTP 503")
