import unittest
from omniduplex_native.server_mcp import error_summary

class McpDiagnosticsTest(unittest.TestCase):
    def test_nested_error_without_credentials(self):
        import httpx
        request = httpx.Request("POST", "https://example.com/mcp?token=SECRET")
        response = httpx.Response(401, request=request)
        err = httpx.HTTPStatusError("SECRET", request=request, response=response)
        result = error_summary(ExceptionGroup("SECRET", [err, TimeoutError("SECRET")]))
        self.assertIn("HTTP 401", result)
        self.assertIn("TimeoutError", result)
        self.assertNotIn("SECRET", result)

    def test_httpx2_status_without_credentials(self):
        try:
            import httpx2
        except ImportError:
            self.skipTest("httpx2 not installed")
        request = httpx2.Request("POST", "https://example.com/mcp?token=SECRET")
        response = httpx2.Response(401, request=request)
        error = httpx2.HTTPStatusError("SECRET", request=request, response=response)
        result = error_summary(ExceptionGroup("SECRET", [error]))
        self.assertIn("HTTP 401", result)
        self.assertNotIn("SECRET", result)


class McpTransportTest(unittest.IsolatedAsyncioTestCase):
    async def test_client_matches_installed_sdk(self):
        from omniduplex_native.server_mcp import safe_client, sdk_http_module
        http = sdk_http_module()
        async with safe_client(timeout=http.Timeout(3)) as client:
            self.assertIsInstance(client, http.AsyncClient)

    def test_annotation_selects_http_family(self):
        from unittest.mock import patch
        from omniduplex_native.server_mcp import sdk_http_module
        from inspect import Signature, Parameter
        for module in ("httpx", "httpx2"):
            signature = Signature([Parameter("http_client", Parameter.KEYWORD_ONLY,
                                             annotation=module + ".AsyncClient | None")])
            with patch("inspect.signature", return_value=signature), patch(
                "importlib.import_module", return_value=module
            ) as load:
                self.assertEqual(sdk_http_module(), module)
                load.assert_called_once_with(module)


class McpRpcTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_accepts_v1_and_v2_transport_streams(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from omniduplex_native.server_mcp import rpc, sdk_http_module

        http = sdk_http_module()
        for stream_count in (2, 3):
            with self.subTest(stream_count=stream_count):
                reader, writer = object(), object()
                streams = (reader, writer) if stream_count == 2 else (reader, writer, lambda: None)
                session = SimpleNamespace(
                    initialize=AsyncMock(),
                    list_tools=AsyncMock(return_value=SimpleNamespace(tools=["weather"], nextCursor=None)),
                    call_tool=AsyncMock(return_value="ok"),
                )

                @asynccontextmanager
                async def transport(url, *, http_client=None):
                    self.assertIsNone(http_client)
                    yield streams

                @asynccontextmanager
                async def client_session(r, w):
                    self.assertIs(r, reader)
                    self.assertIs(w, writer)
                    yield session

                cfg = {"url": "https://example.com/mcp", "headers": {}, "timeout": 3, "label": "test"}
                with patch("mcp.client.streamable_http.streamable_http_client", transport), patch(
                    "mcp.ClientSession", client_session
                ), patch("omniduplex_native.server_mcp.sdk_http_module", return_value=http):
                    self.assertEqual(await rpc(cfg, "list"), ["weather"])
                    self.assertEqual(await rpc(cfg, "call", "weather", {}), "ok")
                self.assertEqual(session.initialize.await_count, 2)

    async def test_custom_headers_keep_custom_http_client(self):
        from contextlib import asynccontextmanager
        from unittest.mock import patch
        from omniduplex_native.server_mcp import mcp_transport, sdk_http_module
        http = sdk_http_module()
        @asynccontextmanager
        async def transport(url, *, http_client):
            self.assertIsInstance(http_client, http.AsyncClient)
            self.assertEqual(http_client.headers["Authorization"], "Bearer example")
            yield (object(), object())
        with patch("mcp.client.streamable_http.streamable_http_client", transport), patch(
            "omniduplex_native.server_mcp.sdk_http_module", return_value=http
        ):
            async with mcp_transport({"url":"https://example.com/mcp","headers":{"Authorization":"Bearer example"},"timeout":3}) as streams:
                self.assertEqual(len(streams), 2)


class McpToolRegistrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_registration_accepts_both_sdk_field_styles(self):
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from omniduplex_native.server_mcp import register
        schema = {"type": "object", "properties": {"city": {"type": "string"}},
                  "required": ["city"]}
        for field in ("inputSchema", "input_schema"):
            with self.subTest(field=field):
                remote = SimpleNamespace(name="get_weather", description="weather", **{field: schema})
                payload = {"tools": [
                    {"type": "function", "name": "local", "parameters": {"type": "object"}},
                    {"type": "mcp", "server_label": "juhe",
                     "server_url": "https://example.com/mcp?token=example"}
                ]}
                with patch("omniduplex_native.server_mcp.rpc", new=AsyncMock(return_value=[remote])):
                    normalized, coordinator = await register(payload)
                self.assertEqual(normalized["tools"][0], payload["tools"][0])
                self.assertEqual(normalized["tools"][1], {
                    "type": "function", "name": "juhe__get_weather",
                    "description": "weather", "parameters": schema})
                self.assertIn("juhe__get_weather", coordinator.routes)
                await coordinator.close()

    def test_missing_schema_rejected(self):
        from types import SimpleNamespace
        from omniduplex_native.server_mcp import tool_input_schema
        with self.assertRaisesRegex(ValueError, "invalid input schema"):
            tool_input_schema(SimpleNamespace(name="invalid"))

    def test_installed_sdk_tool_and_result_models(self):
        from mcp.types import Tool, CallToolResult
        from omniduplex_native.server_mcp import tool_input_schema
        schema = {"type": "object", "properties": {}}
        tool = Tool.model_validate({"name": "test", "inputSchema": schema})
        self.assertEqual(tool_input_schema(tool), schema)
        result = CallToolResult.model_validate({"content": [{"type": "text", "text": "ok"}], "isError": False})
        import json
        self.assertEqual(json.loads(result.model_dump_json(by_alias=True, exclude_none=True))["content"][0]["text"], "ok")


class McpCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_mixed_tools_wait_for_both_results_and_playback(self):
        import base64
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from omniduplex_native.server_mcp import Coordinator
        cfg = {"label":"test","timeout":3}
        c = Coordinator({"test__echo":(cfg,"echo")})
        handle = SimpleNamespace(closed=False, submit=AsyncMock())
        envelope = SimpleNamespace(translate=lambda event:event)
        def event(kind, **kw):
            c.observe({"type":kind, **kw},handle,envelope)
        result = SimpleNamespace(model_dump_json=lambda **kw:'{"content":[{"type":"text","text":"ok"}]}')
        with patch("omniduplex_native.server_mcp.rpc",new=AsyncMock(return_value=result)) as rpc:
            event("response.created",response={"id":"r"})
            event("response.output_audio.delta",response_id="r",delta=base64.b64encode(bytes(4800)).decode())
            event("response.output_item.added",response_id="r",item={"type":"function_call","call_id":"a","name":"test__echo","arguments":""})
            event("response.function_call_arguments.delta",response_id="r",call_id="a",delta='{"value":1}')
            event("response.function_call_arguments.done",response_id="r",call_id="a")
            event("response.output_item.done",response_id="r",item={"type":"function_call","call_id":"b","name":"local","arguments":"{}"})
            event("input_audio_buffer.speech_started")
            await c.tasks["a"]
            rpc.assert_awaited_once_with(cfg,"call","echo",{"value":1})
            self.assertEqual(handle.submit.await_count,1)
            self.assertEqual(handle.submit.call_args.args[0]["item"]["call_id"],"a")
            event("response.done",response={"id":"r","status":"completed"})
            for call in ("a","b"):
                event("conversation.item.added",item={"type":"function_call_output","call_id":call})
            self.assertIsNone(c.follow)
            c.input({"type":"playback.ack","response_id":"r","played_ms":100},handle,envelope)
            c.maybe_follow(handle,envelope)
            await c.follow
            c.maybe_follow(handle,envelope)
            self.assertEqual(handle.submit.await_count,2)
            self.assertEqual(handle.submit.call_args.args[0]["type"],"response.create")
            await c.close()

    async def test_cancel_prevents_late_output(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, patch
        from omniduplex_native.server_mcp import Coordinator
        c = Coordinator({"test__echo":({},"echo")})
        handle = SimpleNamespace(closed=False,submit=AsyncMock())
        envelope = SimpleNamespace(translate=lambda event:event)
        started = asyncio.Event()
        async def delayed(*args):
            started.set()
            await asyncio.sleep(60)
        with patch("omniduplex_native.server_mcp.rpc",new=delayed):
            c.observe({"type":"response.created","response":{"id":"r"}},handle,envelope)
            c.observe({"type":"response.output_item.done","response_id":"r","item":{"type":"function_call","name":"test__echo","call_id":"a","arguments":"{}"}},handle,envelope)
            await started.wait()
            task=c.tasks["a"]
            c.input({"type":"response.cancel"},handle,envelope)
            await asyncio.gather(task,return_exceptions=True)
            handle.submit.assert_not_awaited()
            await c.close()
