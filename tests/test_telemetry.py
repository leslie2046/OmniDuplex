"""No-network regression tests for request-local OpenTelemetry snapshots."""
import asyncio
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from omniduplex_native import telemetry
from omniduplex_native.stage_timing import StageTiming


class FakeSpan:
    def __init__(self, name, attrs, start):
        self.name, self.attrs, self.start = name, attrs, start
        self.events = []
        self.end_ns = None

    def add_event(self, name, timestamp=None):
        self.events.append((name, timestamp))

    def set_attribute(self, name, value):
        self.attrs[name] = value

    def end(self, end_time=None):
        self.end_ns = end_time


class FakeTracer:
    def __init__(self):
        self.spans = []

    def start_span(self, name, context=None, attributes=None, start_time=None):
        span = FakeSpan(name, dict(attributes or {}), start_time)
        self.spans.append(span)
        return span


class FakeInstrument:
    def __init__(self):
        self.records = []

    def record(self, value, attrs):
        self.records.append((value, attrs))

    def add(self, value, attrs):
        self.records.append((value, attrs))


class TelemetryTest(unittest.TestCase):
    def test_disabled_noop(self):
        with patch.object(telemetry, "_tracer", None), patch.object(telemetry, "_instruments", {}):
            telemetry.emit_request("secret", StageTiming(), started_perf=10,
                                   started_ns=1_000_000_000, roles={}, outcome="closed")

    def test_observed_stages_and_private_request_id(self):
        timing = StageTiming()
        submits = {0: 10, 1: 10.2, 2: 10.4, 3: 10.5}
        timing.observe(0, submits, 10.3, nonempty=True, finished=True)
        timing.observe(1, submits, 10.6, nonempty=True, finished=True)
        timing.observe(2, submits, 10.8, nonempty=True, finished=True)
        timing.observe(3, submits, 11, nonempty=True, finished=True)
        tracer = FakeTracer()
        instruments = {key: FakeInstrument() for key in
            ("requests", "first", "duration", "asr_to_text",
             "asr_to_pcm", "handoff", "tokens")}
        with patch.object(telemetry, "_tracer", tracer), \
             patch.object(telemetry, "_instruments", instruments), \
             patch.dict(os.environ, {"OMNI_OTEL_INCLUDE_REQUEST_ID": "0"}):
            telemetry._emit_snapshot(
                "secret:request-id", timing.snapshot(), timing.origin, 9.5,
                1_000_000_000,
                {"asr": 0, "llm": 1, "talker": 2, "code2wav": 3},
                "closed", ("text", "audio"))
        self.assertEqual([s.name for s in tracer.spans], [
            "omniduplex.request", "omniduplex.stage.asr", "omniduplex.stage.llm",
            "omniduplex.stage.talker", "omniduplex.stage.code2wav"])
        self.assertNotIn("omniduplex.request_id", tracer.spans[0].attrs)
        self.assertEqual(tracer.spans[1].start, 1_500_000_000)
        self.assertEqual(tracer.spans[1].end_ns, 1_800_000_000)
        self.assertAlmostEqual(instruments["asr_to_text"].records[0][0], 300)
        # Talker submit predates the first observed LLM output in this fixture;
        # never fabricate a negative handoff duration.
        self.assertEqual(instruments["handoff"].records, [])
        self.assertEqual(instruments["requests"].records[0][1], {"outcome": "closed", "pipeline": "cascade"})

    def test_aura_pipeline_label_and_no_fake_asr(self):
        tracer = FakeTracer()
        instruments = {"requests": FakeInstrument(), "first": FakeInstrument(),
                       "asr_to_text": FakeInstrument()}
        rows = {"1": {"omni_observed_submit_ms": 0, "omni_observed_first_ms": 10,
                      "omni_observed_finish_ms": 20}}
        with patch.object(telemetry, "_tracer", tracer), patch.object(telemetry, "_instruments", instruments):
            telemetry._emit_snapshot("private", rows, 10, 10, 1_000_000_000,
                                     {"asr": 0, "llm": 1, "talker": 2, "code2wav": 3},
                                     "completed", ("text",), pipeline="aura")
        self.assertEqual(tracer.spans[0].attrs["omniduplex.pipeline"], "aura")
        self.assertEqual(instruments["requests"].records[0][1],
                         {"outcome": "completed", "pipeline": "aura"})
        self.assertEqual([span.name for span in tracer.spans],
                         ["omniduplex.request", "omniduplex.stage.llm"])
        self.assertEqual(instruments["asr_to_text"].records, [])
        self.assertEqual(instruments["first"].records[0][1],
                         {"stage": "llm", "pipeline": "aura"})

    def test_incomplete_stage_is_not_fabricated(self):
        tracer = FakeTracer()
        rows = {"0": {"omni_observed_submit_ms": 100},
                "1": {"omni_observed_submit_ms": 200,
                      "omni_observed_first_ms": 250,
                      "omni_observed_last_ms": 280}}
        with patch.object(telemetry, "_tracer", tracer), \
             patch.object(telemetry, "_instruments", {}):
            telemetry._emit_snapshot("secret", rows, 10, 9, 1_000_000_000,
                                     {"asr": 0, "llm": 1}, "session_closed", ())
        self.assertEqual([s.name for s in tracer.spans],
                         ["omniduplex.request", "omniduplex.stage.llm"])
        self.assertFalse(tracer.spans[1].attrs["omniduplex.stage.complete"])

    def test_mcp_disabled_preserves_function(self):
        @telemetry.trace_mcp_rpc
        async def rpc(cfg, operation):
            return "ok"
        with patch.object(telemetry, "_tracer", None):
            self.assertEqual(asyncio.run(rpc({"label": "test"}, "list")), "ok")

    def test_real_sdk_parentage_and_mcp_outcomes(self):
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor
        from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
        from opentelemetry.sdk.trace.sampling import ALWAYS_ON, ALWAYS_OFF
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import InMemoryMetricReader
        from opentelemetry.trace import StatusCode

        for sampler in (ALWAYS_ON, ALWAYS_OFF):
            with self.subTest(sampler=sampler):
                exporter = InMemorySpanExporter()
                provider = TracerProvider(sampler=sampler)
                provider.add_span_processor(SimpleSpanProcessor(exporter))
                reader = InMemoryMetricReader()
                meters = MeterProvider(metric_readers=[reader])
                meter = meters.get_meter("test")
                instruments = {"requests": meter.create_counter("requests"),
                               "first": meter.create_histogram("first", unit="ms"),
                               "mcp": meter.create_histogram("mcp", unit="ms")}

                @telemetry.trace_mcp_rpc
                async def rpc(cfg, operation, *args):
                    if operation == "call":
                        return SimpleNamespace(is_error=True)
                    raise asyncio.CancelledError()

                try:
                    with patch.object(telemetry, "_tracer", provider.get_tracer("test")), patch.object(telemetry, "_instruments", instruments):
                        telemetry._emit_snapshot("private", {
                            "0": {"omni_observed_submit_ms": 0,
                                  "omni_observed_first_ms": 20},
                        }, 10, 10.1, 1_000_000_000, {"asr": 0}, "closed", ())
                        asyncio.run(rpc({"label": "test"}, "call", "tool", {"secret": "hidden"}))
                        with self.assertRaises(asyncio.CancelledError):
                            asyncio.run(rpc({"label": "test"}, "list"))
                    data = reader.get_metrics_data()
                    metrics = {m.name: m for r in data.resource_metrics
                               for scope in r.scope_metrics for m in scope.metrics}
                    self.assertEqual(metrics["first"].data.data_points[0].count, 1)
                    self.assertEqual({p.attributes["outcome"] for p in
                                      metrics["mcp"].data.data_points},
                                     {"tool_error", "cancelled"})
                    spans = exporter.get_finished_spans()
                    if sampler is ALWAYS_OFF:
                        self.assertEqual(spans, ())
                    else:
                        by_name = {s.name: s for s in spans}
                        root = by_name["omniduplex.request"]
                        stage = by_name["omniduplex.stage.asr"]
                        self.assertEqual(stage.parent.span_id, root.context.span_id)
                        self.assertEqual(stage.context.trace_id, root.context.trace_id)
                        self.assertLessEqual(root.start_time, stage.start_time)
                        self.assertFalse(stage.attributes["omniduplex.stage.complete"])
                        self.assertEqual(by_name["omniduplex.mcp.call"].status.status_code,
                                         StatusCode.ERROR)
                        self.assertNotIn("hidden", str([s.attributes for s in spans]))
                finally:
                    provider.shutdown()
                    meters.shutdown()

    def test_sample_ratio_validation(self):
        with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "1",
                                     "OMNI_OTEL_SAMPLE_RATIO": "2"}):
            with self.assertRaisesRegex(ValueError, "OMNI_OTEL_SAMPLE_RATIO"):
                telemetry.configure()


if __name__ == "__main__":
    unittest.main()
