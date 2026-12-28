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
    def test_seed_protocol_summary(self):
        fields = dict(omniduplex_event="provider.request.finished", omniduplex_provider="volcengine_seed3",
                      omniduplex_text_chunks="2", omniduplex_end_command="flush", omniduplex_terminal="error",
                      omniduplex_end_sent_ms="0", omniduplex_terminal_ms="-5", omniduplex_end_state_at_terminal="PRIVATE")
        safe = query.selected_fields(fields, None, trusted_event=True)
        self.assertEqual(safe["omniduplex_end_sent_ms"], 0)
        self.assertEqual(safe["omniduplex_terminal"], "error")
        self.assertNotIn("omniduplex_terminal_ms", safe)
        self.assertNotIn("PRIVATE", str(safe))
        self.assertNotIn("omniduplex_end_command", query.selected_fields(fields, None))

    def test_tts_timing_allowlisted_only(self):
        fields = dict(service_name="omniduplex-tts-api",
                      omniduplex_event="provider.request.timing.finished",
                      omniduplex_request_ref="provider_"+"a"*16,
                      omniduplex_tts_accepted_ms="0", omniduplex_tts_first_pcm_ms="99",
                      omniduplex_tts_provider_ready_ms="-1", omniduplex_tts_private="PRIVATE",
                      omniduplex_tts_resolver_body_bytes="40000", omniduplex_tts_resolver_headers_ms="61")
        safe = query.selected_fields(fields, None, trusted_event=True)
        self.assertEqual(safe["omniduplex_tts_accepted_ms"], 0)
        self.assertEqual(safe["omniduplex_tts_first_pcm_ms"], 99)
        self.assertEqual(safe["omniduplex_tts_resolver_body_bytes"], 40000)
        self.assertEqual(safe["omniduplex_tts_resolver_headers_ms"], 61)
        self.assertNotIn("omniduplex_tts_provider_ready_ms", safe)
        self.assertNotIn("PRIVATE", str(safe))
        self.assertNotIn("omniduplex_tts_first_pcm_ms", query.selected_fields(fields, None))

    def test_llm_timing_allowlisted_only(self):
        fields=dict(service_name="omniduplex-llm-api",omniduplex_event="llm.request.timing.finished",
                    omniduplex_llm_first_text_ms="25",omniduplex_llm_tcp_start_ms="-1",
                    omniduplex_llm_head_task_start_ms="0",omniduplex_llm_head_terminal_dequeued_ms="50",
                    omniduplex_llm_private="PRIVATE",omniduplex_request_ref="native_"+"a"*16)
        safe=query.selected_fields(fields,None,trusted_event=True)
        self.assertEqual(safe["omniduplex_llm_first_text_ms"],25)
        self.assertEqual(safe["omniduplex_llm_head_task_start_ms"],0)
        self.assertEqual(safe["omniduplex_llm_head_terminal_dequeued_ms"],50)
        self.assertEqual(safe["omniduplex_request_ref"],"native_"+"a"*16)
        self.assertNotIn("omniduplex_llm_tcp_start_ms",safe)
        self.assertNotIn("PRIVATE",str(safe))
        self.assertNotIn("omniduplex_llm_first_text_ms",query.selected_fields(fields,None))
        fields["service_name"]="omniduplex-tts-api"
        self.assertNotIn("omniduplex_llm_first_text_ms",query.selected_fields(fields,None,trusted_event=True))

    def test_resolver_timing_allowlisted_only(self):
        fields = dict(service_name="omniduplex-asr-api",
                      omniduplex_event="provider.resolver.timing.finished",
                      omniduplex_resolver_cache_wait_end_ms="2",
                      omniduplex_resolver_body_bytes="0",
                      omniduplex_resolver_server_lookup_ms="8",
                      omniduplex_resolver_server_handler_ms="-1",
                      omniduplex_resolver_private="PRIVATE")
        safe = query.selected_fields(fields, None, trusted_event=True)
        self.assertEqual(safe["omniduplex_resolver_cache_wait_end_ms"], 2)
        self.assertEqual(safe["omniduplex_resolver_body_bytes"], 0)
        self.assertEqual(safe["omniduplex_resolver_server_lookup_ms"], 8)
        self.assertNotIn("omniduplex_resolver_server_handler_ms", safe)
        self.assertNotIn("PRIVATE", str(safe))
        self.assertNotIn("omniduplex_resolver_body_bytes", query.selected_fields(fields,None))
        fields["service_name"] = "omniduplex-tts-api"
        self.assertNotIn("omniduplex_resolver_body_bytes", query.selected_fields(fields,None,trusted_event=True))

    def setUp(self):
        self.seen = []
        self.status = 200
        self.oversize = False
        self.extra = False
        self.rich = False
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
                if fixture.rich:
                    def entry(event, **attrs):
                        return [ts, query.EVENTS[event], {"omniduplex_event": event, **attrs}]
                    data["data"]["result"][0]["values"] += [
                        entry("provider.connection.reused", omniduplex_provider="volcengine_seed3",
                              omniduplex_model="doubao-seed-tts-3.0", omniduplex_transport="websocket",
                              omniduplex_request_ref="provider_1234567890abcdef", omniduplex_reused="true",
                              omniduplex_connection_id="a1234567-1234-aaaa-bbbb-1234567890ab"),
                        entry("provider.error", omniduplex_provider="volcengine_seed3", omniduplex_phase="await_final",
                              omniduplex_http_status="503", omniduplex_error_code="internal_error",
                              omniduplex_message="Synthesis service unavailable", omniduplex_error_type="TTSError",
                              omniduplex_provider_request_id="20261226123456789ABCDEF012345678",
                              omniduplex_connection_id="a1234567-1234-aaaa-bbbb-1234567890ab"),
                        entry("provider.result", omniduplex_result_kind="partial", omniduplex_text="你好，世界。"),
                        entry("provider.result", omniduplex_result_kind="final", omniduplex_text="可见答复\n下一行", omniduplex_truncated="true"),
                        entry("provider.result", omniduplex_result_kind="audio_first", omniduplex_audio_bytes="320",
                              omniduplex_text="BAD_AUDIO_TEXT"),
                        entry("provider.result", omniduplex_result_kind="audio_progress", omniduplex_audio_bytes="640", omniduplex_text="BAD_PROGRESS_TEXT"),
                        entry("provider.result", omniduplex_result_kind="tool_calls", omniduplex_text="BAD_TOOL_CONTENT"),
                        entry("provider.result", omniduplex_result_kind="final", omniduplex_text="data:audio/wav;base64,AAAA"),
                        entry("provider.result", omniduplex_result_kind="final", omniduplex_text="A"*48),
                        entry("provider.result", omniduplex_result_kind="final", omniduplex_text="password=HIDDEN_PASSWORD"),
                        entry("provider.result", omniduplex_result_kind="final", omniduplex_text="prefix TEST_QUERY_KEY suffix"),
                        entry("provider.result", omniduplex_result_kind="final", omniduplex_text="长"*2049),
                        entry("provider.error", omniduplex_message="Bearer HIDDEN_TOKEN", omniduplex_provider="bad\nprovider",
                              omniduplex_provider_request_id="sk-HIDDEN_SECRET", omniduplex_connection_id="not-a-valid-uuid"),
                        entry("provider.error", omniduplex_provider_request_id="TEST_QUERY_KEY"),
                        entry("stage.error", omniduplex_message="GPU initialization failed", omniduplex_stage="asr",
                              omniduplex_error_type="RuntimeError", omniduplex_text="BAD_STAGE_TEXT"),
                        [ts, "unknown raw body", {"omniduplex_event":"provider.result", "omniduplex_result_kind":"final",
                                                  "omniduplex_text":"BAD_BODY_CONTENT"}],
                    ]
                    # Native only emits visible ASR/LLM text, never TTS text.
                    values = data["data"]["result"][0]["values"]
                    def visible(row):
                        return (row[2].get("omniduplex_event") == "provider.result"
                                and row[2].get("omniduplex_result_kind") in ("partial", "final"))
                    data["data"]["result"][0]["values"] = [row for row in values if not visible(row)]
                    data["data"]["result"].append({
                        "stream": {"service_name":"omniduplex-asr-api", "severity_text":"INFO", "omniduplex_component":"asr"},
                        "values": [row for row in values if visible(row)]})
                    data["data"]["result"][0]["values"].append(
                        entry("provider.result", omniduplex_result_kind="partial", omniduplex_text="BAD_TTS_TEXT"))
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

    def test_richer_fields_and_content_opt_in(self):
        self.rich = True
        r = self.cli("--request-ref", "provider_1234567890abcdef", "--error-code", "internal_error",
                     "--provider-request-id", "20261226123456789ABCDEF012345678",
                     "--connection-id", "a1234567-1234-aaaa-bbbb-1234567890ab",
                     OD_LOKI_QUERY_AUTHORIZATION="Bearer TEST_QUERY_KEY")
        self.assertEqual(r.returncode, 0, r.stderr)
        params = parse_qs(urlsplit(self.seen[-1][0]).query)
        self.assertIn('omniduplex_request_ref="provider_1234567890abcdef"', params["query"][0])
        self.assertIn('omniduplex_error_code="internal_error"', params["query"][0])
        self.assertIn('omniduplex_provider_request_id="20261226123456789ABCDEF012345678"', params["query"][0])
        self.assertIn('omniduplex_connection_id="a1234567-1234-aaaa-bbbb-1234567890ab"', params["query"][0])
        rows = json.loads(r.stdout)["rows"]
        reuse = next(row for row in rows if row.get("omniduplex_event") == "provider.connection.reused")
        self.assertIs(reuse["omniduplex_reused"], True)
        self.assertEqual(reuse["omniduplex_model"], "doubao-seed-tts-3.0")
        err = next(row for row in rows if row.get("omniduplex_error_code") == "internal_error")
        self.assertEqual(err["omniduplex_http_status"], 503)
        self.assertEqual(err["omniduplex_message"], "Synthesis service unavailable")
        self.assertEqual(err["omniduplex_error_type"], "TTSError")
        self.assertEqual(err["omniduplex_provider_request_id"], "20261226123456789ABCDEF012345678")
        self.assertEqual(reuse["omniduplex_connection_id"], err["omniduplex_connection_id"])
        self.assertNotIn("你好，世界", r.stdout)
        self.assertNotIn("可见答复", r.stdout)
        r = self.cli("--include-content", OD_LOKI_QUERY_AUTHORIZATION="Bearer TEST_QUERY_KEY")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = json.loads(r.stdout)["rows"]
        self.assertIn("你好，世界。", [row.get("omniduplex_text") for row in rows])
        self.assertIn("可见答复\n下一行", [row.get("omniduplex_text") for row in rows])
        audio = next(row for row in rows if row.get("omniduplex_result_kind") == "audio_first")
        self.assertEqual(audio["omniduplex_audio_bytes"], 320)
        self.assertNotIn("omniduplex_text", audio)
        progress = next(row for row in rows if row.get("omniduplex_result_kind") == "audio_progress")
        self.assertEqual(progress["omniduplex_audio_bytes"], 640)
        self.assertNotIn("omniduplex_text", progress)
        for forbidden in ("BAD_AUDIO_TEXT", "BAD_PROGRESS_TEXT", "BAD_TOOL_CONTENT", "BAD_STAGE_TEXT", "BAD_BODY_CONTENT", "BAD_TTS_TEXT",
                          "HIDDEN_PASSWORD", "HIDDEN_TOKEN", "HIDDEN_SECRET", "not-a-valid-uuid", "TEST_QUERY_KEY", "data:audio", "A"*48, "长"*2049):
            self.assertNotIn(forbidden, r.stdout + r.stderr)
        self.assertEqual(len(self.seen), 2)

    def test_synthetic_reference_only(self):
        for ref in ("raw-session-id", "provider_abc", 'native_" | json'):
            with self.subTest(ref=ref):
                self.assertNotEqual(self.cli("--request-ref", ref).returncode, 0)
        for flag, value in (("--provider-request-id", "sk-EXAMPLESECRET"),
                            ("--provider-request-id", 'unsafe" | json'),
                            ("--connection-id", "not-a-uuid")):
            self.assertNotEqual(self.cli(flag, value).returncode, 0)
        self.assertEqual(self.seen, [])

    def test_size_and_row_limit(self):
        self.oversize = True
        self.assertIn("exceeds 1 MiB", self.cli().stderr)
        self.oversize = False
        self.extra = True
        self.assertIn("more rows", self.cli("--limit", "2").stderr)


if __name__ == "__main__":
    unittest.main()
