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
        metrics = RequestMetrics("llm")
        with patch("omniduplex_native.api_request_metrics.perf_counter",
                   side_effect=[10, 10.125, 10.5]), patch(
                "omniduplex_native.otel_logs.emit") as emit:
            obs = metrics.begin()
            obs.visible_text()
            obs.visible_text()
            obs.finish("success")
            obs.finish("failed")
        self.assertEqual(obs.first, 125)
        self.assertEqual(obs.duration_ms, 500)
        self.assertEqual(obs.outcome, "success")
        emit.assert_called_once_with("llm", "request.finished", outcome="success", duration_ms=500)

    def test_phase_boundaries_and_terminal_deduplication(self):
        metrics = RequestMetrics("llm")
        with patch("omniduplex_native.otel_logs.emit") as emit, patch(
                "omniduplex_native.api_request_metrics.perf_counter",
                side_effect=[10, 10.125, 10.25, 10.75, 11]):
            obs = metrics.begin()
            with obs.phase("provider_total"):
                obs.visible_text()
            obs.finish("success")
            obs.finish("failed")
        self.assertEqual(obs.phases, {
            "provider_total": 625, "provider_first_text": 125, "provider_after_first_text": 500})
        self.assertEqual(obs.duration_ms, 1000)
        emit.assert_called_once_with("llm", "request.finished", outcome="success", duration_ms=1000)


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
            observations = []
            original = RequestMetrics.begin
            def capture(metrics):
                observation = original(metrics)
                observations.append(observation)
                return observation
            with patch.object(RequestMetrics, "begin", autospec=True, side_effect=capture):
                app = asr_app(Resolver(), transcribe)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                              base_url="http://worker") as client:
                    response = await client.post("/transcribe", json={"route": route, "audio": audio})
                    self.assertEqual(response.status_code, code)
                obs, = observations
                self.assertEqual(obs.outcome, outcome)
                self.assertIsNone(obs.first)
                self.assertEqual(set(obs.phases),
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
            observations = []
            original = RequestMetrics.begin
            def capture(metrics):
                observation = original(metrics)
                observations.append(observation)
                return observation
            with patch.object(RequestMetrics, "begin", autospec=True, side_effect=capture):
                app = llm_app(resolver, stream)
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                              base_url="http://worker") as client:
                    response = await client.post("/generate", json={
                        "messages": [{"role": "user", "content": "hello"}], "tools": [], "route": route})
                    self.assertEqual(response.status_code, 200)
                obs, = observations
                duration, first = obs.duration_ms, obs.first
                self.assertEqual(obs.outcome, outcome)
                if outcome == "success":
                    self.assertLessEqual(first, duration)
                else:
                    self.assertIsNone(first)
                self.assertNotIn("private", response.text)
                expected = {"request_parse", "route_resolve", "provider_total"}
                if outcome == "success":
                    expected.update({"provider_first_text", "provider_after_first_text"})
                self.assertEqual(set(obs.phases), expected)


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
