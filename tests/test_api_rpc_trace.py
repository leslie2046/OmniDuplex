import asyncio
import base64
from contextlib import aclosing
import os
import struct
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from omniduplex_native import telemetry
from omniduplex_native.api_asr_worker import create_app as asr_app, recognize
from omniduplex_native.api_llm import ApiLLMOutput
from omniduplex_native.api_worker import create_app as llm_app, WorkerEndpoint, stream_worker
from omniduplex_native.api_rpc_trace import (
    WorkerTracing, valid_traceparent, trace_head_stream,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import ALWAYS_ON, ALWAYS_OFF, ParentBased
from opentelemetry.trace import SpanKind


class RpcTraceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.head_exporter = InMemorySpanExporter()
        self.worker_exporter = InMemorySpanExporter()
        self.head = TracerProvider(sampler=ALWAYS_ON)
        self.worker = TracerProvider(sampler=ParentBased(ALWAYS_ON))
        for provider, exporter in ((self.head, self.head_exporter),
                                   (self.worker, self.worker_exporter)):
            provider.add_span_processor(SimpleSpanProcessor(exporter))
            self.addCleanup(provider.shutdown)
        self.tracer = self.head.get_tracer("head-test")

    def configure_worker(self, kind, tracing):
        tracing.attach(self.worker.get_tracer("worker-test"))
        return Mock()

    def check_parentage(self, kind, outcome="success"):
        head, = self.head_exporter.get_finished_spans()
        worker, = self.worker_exporter.get_finished_spans()
        self.assertEqual(head.name, "omniduplex.api_rpc." + kind)
        self.assertEqual(worker.name, "omniduplex.api_worker." + kind)
        self.assertEqual(head.kind, SpanKind.CLIENT)
        self.assertEqual(worker.kind, SpanKind.SERVER)
        self.assertEqual(worker.context.trace_id, head.context.trace_id)
        self.assertEqual(worker.parent.span_id, head.context.span_id)
        self.assertTrue(worker.parent.is_remote)
        self.assertEqual(worker.attributes["omniduplex.outcome"], outcome)
        self.assertNotIn("private", str((head.attributes, worker.attributes)))
        return worker

    async def test_asr_real_head_to_worker_transport(self):
        class Resolver:
            async def select(self, route):
                return object()

        async def transcribe(config, wav):
            return "private transcript"

        app = asr_app(Resolver(), transcribe)
        route = {"route": "oda_" + "a" * 60, "connection_ref": "asr:pm_one", "model_id": "asr"}
        audio = base64.b64encode(struct.pack("<f", 0)).decode()
        with patch.object(telemetry, "_tracer", self.tracer), patch.dict(os.environ, {
                "OMNI_OTEL_ENABLED": "1"}), patch(
                "omniduplex_native.api_worker_metrics.configure", return_value=Mock()), patch(
                "omniduplex_native.api_worker_metrics.configure_worker_tracing", self.configure_worker):
            async with app.router.lifespan_context(app):
                result = await recognize(route, audio, transport=httpx.ASGITransport(app=app))
        self.assertEqual(result, "private transcript")
        worker = self.check_parentage("asr")
        self.assertIn("omniduplex.phase.provider_total_ms", worker.attributes)

    async def test_llm_real_head_to_worker_transport(self):
        route = {"route": "odm_" + "a" * 60, "connection_ref": "model:pm_one", "model_id": "llm"}

        async def stream(config, messages, **kwargs):
            yield ApiLLMOutput("private text")
            yield ApiLLMOutput("private text", finish_reason="stop")

        resolver = Mock(select=AsyncMock(return_value=object()))
        app = llm_app(resolver, stream)
        original = httpx.AsyncClient

        def client(**kwargs):
            kwargs["transport"] = httpx.ASGITransport(app=app)
            return original(**kwargs)

        with patch.object(telemetry, "_tracer", self.tracer), patch.dict(os.environ, {
                "OMNI_OTEL_ENABLED": "1"}), patch(
                "omniduplex_native.api_worker_metrics.configure", return_value=Mock()), patch(
                "omniduplex_native.api_worker_metrics.configure_worker_tracing", self.configure_worker), patch(
                "omniduplex_native.api_worker.httpx.AsyncClient", client):
            async with app.router.lifespan_context(app):
                results = [item async for item in stream_worker(WorkerEndpoint("/unused", 1),
                    [{"role": "user", "content": "private prompt"}], route=route)]
        self.assertEqual(results[-1].finish_reason, "stop")
        worker = self.check_parentage("llm")
        self.assertIn("omniduplex.first_text_ms", worker.attributes)

    async def test_head_early_close_retires_span_and_stream(self):
        released = asyncio.Event()

        @trace_head_stream("llm")
        async def stream(*, _trace_headers):
            self.assertEqual(set(_trace_headers), {"traceparent"})
            try:
                yield ApiLLMOutput("private text")
                await asyncio.Event().wait()
            finally:
                released.set()

        with patch.object(telemetry, "_tracer", self.tracer):
            async with aclosing(stream()) as output:
                await anext(output)
        self.assertTrue(released.is_set())
        span, = self.head_exporter.get_finished_spans()
        self.assertEqual(span.attributes["omniduplex.outcome"], "cancelled")

    async def test_disabled_head_does_not_add_headers(self):
        @trace_head_stream("llm")
        async def stream(*, _trace_headers):
            self.assertEqual(_trace_headers, {})
            yield ApiLLMOutput("ok", finish_reason="stop")
        with patch.object(telemetry, "_tracer", None):
            self.assertEqual(len([o async for o in stream()]), 1)
        self.assertEqual(self.head_exporter.get_finished_spans(), ())

    def test_trace_flags_are_not_a_boolean(self):
        prefix = "00-" + "a" * 32 + "-" + "b" * 16 + "-"
        # Both legacy sampled/unsampled flags and the random-trace-id bit
        # used by newer SDKs must preserve the remote parent.
        tracing = WorkerTracing()
        tracing.attach(self.worker.get_tracer("test"))
        for flags, sampled in (("00", False), ("01", True),
                               ("02", False), ("03", True)):
            with self.subTest(flags=flags):
                value = prefix + flags
                self.assertEqual(valid_traceparent([value]), value)
                span = tracing.start("asr", [value])
                self.assertEqual(span.get_span_context().trace_id, int("a" * 32, 16))
                self.assertEqual(span.is_recording(), sampled)
                span.end()
        for flags in ("", "0", "gg", "001", "0A"):
            self.assertIsNone(valid_traceparent([prefix + flags]))
        # Reserved bits are permitted by the wire format.
        self.assertEqual(valid_traceparent([prefix + "80"]), prefix + "80")

    def test_parent_validation_and_sampling(self):
        valid = "00-" + "a" * 32 + "-" + "b" * 16 + "-00"
        self.assertEqual(valid_traceparent([valid]), valid)
        for invalid in ([], [valid, valid], [valid.upper()], [valid + "-extra"],
                        ["00-" + "0" * 32 + "-" + "b" * 16 + "-01"],
                        ["00-" + "a" * 32 + "-" + "0" * 16 + "-01"]):
            self.assertIsNone(valid_traceparent(invalid))
        tracing = WorkerTracing()
        tracing.attach(self.worker.get_tracer("test"))
        span = tracing.start("asr", [valid])
        self.assertFalse(span.is_recording())
        span.end()
        self.assertEqual(self.worker_exporter.get_finished_spans(), ())
        span = tracing.start("asr", [valid, valid])
        span.end()
        root, = self.worker_exporter.get_finished_spans()
        self.assertIsNone(root.parent)
