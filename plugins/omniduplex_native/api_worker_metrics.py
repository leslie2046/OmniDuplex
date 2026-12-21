"""Independent opt-in metrics for CPU API workers; no request content."""
import asyncio
from contextlib import asynccontextmanager
import logging
import os

from omniduplex_native import otel_logs
from omniduplex_native.api_rpc_trace import configure_worker_tracing

logger = logging.getLogger(__name__)


def worker_lifespan(kind, admission, requests=None):
    @asynccontextmanager
    async def lifespan(app):
        provider = None
        trace_provider = None
        if os.getenv("OMNI_OTEL_ENABLED", "0").lower() in {"1", "true", "yes"}:
            try:
                provider = configure(kind, admission) if requests is None else configure(kind, admission, requests)
            except Exception:
                logger.warning("API worker metric export initialization failed")
            if requests is not None:
                try:
                    trace_provider = configure_worker_tracing(kind, requests.tracing)
                except Exception:
                    logger.warning("API worker trace export initialization failed")
        logs = otel_logs.configure(kind)
        if logs:
            otel_logs.emit(kind, "runtime.started")
        try:
            yield
        finally:
            if logs:
                await asyncio.to_thread(otel_logs.shutdown, kind)
            if requests is not None:
                requests.detach()
                requests.tracing.detach()
            if provider is not None:
                # Exporter shutdown must not block the worker event loop.
                try:
                    await asyncio.to_thread(provider.shutdown, timeout_millis=3000)
                except Exception:
                    logger.warning("API worker metric export shutdown failed")
            if trace_provider is not None:
                try:
                    await asyncio.to_thread(trace_provider.shutdown)
                except Exception:
                    logger.warning("API worker trace export shutdown failed")
    return lifespan


def configure(kind, admission, requests=None):
    if kind not in ("asr", "llm"):
        raise ValueError("Invalid API worker kind")
    if os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf") != "http/protobuf":
        raise ValueError("API worker metrics require OTLP HTTP/protobuf")
    from opentelemetry.metrics import Observation
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter

    resource = Resource.create({
        "service.name": "omniduplex-" + kind + "-api",
        "service.version": "0.34.0-native",
        "omniduplex.observation": "api_worker",
    })
    reader = PeriodicExportingMetricReader(
        OTLPMetricExporter(timeout=3), export_interval_millis=15000)
    provider = MeterProvider(resource=resource, metric_readers=[reader])
    try:
        meter = provider.get_meter("omniduplex.api_worker", "1")
        register(meter, admission, kind, Observation)
        if requests is not None:
            requests.attach(meter, kind)
    except Exception:
        provider.shutdown(timeout_millis=3000)
        raise
    return provider


def register(meter, admission, kind, observation):
    """Use only process-wide bounded numeric counters; never user labels."""
    def callback(key):
        def observe(options):
            return [observation(admission.snapshot()[key], {"stage": kind})]
        return observe

    for key in ("limit", "active", "available"):
        meter.create_observable_gauge("omniduplex.api_worker." + key,
            callbacks=[callback(key)], unit="{request}")
    for key in ("accepted", "rejected", "released"):
        meter.create_observable_counter("omniduplex.api_worker." + key,
            callbacks=[callback(key)], unit="{request}")
