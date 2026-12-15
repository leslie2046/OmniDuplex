import os
import unittest
from unittest.mock import Mock, patch

from omniduplex_native.api_capacity import Admission
from omniduplex_native.api_worker_metrics import register, worker_lifespan


class MetricTests(unittest.TestCase):
    def test_registered_metrics_are_bounded_and_content_free(self):
        admission = Admission(2)
        meter = Mock()
        register(meter, admission, "asr", lambda value, attrs: (value, attrs))
        instruments = {}
        for method in (meter.create_observable_gauge, meter.create_observable_counter):
            for call in method.call_args_list:
                instruments[call.args[0].split(".")[-1]] = call.kwargs["callbacks"][0]
        self.assertEqual(set(instruments), {
            "limit", "active", "available", "accepted", "rejected", "released"})
        admission.try_acquire()
        admission.try_acquire()
        admission.try_acquire()
        admission.release()
        expected = {"limit": 2, "active": 1, "available": 1,
                    "accepted": 2, "rejected": 1, "released": 1}
        for name, value in expected.items():
            self.assertEqual(instruments[name](None), [(value, {"stage": "asr"})])


class MetricLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_never_initializes_exporter(self):
        with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "0"}), patch(
                "omniduplex_native.api_worker_metrics.configure") as configure:
            async with worker_lifespan("asr", Admission(1))(None):
                configure.assert_not_called()

    async def test_enabled_provider_shutdown(self):
        provider = Mock()
        with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "1"}), patch(
                "omniduplex_native.api_worker_metrics.configure", return_value=provider) as configure:
            admission = Admission(1)
            async with worker_lifespan("llm", admission)(None):
                configure.assert_called_once_with("llm", admission)
                provider.shutdown.assert_not_called()
            provider.shutdown.assert_called_once_with(timeout_millis=3000)

    async def test_exporter_failure_does_not_block_worker(self):
        with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "1"}), patch(
                "omniduplex_native.api_worker_metrics.configure", side_effect=RuntimeError):
            with self.assertLogs("omniduplex_native.api_worker_metrics", level="WARNING"):
                async with worker_lifespan("asr", Admission(1))(None):
                    pass
