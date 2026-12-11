import unittest
import httpx
from server import apply_juhe_token


class JuheTokenTests(unittest.TestCase):
    def test_exact_alias(self):
        url = httpx.URL("https://mcp.juhe.cn/mcp")
        self.assertEqual(apply_juhe_token(url, "juhe", "test-token").params["token"], "test-token")
        self.assertEqual(apply_juhe_token(url, "other", "test-token"), url)
        self.assertEqual(apply_juhe_token(url, None, "test-token"), url)
        self.assertEqual(apply_juhe_token(url, "juhe", ""), url)

    def test_no_override_or_other_endpoint(self):
        for value in ("https://mcp.juhe.cn/mcp?token=explicit", "https://mcp.juhe.cn/other",
                      "https://example.com/mcp", "https://mcp.juhe.cn:8443/mcp"):
            url = httpx.URL(value)
            self.assertEqual(apply_juhe_token(url, "juhe", "test-token"), url)
