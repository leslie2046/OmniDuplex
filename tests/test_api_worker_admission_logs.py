"""Keep internal admission accounting and worker lifecycle independent of OTLP."""
import os
import unittest
from unittest.mock import Mock, patch

from omniduplex_native.api_capacity import Admission
from omniduplex_native import otel_logs


class AdmissionTests(unittest.TestCase):
    def test_internal_counters_preserved(self):
        admission = Admission(2)
        admission.try_acquire()
        admission.try_acquire()
        admission.try_acquire()
        admission.release()
        self.assertEqual(admission.snapshot(), {"limit": 2, "active": 1, "available": 1,
                         "accepted": 2, "rejected": 1, "released": 1, "saturated": False})


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_disabled_never_initializes_log_exporter(self):
        with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "0"}), patch.object(
                otel_logs, "_make_exporter") as configure:
            async with otel_logs.worker_lifespan("asr")(None):
                configure.assert_not_called()

    async def test_enabled_worker_logs_and_bounded_shutdown(self):
        with patch.object(otel_logs, "configure", return_value=True) as configure, patch.object(
                otel_logs, "emit") as emit, patch.object(otel_logs, "shutdown") as shutdown:
            async with otel_logs.worker_lifespan("llm")(None):
                configure.assert_called_once_with("llm")
                emit.assert_called_once_with("llm", "runtime.started")
                shutdown.assert_not_called()
            shutdown.assert_called_once_with("llm")

    async def test_exporter_failure_does_not_block_worker(self):
        with patch.dict(os.environ, {"OMNI_OTEL_ENABLED": "1",
                "OTEL_EXPORTER_OTLP_PROTOCOL": "http/protobuf"}), patch.object(
                otel_logs, "_make_exporter", side_effect=RuntimeError("private data")), patch.object(
                otel_logs, "_sinks", {}):
            with self.assertLogs(otel_logs.__name__, level="WARNING") as output:
                async with otel_logs.worker_lifespan("asr")(None):
                    pass
            self.assertNotIn("private data", repr(output.output))
