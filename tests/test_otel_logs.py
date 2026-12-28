"""CPU-only safety and wire checks for opt-in native OTLP logs."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from omniduplex_native import launch, otel_logs, stage_otel, stage_readiness
from omniduplex_native.api_request_metrics import RequestMetrics

SECRET = "synthetic-private-prompt-audio-header-tool-provider-body"

try:
    from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
except ImportError:
    ExportLogsServiceRequest = None

# The existing native CI target also discovers this full-runtime wire regression.
if ExportLogsServiceRequest is not None:
    from test_otel_logs_only import LogsOnlyTests


class LokiDeploymentAssetsTest(unittest.TestCase):
    root = Path(__file__).resolve().parents[1]

    def test_collector_template_reuses_safe_only_pipeline(self):
        import yaml
        path = self.root / "deploy/otel"
        original = yaml.safe_load((path / "native-logs.yaml").read_text())
        loki = yaml.safe_load((path / "native-logs-loki.yaml").read_text())
        self.assertEqual(loki["receivers"], original["receivers"])
        self.assertEqual(loki["processors"], original["processors"])
        for config in (loki, original):
            processors = config["processors"]
            filters = processors["filter/native_logs"]["logs"]["log_record"]
            self.assertIn('attributes["omniduplex.event"] != "provider.request.timing.finished"', filters[2])
            self.assertIn('attributes["omniduplex.event"] == "provider.request.timing.finished" and body != "API TTS worker phase timing finished"', filters)
            self.assertIn('attributes["omniduplex.event"] != "provider.resolver.timing.finished"', filters[2])
            self.assertIn('attributes["omniduplex.event"] == "provider.resolver.timing.finished" and body != "API worker resolver phase timing finished"', filters)
            self.assertIn('attributes["omniduplex.event"] == "provider.resolver.timing.finished" and attributes["omniduplex.component"] != "asr" and attributes["omniduplex.component"] != "llm"', filters)
            statements = processors["transform/native_logs"]["log_statements"][1]["statements"]
            for field in otel_logs.TTS_TIMING_FIELDS:
                self.assertIn('"omniduplex.tts_' + field + '"', statements[0])
            for field in otel_logs.RESOLVER_TIMING_FIELDS:
                self.assertIn('"omniduplex.resolver_' + field + '"', statements[0])
            from omniduplex_native.api_llm_timing import FIELDS
            for field in FIELDS:
                self.assertIn('"omniduplex.llm_' + field + '"', statements[0])
            self.assertIn('attributes["omniduplex.event"] != "llm.request.timing.finished"',filters[2])
        self.assertEqual(loki["service"]["telemetry"], original["service"]["telemetry"])
        self.assertEqual(set(loki["service"]["pipelines"]), {"logs/native"})
        pipeline = loki["service"]["pipelines"]["logs/native"]
        self.assertEqual(pipeline["processors"], original["service"]["pipelines"]["logs/native"]["processors"])
        self.assertEqual(pipeline["exporters"], ["otlphttp/native_loki"])
        self.assertEqual(loki["exporters"]["otlphttp/native_loki"]["endpoint"],
                         "http://127.0.0.1:3100/otlp")
        self.assertTrue(loki["exporters"]["otlphttp/native_loki"]["sending_queue"]["enabled"])

    @unittest.skipUnless(os.getenv("OTELCOL_BINARY"), "set OTELCOL_BINARY for real Collector config validation")
    def test_optional_real_loki_collector_config_validation(self):
        subprocess.run([os.environ["OTELCOL_BINARY"], "validate", "--config",
                        str(self.root / "deploy/otel/native-logs-loki.yaml")],
                       check=True, timeout=10)

    def test_dashboard_uses_native_metadata_and_portable_datasource(self):
        path = self.root / "deploy/otel/grafana/omniduplex-loki.json"
        dashboard = json.loads(path.read_text())
        self.assertEqual(dashboard["apiVersion"], "dashboard.grafana.app/v2")
        variable = {v["spec"]["name"]: v["spec"] for v in dashboard["spec"]["variables"]}
        self.assertEqual(variable["DS_LOKI"]["pluginId"], "loki")
        self.assertFalse(variable["DS_LOKI"]["current"]["value"])
        self.assertEqual(set(variable["service"]["query"].split(",")), set(otel_logs.SERVICES.values()))
        self.assertEqual(set(variable["event"]["query"].split(",")), set(otel_logs.EVENTS))
        self.assertEqual(set(variable["severity"]["query"].split(",")), {"INFO", "WARN", "ERROR"})
        panel = dashboard["spec"]["elements"]["panel-1"]["spec"]
        query = panel["data"]["spec"]["queries"][0]["spec"]["query"]
        self.assertEqual(query["datasource"], {"name": "${DS_LOKI}"})
        self.assertTrue(query["spec"]["expr"].startswith("{service_name=~"))
        self.assertIn("severity_text=~", query["spec"]["expr"])
        self.assertIn("omniduplex_event=~", query["spec"]["expr"])
        self.assertIn("omniduplex_node=~", query["spec"]["expr"])
        self.assertNotIn("| json", query["spec"]["expr"])
        self.assertEqual(query["spec"]["maxLines"], 1000)
        self.assertTrue(panel["vizConfig"]["spec"]["options"]["enablePagination"])

    def test_deployments_map_both_optional_headers_to_every_otlp_environment(self):
        import yaml
        for name in ("docker-compose.stages.yml", "docker-compose.unified.yml"):
            config = yaml.safe_load((self.root / name).read_text())
            envs = []
            def visit(value):
                if isinstance(value, dict):
                    if "OTEL_EXPORTER_OTLP_ENDPOINT" in value:
                        envs.append(value)
                    for child in value.values():
                        visit(child)
                elif isinstance(value, list):
                    for child in value:
                        visit(child)
            visit(config)
            self.assertTrue(envs, name)
            for env in envs:
                self.assertEqual(env.get("OTEL_EXPORTER_OTLP_HEADERS"), "${OTEL_EXPORTER_OTLP_HEADERS:-}")
                self.assertEqual(env.get("OTEL_EXPORTER_OTLP_LOGS_HEADERS"), "${OTEL_EXPORTER_OTLP_LOGS_HEADERS:-}")
                self.assertEqual(env.get("OMNI_OTEL_CONTENT_LOGS_ENABLED"), "${OMNI_OTEL_CONTENT_LOGS_ENABLED:-0}")


@unittest.skipIf(ExportLogsServiceRequest is None, "optional OpenTelemetry SDK not installed")
class LogsTest(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "1",
                                          "OTEL_EXPORTER_OTLP_ENDPOINT": otel_logs.DEFAULT_OTLP_BASE,
                                          "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf",
                                          "OTEL_EXPORTER_OTLP_HEADERS": "",
                                          "OTEL_EXPORTER_OTLP_LOGS_HEADERS": ""})
        self.env.start()
        self.state = patch.object(otel_logs, "_sinks", {})
        self.state.start()

    def tearDown(self):
        for component in list(otel_logs._sinks):
            otel_logs.shutdown(component)
        self.state.stop()
        self.env.stop()

    def test_disabled_ignores_obsolete_log_enable_setting(self):
        with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "0", "OMNI_OTEL_LOGS_ENABLED": "1"}):
            with patch.object(otel_logs, "_make_exporter") as make:
                self.assertFalse(otel_logs.configure("aura"))
                otel_logs.emit("aura", "request.finished", outcome="failed")
                make.assert_not_called()

    def test_shared_base_appends_signal_path_for_http_and_https(self):
        for base, expected in (("http://10.20.30.40:4318", "http://10.20.30.40:4318/v1/logs"),
                               ("https://collector.example/otlp/", "https://collector.example/otlp/v1/logs"),
                               ("http://[::1]:4318/", "http://[::1]:4318/v1/logs"),
                               ("", "http://127.0.0.1:4318/v1/logs")):
            with self.subTest(base=base):
                with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": base,
                                             "OMNI_OTEL_LOGS_ENDPOINT": "http://ignored.invalid/"}):
                    self.assertEqual(otel_logs._endpoint(), expected)
        with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "TRUE", "OMNI_OTEL_LOGS_ENABLED": "0"}):
            self.assertTrue(otel_logs.enabled())

    def test_bad_endpoint_fails_open_without_sensitive_diagnostic(self):
        for endpoint in ("ftp://collector.invalid", "http:///missing", "http://127.0.0.1:0/base",
                         f"http://user:{SECRET}@127.0.0.1:4318/otlp",
                         "http://127.0.0.1:4318/otlp?token=x", "https://collector.example/#hidden"):
            with self.subTest(endpoint=endpoint):
                with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": endpoint}):
                    with self.assertLogs(otel_logs.__name__, "WARNING") as output:
                        self.assertFalse(otel_logs.configure("cascade"))
                self.assertNotIn(SECRET, str(output.output))
        with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_PROTOCOL": "grpc"}):
            with self.assertLogs(otel_logs.__name__, "WARNING"):
                self.assertFalse(otel_logs.configure("cascade"))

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
                base = f"http://127.0.0.1:{server.server_port}/otlp/"
                with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": base,
                                             "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization={SECRET}",
                                             "OTEL_RESOURCE_ATTRIBUTES": f"secret={SECRET}",
                                             "OTEL_EXPORTER_OTLP_LOGS_HEADERS": "Authorization=Bearer%20test-collector-token,X-Collector-Token=example%2Ctoken%25",
                                             "OTEL_EXPORTER_OTLP_TRACES_HEADERS": f"X-Trace-Secret={SECRET}",
                                             "HTTP_PROXY": "http://127.0.0.1:1"}):
                    self.assertTrue(otel_logs.configure("cascade"))
                    self.assertTrue(otel_logs.configure("llm"))
                    otel_logs.emit("cascade", "runtime.started")
                    with self.assertLogs("uvicorn.error", "WARNING"):
                        logging.getLogger("uvicorn.error").warning("raw provider response: %s", SECRET)
                    otel_logs.emit("cascade", SECRET)
                    # A raw request identifier and provider error-like value must not leak.
                    otel_logs.request_finished("cascade", time.perf_counter(), SECRET)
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
            self.assertEqual(path, "/otlp/v1/logs")
            lower_headers = {k.lower(): v for k, v in headers.items()}
            self.assertEqual(lower_headers["authorization"], "Bearer test-collector-token")
            self.assertEqual(lower_headers["x-collector-token"], "example,token%")
            self.assertTrue({"cookie", "x-api-key", "x-trace-secret"}.isdisjoint(lower_headers))
            self.assertNotIn(SECRET, str(headers))
            self.assertNotIn(b"test-collector-token", wire)
            self.assertNotIn(b"example,token%", wire)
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

    def test_configured_headers_precedence_and_invalid_values(self):
        for generic, specific, expected in (
            ("Authorization=Basic%20Zm9vOmJhcg==", "", {"authorization": "Basic Zm9vOmJhcg=="}),
            ("Authorization=obsolete,X-Old=old", "X-Api-Key=new%2Btoken",
             {"x-api-key": "new+token"}),
            ("", "", {}),
        ):
            with self.subTest(expected=expected), patch.dict(os.environ, {
                "OTEL_EXPORTER_OTLP_HEADERS": generic, "OTEL_EXPORTER_OTLP_LOGS_HEADERS": specific,
            }):
                self.assertEqual(otel_logs._configured_headers("https://collector.example/v1/logs"), expected)
        invalid_headers = (
            f"Host={SECRET}", f"%48ost={SECRET}", f"Cookie={SECRET}", f"Proxy-Authorization={SECRET}",
            f"X-Forwarded-Host={SECRET}", f"X-HTTP-Method-Override={SECRET}", f"Content-Type={SECRET}",
            f"Transfer-Encoding={SECRET}", f"Traceparent={SECRET}", f"Authorization={SECRET}%0d%0a",
            f"Authorization={SECRET}%xx", f"Authorization={SECRET},authorization=second",
            f"Authorization={SECRET};metadata", f"Authorization={SECRET}\n",
            "Authorization=", f"Malformed-{SECRET}",
        )
        for index, invalid in enumerate(invalid_headers):
            with self.subTest(case=index), patch.dict(os.environ, {
                "OTEL_EXPORTER_OTLP_ENDPOINT": "https://collector.example",
                "OTEL_EXPORTER_OTLP_LOGS_HEADERS": invalid,
            }):
                with self.assertRaises(ValueError):
                    otel_logs._configured_headers("https://collector.example/v1/logs")
                with self.assertLogs(otel_logs.__name__, "WARNING") as output:
                    self.assertFalse(otel_logs.configure("cascade"))
                self.assertNotIn(SECRET, str(output.output))
        with patch.dict(os.environ, {
            "OTEL_EXPORTER_OTLP_ENDPOINT": "http://10.10.10.20:4318",
            "OTEL_EXPORTER_OTLP_LOGS_HEADERS": f"Authorization={SECRET}",
        }):
            with self.assertRaises(ValueError):
                otel_logs._configured_headers("http://10.10.10.20:4318/v1/logs")
            with self.assertLogs(otel_logs.__name__, "WARNING") as output:
                self.assertFalse(otel_logs.configure("cascade"))
            self.assertNotIn(SECRET, str(output.output))

    def test_no_redirect_or_sensitive_upstream_body_and_generic_header(self):
        captured = []
        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                captured.append((self.path, self.headers.get("Authorization"),
                                 self.rfile.read(int(self.headers["Content-Length"]))))
                if self.path == "/v1/logs" and len(captured) == 1:
                    self.send_response(307, SECRET)
                    self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/unexpected")
                elif self.path == "/v1/logs":
                    self.send_response(403, SECRET)
                else:
                    self.send_response(200)
                self.end_headers()
                try:
                    self.wfile.write(SECRET.encode())
                except (BrokenPipeError, ConnectionResetError):
                    pass
            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with patch.dict(os.environ, {
                    "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{server.server_port}",
                    "OTEL_EXPORTER_OTLP_HEADERS": f"Authorization={SECRET}",
                    "OTEL_EXPORTER_OTLP_LOGS_HEADERS": "",
                }):
                    with self.assertLogs(otel_logs.__name__, "WARNING") as output:
                        self.assertTrue(otel_logs.configure("tts"))
                        otel_logs.emit("tts", "runtime.started")
                        otel_logs.shutdown("tts", stopping=False)
                    self.assertIn("HTTP 307", str(output.output))
                    self.assertNotIn(SECRET, str(output.output))
                # No headers in default configuration, and no fallback to signal-specific
                # traces/metrics env or ambient user credentials.
                with patch.dict(os.environ, {
                    "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{server.server_port}",
                    "OTEL_EXPORTER_OTLP_HEADERS": "",
                    "OTEL_EXPORTER_OTLP_LOGS_HEADERS": "",
                    "OTEL_EXPORTER_OTLP_METRICS_HEADERS": f"Authorization={SECRET}",
                }):
                    with self.assertLogs(otel_logs.__name__, "WARNING") as output:
                        self.assertTrue(otel_logs.configure("tts"))
                        otel_logs.emit("tts", "runtime.started")
                        otel_logs.shutdown("tts", stopping=False)
                    self.assertIn("HTTP 403", str(output.output))
                    self.assertNotIn(SECRET, str(output.output))
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual([(p, h) for p, h, _ in captured],
                         [("/v1/logs", SECRET), ("/v1/logs", None)])
        self.assertTrue(all(SECRET.encode() not in wire for _, _, wire in captured))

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

    def test_native_stage_only_reports_observed_lifecycle(self):
        pipeline = "omniduplex_cascade_judged"
        args = ["--headless", "--stage-id", "1"]
        self.assertEqual([stage_otel.stage_for(pipeline, ["--headless", "--stage-id", str(i)])
                          for i in range(5)], ["asr", "judge", "llm", "talker", "code2wav"])
        self.assertEqual([stage_otel.stage_for("aura_omni", ["--headless", "--stage-id", str(i)])
                          for i in range(5)], ["asr", "llm", "talker", "code2wav", None])
        for invalid in (["--stage-id", "1"], ["--headless", "--stage-id", SECRET],
                        ["--headless", "--stage-id", "1", "--stage-id", "2"]):
            self.assertIsNone(stage_otel.stage_for(pipeline, invalid))
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "private"
            with patch.object(stage_otel, "_MARKER_DIR", marker):
                with patch.object(otel_logs, "configure", return_value=False), patch.object(otel_logs, "emit") as emit:
                    with stage_otel.stage_process_logs(pipeline, args):
                        pass
                    emit.assert_not_called()
                    self.assertFalse(marker.exists())
                with patch.object(otel_logs, "configure", return_value=True), patch.object(otel_logs, "emit") as emit, patch.object(otel_logs, "shutdown"):
                    with stage_otel.stage_process_logs(pipeline, args):
                        pass
                    self.assertEqual([c.args[1] for c in emit.call_args_list], ["stage.starting", "stage.exited"])
                    emit.reset_mock()
                    with self.assertRaisesRegex(RuntimeError, SECRET):
                        with stage_otel.stage_process_logs(pipeline, args):
                            raise RuntimeError(SECRET)
                    self.assertEqual([c.args[1] for c in emit.call_args_list],
                                     ["stage.starting", "stage.restarted", "stage.failed", "stage.exited"])
                    self.assertEqual(emit.call_args_list[2].kwargs, {"error_code": "stage_uncaught_error"})
                    self.assertNotIn(SECRET, str(emit.call_args_list))
                    self.assertFalse(stage_otel.relaunched("code2wav"))
                    self.assertTrue(stage_otel.relaunched("code2wav"))
                    (marker / "asr").symlink_to("/missing")
                    self.assertFalse(stage_otel.relaunched("asr"))

    def test_stage_logging_wraps_the_actual_launch_entrypoint(self):
        with tempfile.TemporaryDirectory() as directory:
            deploy = Path(directory) / "native.yaml"
            deploy.write_text("pipeline: aura_omni\n")
            args = ["vllm", "serve", "--deploy-config", str(deploy), "--headless", "--stage-id", "3"]
            with patch.object(sys, "argv", args), patch.object(launch, "run_config") as run:
                with patch.object(stage_otel, "_MARKER_DIR", Path(directory) / "marker"):
                    with patch.object(otel_logs, "configure", return_value=True) as configure, patch.object(otel_logs, "emit") as emit, patch.object(otel_logs, "shutdown"):
                        launch.main()
            run.assert_called_once_with({"pipeline": "aura_omni"})
            configure.assert_called_once_with("stage_code2wav")
            self.assertEqual([c.args for c in emit.call_args_list],
                             [("stage_code2wav", "stage.starting"), ("stage_code2wav", "stage.exited")])

    def test_routability_uses_fresh_membership_and_excludes_local_cpu(self):
        from types import SimpleNamespace

        class Pool:
            def __init__(self, stage_id, distributed, heartbeat):
                self.stage_id, self.is_distributed, self.heartbeat = stage_id, distributed, heartbeat
            def live_replica_ids(self):
                return [2]
            def is_replica_available(self, rid):
                return rid == 2
            def _collect_serviceable_replicas(self):
                return [(SimpleNamespace(last_heartbeat=self.heartbeat), 2)]
        falling = Pool(0, True, 100)
        engine = SimpleNamespace(stage_pools=[falling, Pool(1, False, 100)])
        before = stage_readiness.snapshot(engine, now=130)
        self.assertEqual([r["routable"] for r in before["stages"]], [1, 1])
        seen = set()
        with patch.object(otel_logs, "active_head", return_value="cascade"), patch.object(otel_logs, "emit") as emit:
            stage_otel.report_routable({**before, "warmup_pending": True}, seen)
            emit.assert_not_called()
            stage_otel.report_routable({**before, "warmup_pending": False}, seen)
            stage_otel.report_routable({**before, "warmup_pending": False}, seen)
            emit.assert_called_once_with("cascade", "stage.routable", stage="asr")
            stale = stage_readiness.snapshot(engine, now=136)
            self.assertEqual(stale["stages"][0]["routable"], 0)
            stage_otel.report_routable({**stale, "warmup_pending": False}, seen)
            self.assertEqual(seen, set())
            falling.heartbeat = 136
            stage_otel.report_routable({**stage_readiness.snapshot(engine, now=136),
                                        "warmup_pending": False}, seen)
            self.assertEqual(emit.call_count, 2)
            self.assertTrue(all(c.args[1] == "stage.routable" for c in emit.call_args_list))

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
            base = f"http://127.0.0.1:{port}"
            output = temp / "logs.jsonl"
            yaml = temp / "collector.yaml"
            yaml.write_text(config.read_text().replace("127.0.0.1:4318", f"127.0.0.1:{port}")
                            .replace("/var/lib/omniduplex/otel/native-logs.jsonl", str(output)))
            env = dict(os.environ)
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
                import requests
                # A shared smoke receiver must keep all three HTTP signal paths.
                transport = requests.Session()
                transport.trust_env = False
                try:
                    for signal in ("traces", "metrics"):
                        response = transport.post(f"{base}/v1/{signal}", data=b"",
                                                  headers={"Content-Type": "application/x-protobuf"}, timeout=2)
                        self.assertEqual(response.status_code, 200)
                finally:
                    transport.close()
                with patch.dict(os.environ, {"OTEL_EXPORTER_OTLP_ENDPOINT": base}):
                    self.assertTrue(otel_logs.configure("tts"))
                    otel_logs.emit("tts", "runtime.started")
                    otel_logs.emit("tts", "request.finished", outcome="success")
                    otel_logs.shutdown("tts")
                    with patch.object(stage_otel, "_MARKER_DIR", temp / "marker"):
                        with self.assertRaises(SystemExit):
                            with stage_otel.stage_process_logs("omniduplex_cascade_judged",
                                                                ["--headless", "--stage-id", "3"]):
                                raise SystemExit(SECRET)
                        with stage_otel.stage_process_logs("omniduplex_cascade_judged",
                                                           ["--headless", "--stage-id", "3"]):
                            pass
                    self.assertTrue(otel_logs.configure("cascade"))
                    stage_otel.report_routable({"stages": [{"stage_id": 3, "mode": "coordinator", "routable": 1}],
                                                "warmup_pending": False}, set())
                    otel_logs.emit("cascade", "stage.routable", stage=SECRET)
                    otel_logs.shutdown("cascade")
                unrelated = sdk.LoggerProvider(shutdown_on_exit=False)
                exporter = otel_logs._make_exporter(base + "/v1/logs")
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
                expected = ("request.finished", "stage.starting", "stage.restarted", "stage.failed",
                            "stage.exited", "stage_nonzero_exit", "stage.routable")
                while not output.exists() or not all(s in output.read_text() for s in expected):
                    if time.monotonic() >= deadline:
                        self.fail("safe operational events were not written")
                    time.sleep(0.1)
                lines = output.read_text().splitlines()
                self.assertNotIn(SECRET, "\n".join(lines))
                self.assertTrue(any("tts" in json.dumps(json.loads(line)) for line in lines))
                self.assertTrue(any("stage_talker" in json.dumps(json.loads(line)) for line in lines))
            finally:
                if process.poll() is None:
                    process.terminate()
                process.communicate(timeout=10)


if __name__ == "__main__":
    unittest.main()

