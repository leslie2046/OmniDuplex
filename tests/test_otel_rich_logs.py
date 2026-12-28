"""Operational detail redaction, actual SDK wire, Stage process observation."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import logging
import os
import threading
import unittest
from unittest.mock import patch
from omniduplex_native import otel_logs, stage_otel

try:
    from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
except ImportError:
    ExportLogsServiceRequest = None


class RichSafetyTest(unittest.TestCase):
    def test_content_opt_in_and_tls(self):
        with patch.dict(os.environ, {"OMNI_OTEL_CONTENT_LOGS_ENABLED": "0"}):
            self.assertFalse(otel_logs._content_allowed("https://collector.example/v1/logs"))
        with patch.dict(os.environ, {"OMNI_OTEL_CONTENT_LOGS_ENABLED": "1"}):
            self.assertTrue(otel_logs._content_allowed("https://collector.example/v1/logs"))
            self.assertTrue(otel_logs._content_allowed("http://127.0.0.1:4318/v1/logs"))
            self.assertFalse(otel_logs._content_allowed("http://10.0.0.1:4318/v1/logs"))

    def test_no_audio_hidden_fields_or_credentials(self):
        for value in (
            'data:audio/wav;base64,QkNERUZH',
            '{"nested":{"audio":"QkNERUZH"}}',
            '{"system_prompt":"PRIVATE SYSTEM"}',
            '{"reasoning_content":"PRIVATE REASONING"}',
            '{"credential":"SYNTHETIC_KEY"}',
            'Authorization: Bearer SYNTHETIC_KEY',
            'audio_base64=RkFLRQ==',
            'A'*64,
            'ABCDEFGHIJKLMNO\nABCDEFGHIJKLMNO\nABCDEFGHIJKLMNO',
        ):
            cleaned, _ = otel_logs.safe_text(value, 2048)
            self.assertNotEqual(cleaned, value)
        self.assertIsNone(otel_logs.safe_text(b"PCM", 2048)[0])
        self.assertIsNone(otel_logs.safe_text({"audio": "PCM"}, 2048)[0])
        self.assertEqual(otel_logs.safe_text("真实识别结果、用户可听回复", 2048)[0], "真实识别结果、用户可听回复")
        self.assertNotIn("hidden", otel_logs.safe_text("visible<think>hidden secret</think>", 2048)[0].replace("[hidden/tool content withheld]", ""))
        value, truncated = otel_logs.safe_text("自然语言" * 800, 2048)
        self.assertTrue(truncated)
        self.assertLessEqual(len(value.encode()), 2048)

    def test_scoped_stage_error_unformatted_args(self):
        with patch.object(otel_logs, "configure", return_value=True), patch.object(otel_logs, "shutdown"), patch.object(otel_logs, "emit_detail") as emit:
            for index, stage in enumerate(otel_logs.NATIVE_STAGES["cascade"]):
                with patch.dict(os.environ, {"_OD_OTEL_LOG_PIPELINE": "cascade", "_OD_OTEL_LOG_STAGE": ""}):
                    scope = stage_otel.begin_core(index)
                    try:
                        logging.getLogger("vllm_omni.engine.fixture").error("Stage error: %s\nTraceback: PRIVATE_STACK", "SECRET_INTERPOLATED")
                    finally:
                        scope.finish()
                self.assertEqual(emit.call_args.args, ("stage_" + stage, "stage.error"))
                self.assertNotIn("SECRET_INTERPOLATED", str(emit.call_args))
                self.assertNotIn("PRIVATE_STACK", str(emit.call_args))
            before = emit.call_count
            logging.getLogger("unrelated.fixture").error("unrelated")
            self.assertEqual(emit.call_count, before)


@unittest.skipIf(ExportLogsServiceRequest is None, "optional OTel SDK missing")
class RichWireTest(unittest.TestCase):
    def test_actual_detail_wire_scope_rate_audio_and_batch_size(self):
        captured = []

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                captured.append((self.path, self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server:
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                env = {"OMNI_OTEL_ENABLED": "1", "OMNI_OTEL_CONTENT_LOGS_ENABLED": "1",
                       "OTEL_EXPORTER_OTLP_ENDPOINT": f"http://127.0.0.1:{server.server_port}",
                       "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf", "OTEL_EXPORTER_OTLP_HEADERS": "",
                       "OTEL_EXPORTER_OTLP_LOGS_HEADERS": ""}
                with patch.dict(os.environ, env), patch.object(otel_logs, "_sinks", {}):
                    for component in ("asr", "llm", "tts", "cascade"):
                        self.assertTrue(otel_logs.configure(component))
                    ref = "provider_" + "a"*16
                    otel_logs.emit_detail("asr", "provider.request.started", provider="volcengine", request_ref=ref, transport="websocket")
                    otel_logs.emit_detail("asr", "provider.connection.opened", request_ref=ref)
                    for _ in range(40):
                        otel_logs.emit_detail("asr", "provider.result", request_ref=ref, result_kind="partial", text="实际识别中")
                    otel_logs.emit_detail("asr", "provider.result", request_ref=ref, result_kind="final", text="实际识别完成")
                    otel_logs.emit_detail("asr", "provider.request.finished", request_ref=ref, outcome="success")
                    otel_logs.emit_detail("asr", "provider.resolver.timing.finished",
                                          phase="task_hit", timing={"cache_wait_end_ms": 0,
                                          "http_dispatch_ms": 1, "body_bytes": 0, "server_lookup_ms": 8,
                                          "server_handler_ms": -1, "private_text": "PRIVATE"})
                    for component,side in (("llm","worker"),("cascade","head")):
                        otel_logs.emit_detail(component,"llm.request.timing.finished", phase=side,
                            request_ref="native_"+"c"*16, outcome="success",reused=True if side=="worker" else None,
                            timing={"tcp_start_ms":None,"head_dispatch_ms":0,"first_sse_ms":25,
                                    "first_text_ms":32,"head_task_start_ms":3,"head_terminal_dequeued_ms":50,
                                    "http_headers_ms":-1,"private_text":"PRIVATE"})
                    otel_logs.emit_detail("tts","llm.request.timing.finished",timing={"first_text_ms":1})
                    otel_logs.emit_detail("tts", "provider.result", result_kind="audio_first", audio_bytes=640,
                                          text="RAW_TTS_AUDIO")
                    otel_logs.emit_detail("tts", "provider.request.finished", provider="volcengine_seed3",
                                          protocol={"end_command": "flush", "terminal": "PRIVATE",
                                                    "text_chunks": 3, "end_sent_ms": 0,
                                                    "last_audio_ms": -1, "text": "PRIVATE"})
                    otel_logs.emit_detail("tts", "provider.request.timing.finished", provider="volcengine_seed3",
                                          request_ref="provider_"+"b"*16, connection_id="b"*32,
                                          outcome="success", timing={"accepted_ms": 0, "resolver_choice_ms": 56,
                                          "provider_ready_ms": None, "ws_open_end_ms": -1,
                                          "first_pcm_ms": 94, "resolver_body_bytes": 40000,
                                          "resolver_server_handler_ms": 91, "resolver_tcp_end_ms": None,
                                          "private_text": "PRIVATE"})
                    otel_logs.emit_detail("tts", "provider.error", error_code="internal_error", http_status=500,
                                          message="Provider synthesis returned internal error",
                                          provider_request_id="a"*32, connection_id="b"*32)
                    otel_logs.emit_detail("tts", "provider.error", message="Authorization: Bearer SYNTHETIC_SECRET",
                                          request_ref="raw-private-request-id")
                    for i in range(32):
                        otel_logs.emit_detail("llm", "provider.result", result_kind="final",
                                              request_ref="provider_%016x" % i, text="真实回复文字 " * 400)
                    for i, stage in enumerate(otel_logs.NATIVE_STAGES["cascade"]):
                        with patch.dict(os.environ, {"_OD_OTEL_LOG_PIPELINE": "cascade", "_OD_OTEL_LOG_STAGE": ""}):
                            scope = stage_otel.begin_core(i)
                            try:
                                try:
                                    raise RuntimeError("CUDA out of memory")
                                except RuntimeError:
                                    logging.getLogger("vllm_omni.engine.fixture").exception("Engine core failed\nTraceback: PRIVATE_STACK")
                            finally:
                                scope.finish()
                    for component in ("asr", "llm", "tts", "cascade"):
                        otel_logs.shutdown(component)
                    with patch.dict(os.environ, {"OMNI_OTEL_CONTENT_LOGS_ENABLED": "0"}):
                        self.assertTrue(otel_logs.configure("asr"))
                        otel_logs.emit_detail("asr", "provider.result", result_kind="final", text="CONTENT_DISABLED")
                        otel_logs.shutdown("asr")
            finally:
                server.shutdown()
                t.join()
        records = []
        for path, wire in captured:
            self.assertEqual(path, "/v1/logs")
            self.assertLessEqual(len(wire), 65536)
            for forbidden in (b"RAW_TTS_AUDIO", b"SYNTHETIC_SECRET", b"raw-private-request-id", b"CONTENT_DISABLED", b"PRIVATE_STACK"):
                self.assertNotIn(forbidden, wire)
            request = ExportLogsServiceRequest.FromString(wire)
            for resource in request.resource_logs:
                for scope in resource.scope_logs:
                    self.assertEqual(scope.scope.name, otel_logs.SCOPE)
                    for record in scope.log_records:
                        self.assertFalse(record.trace_id)
                        self.assertFalse(record.span_id)
                        attrs = {a.key: getattr(a.value, a.value.WhichOneof("value")) for a in record.attributes}
                        records.append(attrs)
        partial = [a for a in records if a.get("omniduplex.result_kind") == "partial"]
        self.assertGreaterEqual(len(partial), 1)
        self.assertLessEqual(len(partial), 12)
        self.assertEqual(partial[0]["omniduplex.text"], "实际识别中")
        self.assertTrue(any(a.get("omniduplex.text") == "实际识别完成" for a in records))
        llm = [a for a in records if a.get("omniduplex.component") == "llm"]
        self.assertEqual(sum(a.get("omniduplex.result_kind") == "final" for a in llm), 32)
        self.assertTrue(any(a.get("omniduplex.truncated") is True for a in llm))
        first_audio = next(a for a in records if a.get("omniduplex.result_kind") == "audio_first")
        self.assertEqual(first_audio["omniduplex.audio_bytes"], 640)
        self.assertNotIn("omniduplex.text", first_audio)
        err = next(a for a in records if a.get("omniduplex.error_code") == "internal_error")
        self.assertEqual(err["omniduplex.http_status"], 500)
        self.assertEqual(err["omniduplex.provider_request_id"], "a"*32)
        self.assertEqual(err["omniduplex.connection_id"], "b"*32)
        self.assertEqual(err["omniduplex.message"], "Provider synthesis returned internal error")
        summary = next(a for a in records if a.get("omniduplex.end_command") == "flush")
        self.assertEqual(summary["omniduplex.text_chunks"], 3)
        self.assertEqual(summary["omniduplex.end_sent_ms"], 0)
        self.assertNotIn("PRIVATE", str(summary))
        self.assertNotIn("omniduplex.last_audio_ms", summary)
        timing = next(a for a in records if a.get("omniduplex.event") == "provider.request.timing.finished")
        self.assertEqual(timing["omniduplex.tts_accepted_ms"], 0)
        self.assertEqual(timing["omniduplex.tts_resolver_choice_ms"], 56)
        self.assertEqual(timing["omniduplex.tts_first_pcm_ms"], 94)
        self.assertEqual(timing["omniduplex.tts_resolver_body_bytes"], 40000)
        self.assertEqual(timing["omniduplex.tts_resolver_server_handler_ms"], 91)
        self.assertNotIn("omniduplex.tts_resolver_tcp_end_ms", timing)
        self.assertNotIn("omniduplex.tts_provider_ready_ms", timing)
        self.assertNotIn("omniduplex.tts_ws_open_end_ms", timing)
        self.assertNotIn("PRIVATE", str(timing))
        resolver = next(a for a in records if a.get("omniduplex.event") == "provider.resolver.timing.finished")
        self.assertEqual(resolver["omniduplex.phase"], "task_hit")
        self.assertEqual(resolver["omniduplex.resolver_cache_wait_end_ms"], 0)
        self.assertEqual(resolver["omniduplex.resolver_body_bytes"], 0)
        self.assertEqual(resolver["omniduplex.resolver_server_lookup_ms"], 8)
        self.assertNotIn("omniduplex.resolver_server_handler_ms", resolver)
        self.assertNotIn("PRIVATE", str(resolver))
        timings=[a for a in records if a.get("omniduplex.event")=="llm.request.timing.finished"]
        self.assertEqual({a["omniduplex.component"] for a in timings},{"llm","cascade"})
        self.assertEqual(len(timings),2)
        for a in timings:
            self.assertEqual(a["omniduplex.request_ref"],"native_"+"c"*16)
            self.assertEqual(a["omniduplex.llm_first_text_ms"],32)
            self.assertEqual(a["omniduplex.llm_head_dispatch_ms"],0)
            self.assertEqual(a["omniduplex.llm_head_task_start_ms"],3)
            self.assertEqual(a["omniduplex.llm_head_terminal_dequeued_ms"],50)
            self.assertNotIn("omniduplex.llm_tcp_start_ms",a)
            self.assertNotIn("omniduplex.llm_http_headers_ms",a)
            self.assertNotIn("PRIVATE",str(a))
        stage_errors = [a for a in records if a.get("omniduplex.event") == "stage.error"]
        self.assertTrue(all(a["omniduplex.source"] == "vllm_omni" and a["omniduplex.source_line"] > 0
                            for a in stage_errors))
        self.assertEqual({a.get("omniduplex.stage") for a in stage_errors}, set(otel_logs.STAGE_ROLES))
        self.assertTrue(all("CUDA out of memory" in a.get("omniduplex.message", "") for a in stage_errors))


if __name__ == "__main__":
    unittest.main()
