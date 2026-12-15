import asyncio
import base64
import os
import struct
import unittest
from unittest.mock import Mock, patch

import httpx

from omniduplex_native.api_asr import ApiASRError, ApiASRTimeout
from omniduplex_native.api_asr_worker import create_app as asr_app
from omniduplex_native.api_llm import ApiLLMOutput, ApiLLMTimeout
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
            rows = {}
            for resource in reader.get_metrics_data().resource_metrics:
                for scope in resource.scope_metrics:
                    for metric in scope.metrics:
                        rows[metric.name.split(".")[-1]] = metric.data.data_points
            self.assertEqual(len(rows["requests"]), 2)
            self.assertEqual(len(rows["request_duration"]), 2)
            self.assertEqual(len(rows["first_text"]), 1)
            self.assertEqual(rows["first_text"][0].sum, 100)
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
                (ApiASRTimeout("timeout"), "timeout", 504)):
            async def transcribe(config, wav):
                if isinstance(result, Exception):
                    raise result
                return result
            with patch.object(RequestMetrics, "record") as record:
                app = asr_app(Resolver(), transcribe)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                              base_url="http://worker") as client:
                    response = await client.post("/transcribe", json={"route": route, "audio": audio})
                    self.assertEqual(response.status_code, code)
                record.assert_called_once()
                self.assertEqual(record.call_args.args[0], outcome)
                self.assertIsNone(record.call_args.args[2])

    async def test_llm_outcomes_and_first_text(self):
        for result, outcome in (("hello", "success"), (ApiLLMTimeout("timeout"), "timeout"),
                                (RuntimeError("private"), "failed")):
            async def stream(config, messages, **kwargs):
                if isinstance(result, Exception):
                    raise result
                yield ApiLLMOutput(result)
                yield ApiLLMOutput(result, finish_reason="stop")
            with patch.object(RequestMetrics, "record") as record:
                app = llm_app(object(), stream)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                              base_url="http://worker") as client:
                    response = await client.post("/generate", json={
                        "messages": [{"role": "user", "content": "hello"}], "tools": []})
                    self.assertEqual(response.status_code, 200)
                record.assert_called_once()
                status, duration, first = record.call_args.args
                self.assertEqual(status, outcome)
                if outcome == "success":
                    self.assertLessEqual(first, duration)
                else:
                    self.assertIsNone(first)
                self.assertNotIn("private", response.text)
