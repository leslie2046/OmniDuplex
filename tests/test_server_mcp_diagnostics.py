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
