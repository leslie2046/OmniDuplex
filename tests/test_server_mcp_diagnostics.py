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
