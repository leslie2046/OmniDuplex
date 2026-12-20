import asyncio
import base64
import os
import struct
import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from omniduplex_native.api_asr import (ApiASRError, ApiASRTimeout, ApiASRRateLimited,
    ApiASRNetworkError, ApiASRProtocolError, ASRConfig, transcribe)
from omniduplex_native.api_asr_worker import create_app as asr_app
from omniduplex_native.api_llm import (ApiLLMOutput, ApiLLMTimeout, ApiLLMRateLimited,
    ApiLLMNetworkError, ApiLLMProtocolError, ApiLLMConfig, stream_chat)
from omniduplex_native.api_worker import create_app as llm_app
from omniduplex_native.api_request_metrics import RequestMetrics


class RequestMetricTests(unittest.TestCase):
    def test_once_and_first_text(self):
        meter = Mock()
        metrics = RequestMetrics()
        metrics.attach(meter, "llm")
        with patch("omniduplex_native.api_request_metrics.perf_counter",
                   side_effect=[10, 10.125, 10.5]):
            obs = metrics.begin()
            obs.visible_text()
            obs.visible_text()
            obs.finish("success")
            obs.finish("failed")
        labels = {"stage": "llm", "outcome": "success"}
        meter.create_counter.return_value.add.assert_called_once_with(1, labels)
        calls = meter.create_histogram.return_value.record.call_args_list
        self.assertEqual([c.args for c in calls], [(500, labels), (125, labels)])

    def test_phase_boundaries_and_terminal_deduplication(self):
        metrics = RequestMetrics()
        with patch.object(metrics, "record_phase") as phase, patch.object(metrics, "record"), patch(
                "omniduplex_native.api_request_metrics.perf_counter",
                side_effect=[10, 10.125, 10.25, 10.75, 11]):
            obs = metrics.begin()
            with obs.phase("provider_total"):
                obs.visible_text()
            obs.finish("success")
            obs.finish("failed")
        self.assertEqual([c.args for c in phase.call_args_list], [
            ("provider_total", "success", 625),
            ("provider_first_text", "success", 125),
            ("provider_after_first_text", "success", 500),
        ])

    def test_sdk_histograms_and_labels(self):
        from opentelemetry.sdk.metrics import MeterProvider
        from opentelemetry.sdk.metrics.export import InMemoryMetricReader
        reader = InMemoryMetricReader()
        provider = MeterProvider(metric_readers=[reader])
        try:
            metrics = RequestMetrics()
            metrics.attach(provider.get_meter("test"), "llm")
            metrics.record("success", 300, 100)
            metrics.record("cancelled", 400, None)
            metrics.record_phase("route_resolve", "success", 25)
            rows = {}
            for resource in reader.get_metrics_data().resource_metrics:
                for scope in resource.scope_metrics:
                    for metric in scope.metrics:
                        rows[metric.name.split(".")[-1]] = metric.data.data_points
            self.assertEqual(len(rows["requests"]), 2)
            self.assertEqual(len(rows["request_duration"]), 2)
            self.assertEqual(len(rows["first_text"]), 1)
            self.assertEqual(rows["first_text"][0].sum, 100)
            self.assertEqual(rows["phase_duration"][0].sum, 25)
            self.assertEqual(dict(rows["phase_duration"][0].attributes),
                             {"stage": "llm", "outcome": "success", "phase": "route_resolve"})
            self.assertEqual(dict(rows["first_text"][0].attributes),
                             {"stage": "llm", "outcome": "success"})
        finally:
            provider.shutdown()


class WorkerOutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def test_asr_outcomes(self):
        route = {"route": "oda_" + "a"*60, "connection_ref": "asr:pm_one", "model_id": "asr"}
        audio = base64.b64encode(struct.pack("<f", 0)).decode()

        class Resolver:
            async def select(self, route):
                return object()

        for result, outcome, code in (("hello", "success", 200), ("", "empty", 200),
                (ApiASRError("failed"), "failed", 502),
                (ApiASRTimeout("timeout"), "timeout", 504),
                (ApiASRRateLimited("limited"), "rate_limited", 502),
                (ApiASRNetworkError("network"), "network_error", 502),
                (ApiASRProtocolError("protocol"), "protocol_error", 502)):
            async def transcribe(config, wav):
                if isinstance(result, Exception):
                    raise result
                return result
            with patch.object(RequestMetrics, "record") as record, patch.object(RequestMetrics, "record_phase") as phase:
                app = asr_app(Resolver(), transcribe)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                              base_url="http://worker") as client:
                    response = await client.post("/transcribe", json={"route": route, "audio": audio})
                    self.assertEqual(response.status_code, code)
                record.assert_called_once()
                self.assertEqual(record.call_args.args[0], outcome)
                self.assertIsNone(record.call_args.args[2])
                self.assertEqual({c.args[0] for c in phase.call_args_list},
                                 {"request_parse", "audio_encode", "route_resolve", "provider_total"})

    async def test_llm_outcomes_and_first_text(self):
        route = {"route": "odm_" + "a" * 60, "connection_ref": "model:pm_one", "model_id": "llm"}
        resolver = Mock(select=AsyncMock(return_value=object()))
        for result, outcome in (("hello", "success"), (ApiLLMTimeout("timeout"), "timeout"),
                                (RuntimeError("private"), "failed"),
                                (ApiLLMRateLimited("limited"), "rate_limited"),
                                (ApiLLMNetworkError("network"), "network_error"),
                                (ApiLLMProtocolError("protocol"), "protocol_error")):
            async def stream(config, messages, **kwargs):
                if isinstance(result, Exception):
                    raise result
                yield ApiLLMOutput(result)
                yield ApiLLMOutput(result, finish_reason="stop")
            with patch.object(RequestMetrics, "record") as record, patch.object(RequestMetrics, "record_phase") as phase:
                app = llm_app(resolver, stream)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                              base_url="http://worker") as client:
                    response = await client.post("/generate", json={
                        "messages": [{"role": "user", "content": "hello"}], "tools": [], "route": route})
                    self.assertEqual(response.status_code, 200)
                record.assert_called_once()
                status, duration, first = record.call_args.args
                self.assertEqual(status, outcome)
                if outcome == "success":
                    self.assertLessEqual(first, duration)
                else:
                    self.assertIsNone(first)
                self.assertNotIn("private", response.text)
                expected = {"request_parse", "route_resolve", "provider_total"}
                if outcome == "success":
                    expected.update({"provider_first_text", "provider_after_first_text"})
                self.assertEqual({c.args[0] for c in phase.call_args_list}, expected)


class ProviderClassificationTests(unittest.IsolatedAsyncioTestCase):
    async def test_asr_provider_errors(self):
        config = ASRConfig("vllm", "http://localhost:8000/v1", "asr")
        for result, expected in (
                (httpx.Response(429, text="private upstream body"), ApiASRRateLimited),
                (httpx.ConnectError("private address"), ApiASRNetworkError),
                (httpx.Response(200, text="invalid JSON"), ApiASRProtocolError)):
            def handle(request):
                if isinstance(result, Exception):
                    raise result
                return result
            with self.assertRaises(expected) as error:
                await transcribe(config, b"wav", transport=httpx.MockTransport(handle))
            self.assertNotIn("private", str(error.exception))

    async def test_llm_provider_errors(self):
        config = ApiLLMConfig("http://localhost:8000/v1", "llm")
        for result, expected in (
                (httpx.Response(429, text="private upstream body"), ApiLLMRateLimited),
                (httpx.ConnectError("private address"), ApiLLMNetworkError),
                (httpx.Response(200, text="data: {invalid json}\n\n"), ApiLLMProtocolError)):
            def handle(request):
                if isinstance(result, Exception):
                    raise result
                return result
            async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
                with self.assertRaises(expected) as error:
                    async for _ in stream_chat(config, [{"role": "user", "content": "hello"}],
                                               client=client):
                        pass
            self.assertNotIn("private", str(error.exception))
