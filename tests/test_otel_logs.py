"""CPU-only safety and wire checks for opt-in native OTLP logs."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from omniduplex_native import otel_logs, telemetry
from omniduplex_native.api_request_metrics import RequestMetrics

SECRET = "synthetic-private-prompt-audio-header-tool-provider-body"

try:
    from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
except ImportError:
    ExportLogsServiceRequest = None


@unittest.skipIf(ExportLogsServiceRequest is None, "optional OpenTelemetry SDK not installed")
class LogsTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"OMNI_OTEL_LOGS_ENABLED": "1",
                                          "OMNI_OTEL_LOGS_ENDPOINT": otel_logs.DEFAULT_ENDPOINT})
        self.env.start()
        self.state = patch.object(otel_logs, "_sinks", {})
        self.state.start()

    def tearDown(self):
        for component in list(otel_logs._sinks):
            otel_logs.shutdown(component)
        self.state.stop()
        self.env.stop()

    def test_disabled_does_not_construct_exporter_even_if_tracing_enabled(self):
        with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "1", "OMNI_OTEL_LOGS_ENABLED": "0"}):
            with patch.object(otel_logs, "_make_exporter") as make:
                self.assertFalse(otel_logs.configure("aura"))
                otel_logs.emit("aura", "request.finished", outcome="failed")
                make.assert_not_called()

    def test_bad_endpoint_fails_open_without_sensitive_diagnostic(self):
        for endpoint in ("https://other.invalid/v1/logs", "http://localhost:4319/v1/logs",
                         "http://127.0.0.1:0/v1/metrics", f"http://user:{SECRET}@127.0.0.1:4319/v1/logs",
                         "http://127.0.0.1:4319/v1/logs?token=x"):
            with self.subTest(endpoint=endpoint):
                with patch.dict(os.environ, {"OMNI_OTEL_LOGS_ENDPOINT": endpoint}):
                    with self.assertLogs(otel_logs.__name__, "WARNING") as output:
                        self.assertFalse(otel_logs.configure("cascade"))
                self.assertNotIn(SECRET, str(output.output))

    def test_whitelist_transport_and_no_global_log_forwarding(self):
        captured = []
        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                captured.append((self.path, dict(self.headers),
                                 self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                endpoint = f"http://127.0.0.1:{server.server_port}/v1/logs"
                with patch.dict(os.environ, {"OMNI_OTEL_LOGS_ENDPOINT": endpoint,
                                             "OMNI_OTEL_ENABLED": "0",
                                             "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization={SECRET}",
                                             "OTEL_RESOURCE_ATTRIBUTES": f"secret={SECRET}",
                                             "OTEL_EXPORTER_OTLP_LOGS_HEADERS": f"Cookie={SECRET},X-Api-Key={SECRET}",
                                             "HTTP_PROXY": "http://127.0.0.1:1"}):
                    self.assertTrue(otel_logs.configure("cascade"))
                    self.assertTrue(otel_logs.configure("llm"))
                    otel_logs.emit("cascade", "runtime.started")
                    with self.assertLogs("uvicorn.error", "WARNING"):
                        logging.getLogger("uvicorn.error").warning("raw provider response: %s", SECRET)
                    otel_logs.emit("cascade", SECRET)
                    # A raw request identifier and provider error-like value must not leak.
                    telemetry.emit_request(SECRET, None, started_perf=time.perf_counter(),
                                           started_ns=time.time_ns(), roles={}, outcome=SECRET)
                    metrics = RequestMetrics("llm")
                    observation = metrics.begin()
                    observation.finish("rate_limited")
                    observation.finish("timeout")  # Terminal snapshots are idempotent.
                    otel_logs.emit("llm", "worker.capacity_rejected")
                    otel_logs.shutdown("cascade")
                    otel_logs.shutdown("llm")
            finally:
                server.shutdown()
                thread.join()
        records = []
        for path, headers, wire in captured:
            self.assertEqual(path, "/v1/logs")
            self.assertTrue({"authorization", "cookie", "x-api-key"}.isdisjoint(k.lower() for k in headers))
            self.assertNotIn(SECRET.encode(), wire)
            request = ExportLogsServiceRequest.FromString(wire)
            for resource in request.resource_logs:
                self.assertEqual({a.key for a in resource.resource.attributes},
                                 {"service.name", "omniduplex.component"})
                for scope in resource.scope_logs:
                    self.assertEqual(scope.scope.name, otel_logs.SCOPE)
                    for record in scope.log_records:
                        self.assertFalse(record.trace_id)
                        self.assertFalse(record.span_id)
                        records.append({a.key: a.value.string_value for a in record.attributes})
        self.assertEqual(len(records), 6)
        outcomes = [a["omniduplex.outcome"] for a in records if "omniduplex.outcome" in a]
        self.assertCountEqual(outcomes, ["failed", "rate_limited"])
        self.assertEqual(sum(a["omniduplex.event"] == "worker.capacity_rejected" for a in records), 1)

    def test_overload_never_calls_exporter_on_request_thread(self):
        release, entered = threading.Event(), threading.Event()
        _, log_export = otel_logs._sdk()
        result_cls = getattr(log_export, "LogRecordExportResult", None) or log_export.LogExportResult
        exporter = Mock()
        def wait(records):
            entered.set()
            release.wait(3)
            return result_cls.SUCCESS
        exporter.export.side_effect = wait
        with patch.object(otel_logs, "_make_exporter", return_value=exporter):
            self.assertTrue(otel_logs.configure("asr"))
            before = time.monotonic()
            try:
                for _ in range(512):
                    otel_logs.emit("asr", "request.finished", outcome="success")
                self.assertLess(time.monotonic() - before, 1)
                self.assertTrue(entered.wait(2))
                self.assertEqual(otel_logs._QUEUE, 256)
                self.assertEqual(otel_logs._BATCH, 32)
            finally:
                release.set()
                otel_logs.shutdown("asr")
        count = sum(len(call.args[0]) for call in exporter.export.call_args_list)
        self.assertGreater(count, 0)
        self.assertLess(count, 65)

    @unittest.skipUnless(os.getenv("OTELCOL_BINARY"), "set OTELCOL_BINARY for real Collector integration")
    def test_optional_real_collector_reception_and_filter(self):
        from opentelemetry.context import Context
        sdk, log_export = otel_logs._sdk()
        SeverityNumber = otel_logs._api().SeverityNumber

        binary = os.environ["OTELCOL_BINARY"]
        config = Path(__file__).resolve().parents[1] / "deploy/otel/native-logs.yaml"
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
            endpoint = f"http://127.0.0.1:{port}/v1/logs"
            output = temp / "logs.jsonl"
            yaml = temp / "collector.yaml"
            yaml.write_text(config.read_text().replace("127.0.0.1:4319", f"127.0.0.1:{port}"))
            env = {**os.environ, "OMNI_OTEL_LOGS_FILE": str(output)}
            subprocess.run([binary, "validate", "--config", str(yaml)], env=env, check=True, timeout=10)
            process = subprocess.Popen([binary, "--config", str(yaml)], env=env,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 10
                while True:
                    try:
                        with socket.create_connection(("127.0.0.1", port), 0.1):
                            break
                    except OSError:
                        if time.monotonic() >= deadline or process.poll() is not None:
                            self.fail("collector did not start")
                        time.sleep(0.05)
                with patch.dict(os.environ, {"OMNI_OTEL_LOGS_ENDPOINT": endpoint}):
                    self.assertTrue(otel_logs.configure("tts"))
                    otel_logs.emit("tts", "runtime.started")
                    otel_logs.emit("tts", "request.finished", outcome="success")
                    otel_logs.shutdown("tts")
                unrelated = sdk.LoggerProvider(shutdown_on_exit=False)
                exporter = otel_logs._make_exporter(endpoint)
                real_export = exporter.export
                sent = []
                def export(records):
                    result = real_export(records)
                    sent.append(result.name)
                    return result
                exporter.export = export
                unrelated.add_log_record_processor(log_export.SimpleLogRecordProcessor(exporter))
                unrelated.get_logger("unrelated.library").emit(otel_logs._record(
                    unrelated.resource, body=SECRET, context=Context(),
                    severity_number=SeverityNumber.INFO, timestamp=time.time_ns()))
                unrelated.shutdown()
                self.assertEqual(sent, ["SUCCESS"])
                deadline = time.monotonic() + 5
                while not output.exists() or "request.finished" not in output.read_text():
                    if time.monotonic() >= deadline:
                        self.fail("safe operational events were not written")
                    time.sleep(0.1)
                lines = output.read_text().splitlines()
                self.assertNotIn(SECRET, "\n".join(lines))
                self.assertTrue(any("tts" in json.dumps(json.loads(line)) for line in lines))
            finally:
                if process.poll() is None:
                    process.terminate()
                process.communicate(timeout=10)


if __name__ == "__main__":
    unittest.main()
