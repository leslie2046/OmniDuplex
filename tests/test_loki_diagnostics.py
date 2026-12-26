import importlib.util
from pathlib import Path
import json
import os
import subprocess
import sys
import threading
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

SCRIPT = Path(__file__).resolve().parents[1] / ".agents/skills/omniduplex-loki-diagnostics/scripts/query.py"
spec = importlib.util.spec_from_file_location("loki_query", SCRIPT)
query = importlib.util.module_from_spec(spec)
spec.loader.exec_module(query)


class QueryTests(unittest.TestCase):
    def setUp(self):
        self.seen = []
        self.status = 200
        self.oversize = False
        self.extra = False
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass
            def do_GET(self):
                fixture.seen.append((self.path, dict(self.headers)))
                params = parse_qs(urlsplit(self.path).query)
                ts = str(int(params["end"][0]) - 1)
                data = {"status": "success", "data": {"resultType": "streams", "result": [
                    {"stream": {"service_name": "omniduplex-tts-api",
                                "severity_text": "WARN", "secret": "UNSAFE_META"},
                     "values": [[ts, "Native request reached its terminal state",
                                  {"omniduplex_event": "request.finished", "omniduplex_outcome": "failed",
                                   "omniduplex_duration_ms": "73"}],
                                [ts, "SECRET_RAW_BODY", {"omniduplex_event": "unknown-secret"}]]}
                ]}}
                if fixture.extra:
                    data["data"]["result"][0]["values"] *= 3
                body = (b"x" * (query.MAX_BYTES + 1) if fixture.oversize else
                        json.dumps(data).encode() if fixture.status == 200 else b"SECRET_ERROR_BODY")
                self.send_response(fixture.status)
                if fixture.status == 302:
                    self.send_header("Location", "http://example.invalid/secret")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.worker.start()
        self.env = {"OD_LOKI_QUERY_URL": "http://127.0.0.1:%s" % self.server.server_port}

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.worker.join()

    def cli(self, *args, **env):
        return subprocess.run([sys.executable, str(SCRIPT), *args], env={**self.env, **env},
                              text=True, capture_output=True, timeout=15)

    def test_direct_and_safe_output(self):
        r = self.cli("--service", "tts-api", "--level", "WARN", "--event", "request.finished",
                     OD_LOKI_QUERY_AUTHORIZATION="Bearer DEMO_SECRET", OD_LOKI_QUERY_TENANT="test")
        self.assertEqual(r.returncode, 0, r.stderr)
        path, headers = self.seen[0]
        self.assertEqual(urlsplit(path).path, "/loki/api/v1/query_range")
        self.assertEqual(headers["Authorization"], "Bearer DEMO_SECRET")
        self.assertEqual(headers["X-Scope-OrgID"], "test")
        self.assertEqual(parse_qs(urlsplit(path).query)["query"][0],
                         '{service_name="omniduplex-tts-api"} | severity_text="WARN" | omniduplex_event="request.finished"')
        self.assertEqual(json.loads(r.stdout)["rows"][0]["omniduplex_duration_ms"], 73)
        for value in ("DEMO_SECRET", "UNSAFE_META", "SECRET_RAW_BODY", "unknown-secret"):
            self.assertNotIn(value, r.stdout + r.stderr)

    def test_grafana_proxy(self):
        r = self.cli(OD_LOKI_QUERY_GRAFANA_UID="test-loki",
                     OD_LOKI_QUERY_AUTHORIZATION="Bearer TEST_GRAFANA")
        self.assertEqual(r.returncode, 0, r.stderr)
        path, headers = self.seen[0]
        self.assertEqual(urlsplit(path).path, "/api/datasources/proxy/uid/test-loki/loki/api/v1/query_range")
        self.assertEqual(headers["Authorization"], "Bearer TEST_GRAFANA")
        self.assertNotIn("X-Scope-OrgID", headers)

    def test_errors_no_redirect_or_secret(self):
        for status in (302, 401, 403, 429, 503):
            self.status = status
            r = self.cli()
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("HTTP %d" % status, r.stderr)
            self.assertNotIn("SECRET_ERROR_BODY", r.stderr + r.stdout)
        self.assertEqual(len(self.seen), 5)

    def test_bounds_and_invalid_config(self):
        cases = [
            (("--minutes", "61"), {}), (("--limit", "501"), {}),
            (("--node", 'a" | json'), {}),
            (("--start", "2026-12-26T13:00:00"), {}),
            ((), {"OD_LOKI_QUERY_URL": "http://example.com"}),
            ((), {"OD_LOKI_QUERY_URL": "https://user:password@example.com"}),
            ((), {"OD_LOKI_QUERY_URL": "https://169.254.169.254"}),
            ((), {"OD_LOKI_QUERY_TENANT": "tenant1|tenant2"}),
            ((), {"OD_LOKI_QUERY_AUTHORIZATION": "Bearer secret\r\nx: y"}),
            ((), {"OD_LOKI_QUERY_GRAFANA_UID": "loki", "OD_LOKI_QUERY_AUTHORIZATION": "Bearer secret", "OD_LOKI_QUERY_TENANT": "test"}),
        ]
        for args, env in cases:
            with self.subTest(args=args):
                self.assertNotEqual(self.cli(*args, **env).returncode, 0)
        self.assertFalse(self.seen)

    @unittest.skipUnless(os.name == "posix", "POSIX owner-only config")
    def test_owner_authorized_config(self):
        with tempfile.TemporaryDirectory() as d:
            file = Path(d) / "credentials.json"
            file.write_text(json.dumps({**self.env, "OD_LOKI_QUERY_AUTHORIZATION": "Bearer PRIVATE_TOKEN"}))
            file.chmod(0o600)
            r = self.cli(OD_LOKI_QUERY_CONFIG=str(file), OD_LOKI_QUERY_URL="")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.seen[0][1]["Authorization"], "Bearer PRIVATE_TOKEN")
            self.assertNotIn("PRIVATE_TOKEN", r.stdout + r.stderr)
            self.assertNotEqual(self.cli(OD_LOKI_QUERY_CONFIG=str(file)).returncode, 0)
            file.chmod(0o644)
            self.assertNotEqual(self.cli(OD_LOKI_QUERY_CONFIG=str(file), OD_LOKI_QUERY_URL="").returncode, 0)
            file.chmod(0o600)
            link = Path(d) / "credentials-link.json"
            link.symlink_to(file)
            self.assertNotEqual(self.cli(OD_LOKI_QUERY_CONFIG=str(link), OD_LOKI_QUERY_URL="").returncode, 0)
            self.assertEqual(len(self.seen), 1)

    def test_size_and_row_limit(self):
        self.oversize = True
        self.assertIn("exceeds 1 MiB", self.cli().stderr)
        self.oversize = False
        self.extra = True
        self.assertIn("more rows", self.cli("--limit", "2").stderr)


if __name__ == "__main__":
    unittest.main()
