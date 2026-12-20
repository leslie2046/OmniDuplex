import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx
import uvicorn
from unittest.mock import AsyncMock, Mock, patch
from omniduplex_native.api_llm import ApiLLMConfig, ApiLLMOutput, ApiLLMError
from omniduplex_native.api_managed_routes import ManagedResolver, PATH
from omniduplex_native.api_stage_client import ApiStageClient
from omniduplex_native.api_worker import WorkerEndpoint, check_worker, create_app, stream_worker

DEFAULT_ROUTE = {"route": "odm_" + "a" * 60, "connection_ref": "model:one", "model_id": "model"}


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


    async def test_missing_terminal_releases_request_id(self):
        async def stream(config, messages, **kwargs):
            if messages:
                yield ApiLLMOutput(messages[0])
        client = self.make_client(stream)
        for messages in (["partial"], []):
            await client.add_request_async("a", messages)
            if messages:
                event = await asyncio.wait_for(client.get_output_async(), 1)
                self.assertEqual(event.output.text, "partial")
            event = await asyncio.wait_for(client.get_output_async(), 1)
            self.assertEqual(event.error, "Remote LLM stream ended without completion")
            self.assertNotIn("a", client._active)

    async def test_terminal_closes_stream_without_waiting_for_more_output(self):
        closed = asyncio.Event()

        async def stream(config, messages, **kwargs):
            try:
                yield ApiLLMOutput("done", finish_reason="stop")
                await asyncio.Event().wait()
            finally:
                closed.set()

        client = self.make_client(stream)
        await client.add_request_async("a", [])
        final = await asyncio.wait_for(client.get_output_async(), 1)
        self.assertEqual(final.output.finish_reason, "stop")
        await asyncio.wait_for(closed.wait(), 1)
        self.assertNotIn("a", client._tasks)
        self.assertNotIn("a", client._active)


