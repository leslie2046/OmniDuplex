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
