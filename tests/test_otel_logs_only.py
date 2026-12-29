"""Real local OTLP wire regression: Logs only across all native entry points."""
import base64
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import struct
import sys
import tempfile
import threading
import time
from types import ModuleType
import unittest
from unittest.mock import AsyncMock, Mock, patch

from starlette.testclient import TestClient
from omniduplex_native import launch, otel_logs, stage_otel
from omniduplex_native.api_asr_worker import create_app as asr_app
from omniduplex_native.api_worker import create_app as llm_app
from omniduplex_native.api_tts_worker import create_app as tts_app
from omniduplex_native.api_llm import ApiLLMOutput
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest


def module(name, **fields):
    m = ModuleType(name)
    vars(m).update(fields)
    return m


class LogsOnlyTests(unittest.TestCase):
    def test_all_runtime_paths_export_logs_only_with_legacy_env(self):
        captured = []
        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                captured.append((self.path, dict(self.headers),
                                 self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.end_headers()
            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Receiver) as server, tempfile.TemporaryDirectory() as directory:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                with ExitStack() as stack:
                    stack.enter_context(patch.dict(os.environ, {
                        "OMNI_OTEL_ENABLED":"1", "OTEL_EXPORTER_OTLP_PROTOCOL":"http/protobuf",
                        "OTEL_EXPORTER_OTLP_ENDPOINT":f"http://127.0.0.1:{server.server_port}/otlp",
                        "OMNI_OTEL_SERVICE_NAME":"private-unused-service",
                        "OMNI_OTEL_SAMPLE_RATIO":"invalid-retired-value",
                        "OMNI_OTEL_INCLUDE_REQUEST_ID":"1",
                        "OTEL_EXPORTER_OTLP_HEADERS":"Authorization=private-obsolete-header",
                        "OTEL_EXPORTER_OTLP_LOGS_HEADERS":"Authorization=Bearer%20fixture-collector-key",
                        "OMNI_EXPERIMENTAL_CASCADE":"1"}))
                    stack.enter_context(patch.object(otel_logs, "_sinks", {}))
                    constructors = [
                        stack.enter_context(patch("opentelemetry.sdk.trace.TracerProvider")),
                        stack.enter_context(patch("opentelemetry.sdk.metrics.MeterProvider")),
                        stack.enter_context(patch("opentelemetry.exporter.otlp.proto.http.trace_exporter.OTLPSpanExporter")),
                        stack.enter_context(patch("opentelemetry.exporter.otlp.proto.http.metric_exporter.OTLPMetricExporter")),
                    ]
                    for pipeline, component in (("omniduplex_cascade_judged", "cascade"), ("aura_omni", "aura")):
                        fake = {
                            "omniduplex_native.api_profile": module("omniduplex_native.api_profile",
                                prepare_profile=lambda *_:None,write_profile=lambda *_:None),
                            "omniduplex_native.inference_capacity": module("omniduplex_native.inference_capacity",
                                configure_native=lambda *_:False),
                            "omniduplex_native.local_models": module("omniduplex_native.local_models",
                                configure=lambda *_:None,select_cascade_models=lambda *_:False),
                            "omniduplex_native.verify_listen_only": module("omniduplex_native.verify_listen_only",
                                verify_startup=lambda:None),
                            "omniduplex_native.cascade": module("omniduplex_native.cascade",register=lambda:None),
                            "vllm_omni.entrypoints.cli.main":module("vllm_omni.entrypoints.cli.main",
                                main=lambda:otel_logs.request_finished(component,time.perf_counter(),"success")),
                        }
                        with patch.dict(sys.modules,fake), patch.object(sys,"argv",["native"]):
                            launch.run_config({"pipeline":pipeline})
                        with patch.object(stage_otel,"_MARKER_DIR",Path(directory)/component):
                            for index in range(len(otel_logs.NATIVE_STAGES[component])):
                                with stage_otel.stage_process_logs(pipeline,["--headless","--stage-id",str(index)]):
                                    pass

                    resolver=Mock(select=AsyncMock(return_value=object()))
                    async def transcribe(*args):
                        return "ok"
                    with TestClient(asr_app(resolver,transcribe,max_concurrent=1)) as client:
                        audio=base64.b64encode(struct.pack("<f",0)).decode()
                        route={"route":"oda_"+"a"*60,"connection_ref":"asr:pm_one","model_id":"asr"}
                        response=client.post("/transcribe",json={"route":route,"audio":audio},
                            headers={"traceparent":"00-"+"a"*32+"-"+"b"*16+"-01"})
                        self.assertEqual(response.json(),{"text":"ok"})
                        self.assertEqual(client.get("/status").json()["released"],1)
                    async def stream(*args,**kwargs):
                        yield ApiLLMOutput("ok")
                        yield ApiLLMOutput("ok",finish_reason="stop")
                    with TestClient(llm_app(resolver,stream,max_concurrent=1)) as client:
                        route={"route":"odm_"+"a"*60,"connection_ref":"model:pm_one","model_id":"llm"}
                        response=client.post("/generate",json={"route":route,
                            "messages":[{"role":"user","content":"fixture"}],"tools":[]})
                        self.assertEqual(response.status_code,200)
                        self.assertEqual(client.get("/status").json()["released"],1)
                    with TestClient(tts_app(Mock(),max_concurrent=1)) as client:
                        # Missing binding must finish as invalid and release admission
                        # before any real provider connection is attempted.
                        with client.websocket_connect("/synthesize") as ws:
                            ws.send_json({"session":"synthetic","text":"fixture","done":True})
                            self.assertIn("error",ws.receive_json())
                        self.assertEqual(client.get("/status").json()["released"],1)
                    for constructor in constructors:
                        constructor.assert_not_called()
                    self.assertFalse(otel_logs._sinks)
            finally:
                server.shutdown()
                thread.join()

        events=set()
        self.assertTrue(captured)
        for path, headers, wire in captured:
            self.assertEqual(path,"/otlp/v1/logs")
            self.assertEqual({k.lower(): v for k, v in headers.items()}.get("authorization"),
                             "Bearer fixture-collector-key")
            self.assertNotIn(b"fixture-collector-key", wire)
            self.assertNotIn(b"private",wire)
            self.assertNotIn(b"fixture",wire)
            for resource in ExportLogsServiceRequest.FromString(wire).resource_logs:
                for scope in resource.scope_logs:
                    for record in scope.log_records:
                        self.assertFalse(record.trace_id)
                        self.assertFalse(record.span_id)
                        attrs={a.key:a.value.string_value for a in record.attributes}
                        events.add((attrs["omniduplex.component"],attrs["omniduplex.event"]))
        for component in ("cascade","aura","asr","llm","tts"):
            self.assertTrue({(component,"runtime.started"),(component,"runtime.stopping"),
                             (component,"request.finished")} <= events)
        for component in otel_logs.STAGE_COMPONENTS:
            self.assertTrue({(component,"stage.starting"),(component,"stage.exited")} <= events)


if __name__ == "__main__":
    unittest.main()