class ApiWorkerTests(unittest.IsolatedAsyncioTestCase):
    def resolver(self):
        return Mock(select=AsyncMock(return_value=ApiLLMConfig("http://router/v1", "model")))

    async def test_worker_capacity_and_invalid_body_release(self):
        started, release = asyncio.Event(), asyncio.Event()

        async def provider(config, messages, **kwargs):
            started.set()
            await release.wait()
            yield ApiLLMOutput("done", finish_reason="stop")

        with patch("omniduplex_native.api_worker.MAX_CONCURRENT", 1), \
                patch("omniduplex_native.api_worker.MAX_REQUEST_BYTES", 1024):
            app = create_app(self.resolver(), provider)
        spec = {"messages": [{"role": "user", "content": "hello"}],
                "tools": [], "sampling": None, "route": DEFAULT_ROUTE}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="http://worker") as client:
            self.assertEqual((await client.post("/generate", json={})).status_code, 400)
            with patch("omniduplex_native.api_worker.MAX_REQUEST_BYTES", 64):
                self.assertEqual((await client.post("/generate", json=spec)).status_code, 413)
            first = asyncio.create_task(client.post("/generate", json=spec))
            try:
                await asyncio.wait_for(started.wait(), 2)
                self.assertEqual((await client.post("/generate", json=spec)).status_code, 503)
                self.assertEqual((await client.get("/health")).status_code, 204)
            finally:
                release.set()
                response = await asyncio.wait_for(first, 2)
            self.assertEqual(response.status_code, 200)
            self.assertEqual((await client.post("/generate", json=spec)).status_code, 200)


    async def start_worker(self, provider, resolver=None):
        directory = self.enterContext(TemporaryDirectory())
        socket = str(Path(directory) / "stage.sock")
        app = create_app(resolver or self.resolver(), provider)
        server = uvicorn.Server(uvicorn.Config(app, uds=socket, log_level="error"))
        task = asyncio.create_task(server.serve())

        async def stop():
            server.should_exit = True
            await asyncio.wait_for(task, 3)

        self.addAsyncCleanup(stop)
        async with asyncio.timeout(3):
            while not server.started:
                self.assertFalse(task.done(), "Worker stopped before listening")
                await asyncio.sleep(0.01)
        await asyncio.to_thread(check_worker, socket)
        client = ApiStageClient(WorkerEndpoint(socket, 2), stream=stream_worker)
        self.addAsyncCleanup(client.aclose)
        return client

    async def test_socket_preserves_stream_text_tool_calls_and_usage(self):
        call = {"id": "remote-call", "name": "weather", "arguments": "{}"}

        async def provider(config, messages, *, tools, sampling):
            self.assertEqual(messages, [{"role": "user", "content": "weather"}])
            self.assertEqual(tools[0]["function"]["name"], "weather")
            self.assertEqual(sampling, {"temperature": 0})
            yield ApiLLMOutput("查")
            yield ApiLLMOutput("查询", (call,), "tool_calls", 11, 5, "private continuation data")

        client = await self.start_worker(provider)
        await client.add_request_async("turn", [{"role": "user", "content": "weather"}],
                                       tools=[{"function": {"name": "weather"}}], sampling={"temperature": 0},
                                       route=DEFAULT_ROUTE)
        first = await asyncio.wait_for(client.get_output_async(), 2)
        final = await asyncio.wait_for(client.get_output_async(), 2)
        self.assertEqual(first.output, ApiLLMOutput("查"))
        self.assertEqual(final.output, ApiLLMOutput("查询", (call,), "tool_calls", 11, 5, "private continuation data"))

    async def test_cancelling_head_request_closes_worker_provider_stream(self):
        closed = asyncio.Event()

        async def provider(config, messages, **kwargs):
            try:
                yield ApiLLMOutput("partial")
                await asyncio.Event().wait()
            finally:
                closed.set()

        client = await self.start_worker(provider)
        await client.add_request_async("turn", [{"role": "user", "content": "hello"}], route=DEFAULT_ROUTE)
        await asyncio.wait_for(client.get_output_async(), 2)
        await client.abort_requests_async(["turn"])
        await asyncio.wait_for(closed.wait(), 2)

    async def test_worker_reports_upstream_http_error_to_head(self):
        async def provider(config, messages, **kwargs):
            raise ApiLLMError("Remote LLM HTTP 400")
            yield

        client = await self.start_worker(provider)
        with self.assertLogs("uvicorn.error", level="WARNING") as logs:
            await client.add_request_async("turn", [{"role": "tool", "content": "result"}], route=DEFAULT_ROUTE)
            event = await asyncio.wait_for(client.get_output_async(), 2)
        self.assertEqual(event.error, "Remote LLM HTTP 400")
        self.assertIn("last_role=tool", logs.output[0])
        self.assertNotIn("result", logs.output[0])


    async def test_shared_worker_interleaves_routes_and_rejects_mismatch(self):
        a = {"route": "odm_" + "a" * 60, "connection_ref": "model:one", "model_id": "model-a"}
        b = {"route": "odm_" + "b" * 60, "connection_ref": "model:two", "model_id": "model-b"}

        def lookup(request):
            descriptor = json.loads(request.content)
            if descriptor not in (a, b):
                return httpx.Response(409)
            suffix = descriptor["model_id"][-1]
            return httpx.Response(200, json={"descriptor": descriptor, "config": {
                "model": descriptor["model_id"], "base_url": f"http://router-{suffix}/v1",
                "api_key": f"{suffix}-secret", "provider": "vllm", "enable_thinking": None,
            }})

        resolver = ManagedResolver("https://console.internal" + PATH, "test_resolver_token_at_least_32_bytes",
                                   transport=httpx.MockTransport(lookup))
        calls = []
        async def provider(config, messages, **kwargs):
            calls.append((config.model, config.api_key, config.base_url))
            yield ApiLLMOutput(config.model)
            await asyncio.sleep(0)
            yield ApiLLMOutput(config.model, finish_reason="stop")
        client = await self.start_worker(provider, resolver)
        for rid, route in (("first",a),("second",b)):
            await client.add_request_async(rid,[{"role":"user","content":"hello"}],route=route)
        outputs = [await asyncio.wait_for(client.get_output_async(),2) for _ in range(4)]
        for output in outputs:
            self.assertEqual(output.output.text, "model-a" if output.request_id=="first" else "model-b")
        for rid, route, error in (
            ("missing", None, "Managed API route required"),
            ("mismatch", {**a, "model_id": "model-b"}, "Managed API model unavailable or stale"),
            ("unknown", {**a, "route": "odm_" + "c" * 60}, "Managed API model unavailable or stale"),
        ):
            await client.add_request_async(rid, [{"role": "user", "content": "hello"}], route=route)
            self.assertEqual((await asyncio.wait_for(client.get_output_async(), 2)).error, error)
        self.assertCountEqual(calls,[("model-a","a-secret","http://router-a/v1"),("model-b","b-secret","http://router-b/v1")])
