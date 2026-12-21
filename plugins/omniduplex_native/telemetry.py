"""Opt-in OpenTelemetry for request-local native Cascade timings.

Export only after request retirement; never block a token/audio observer on OTLP.
Stage intervals are head-orchestrator observations, not GPU execution spans.
No prompts, transcripts, audio, credentials, URLs, or tool arguments are exported.
"""
import asyncio
from functools import wraps
import logging
import math
import os
import time

from omniduplex_native import otel_logs

logger = logging.getLogger(__name__)
_tracer = None
_instruments = {}
_configured_pid = None


def enabled():
    return os.getenv("OMNI_OTEL_ENABLED", "0").lower() in {"1", "true", "yes"}


def configure(*, head=True):
    """One async-exporting provider in the head; no duplicate worker exporters."""
    global _tracer, _instruments, _configured_pid
    if not enabled() or not head:
        return False
    if _configured_pid == os.getpid():
        return True
    if os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf") != "http/protobuf":
        raise ValueError("OmniDuplex OTLP exporter supports http/protobuf only")
    fraction = float(os.getenv("OMNI_OTEL_SAMPLE_RATIO", "1"))
    if not math.isfinite(fraction) or not 0 <= fraction <= 1:
        raise ValueError("OMNI_OTEL_SAMPLE_RATIO must be between 0 and 1")

    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.metrics.view import View, ExplicitBucketHistogramAggregation

    resource = Resource.create({
        "service.name": os.getenv("OMNI_OTEL_SERVICE_NAME")
                        or os.getenv("OTEL_SERVICE_NAME", "omniduplex-head"),
        "service.version": "0.34.0-native",
        "omniduplex.observation": "orchestrator",
    })
    provider = TracerProvider(resource=resource,
                              sampler=ParentBased(TraceIdRatioBased(fraction)))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    latency_buckets = (5, 10, 20, 40, 60, 80, 100, 150, 200, 300, 500,
                       750, 1000, 1500, 2000, 3000, 5000, 10000, 30000, 60000)
    latency_names = ("stage.first_output", "stage.observed_duration",
                     "turn.asr_to_first_text", "turn.asr_to_first_pcm",
                     "handoff.llm_to_talker", "mcp.duration")
    views = [View(instrument_name="omniduplex." + name,
                  aggregation=ExplicitBucketHistogramAggregation(latency_buckets))
             for name in latency_names]
    views.append(View(instrument_name="omniduplex.llm.tokens",
                      aggregation=ExplicitBucketHistogramAggregation(
                          (1, 8, 16, 32, 64, 128, 256, 512, 1024, 2048, 4096, 8192, 16384))))
    meter_provider = MeterProvider(resource=resource, views=views, metric_readers=[
        PeriodicExportingMetricReader(OTLPMetricExporter(), export_interval_millis=15000)
    ])
    meter = meter_provider.get_meter("omniduplex.native", "1")
    _instruments = {
        "requests": meter.create_counter("omniduplex.requests", unit="{request}"),
        "first": meter.create_histogram("omniduplex.stage.first_output", unit="ms"),
        "duration": meter.create_histogram("omniduplex.stage.observed_duration", unit="ms"),
        "asr_to_text": meter.create_histogram("omniduplex.turn.asr_to_first_text", unit="ms"),
        "asr_to_pcm": meter.create_histogram("omniduplex.turn.asr_to_first_pcm", unit="ms"),
        "handoff": meter.create_histogram("omniduplex.handoff.llm_to_talker", unit="ms"),
        "tokens": meter.create_histogram("omniduplex.llm.tokens", unit="{token}"),
        "mcp": meter.create_histogram("omniduplex.mcp.duration", unit="ms"),
    }
    _tracer = provider.get_tracer("omniduplex.native", "1")
    _configured_pid = os.getpid()
    logger.info("OmniDuplex OTLP HTTP trace/metric export enabled (sample_ratio=%s)", fraction)
    return True


def _value(row, name):
    value = row.get(name)
    return (float(value) if isinstance(value, (int, float))
            and not isinstance(value, bool) and math.isfinite(value) and value >= 0
            else None)


def _record(key, value, attrs=None):
    instrument = _instruments.get(key)
    if instrument is not None and value is not None and math.isfinite(value) and value >= 0:
        instrument.record(value, attrs or {})


def emit_request(request_id, timing, *, started_perf, started_ns, roles, outcome,
                 modalities=(), pipeline="cascade"):
    """Produce one complete trace at the native request lifecycle boundary."""
    duration = ((time.perf_counter() - started_perf) * 1000
                if type(started_perf) in (int, float) else None)
    otel_logs.emit(pipeline, "request.finished", outcome=outcome, duration_ms=duration)
    if _tracer is None and not _instruments:
        return
    try:
        snapshot = (timing.codec_snapshot(request_id, roles["talker"], roles["code2wav"])
                    if timing.origin is not None and "talker" in roles and "code2wav" in roles
                    else timing.snapshot())
        _emit_snapshot(request_id, snapshot, timing.origin, started_perf, started_ns,
                       roles, outcome, modalities, pipeline=pipeline)
    except Exception:
        # Telemetry must never change request/session behavior.
        logger.exception("OmniDuplex telemetry export failed")


def _emit_snapshot(request_id, rows, origin, started_perf, started_ns,
                   roles, outcome, modalities, *, pipeline="cascade"):
    """Internal seam used by the no-network regression tests."""
    now_ns = started_ns + int(max(0, time.perf_counter() - started_perf) * 1_000_000_000)
    attrs = {"omniduplex.pipeline": pipeline, "omniduplex.outcome": outcome,
             "omniduplex.stage_count": len(rows),
             "omniduplex.audio_requested": "audio" in modalities}
    if os.getenv("OMNI_OTEL_INCLUDE_REQUEST_ID", "0") == "1":
        attrs["omniduplex.request_id"] = str(request_id)
    counter = _instruments.get("requests")
    if counter is not None:
        counter.add(1, {"outcome": outcome, "pipeline": pipeline})
    if _tracer is None:
        return

    def stamp(ms):
        if origin is None or ms is None:
            return None
        return (started_ns + int((origin - started_perf) * 1_000_000_000)
                + int(ms * 1_000_000))

    # Submission may precede creation of the projection state.
    root_start = min(started_ns, stamp(0) if origin is not None else started_ns)
    root = _tracer.start_span("omniduplex.request", attributes=attrs,
                              start_time=root_start)
    try:
        from opentelemetry import trace
        parent = trace.set_span_in_context(root)
        inverse_roles = {str(sid): role for role, sid in roles.items() if sid is not None}
        for sid, row in sorted(rows.items(), key=lambda entry: int(entry[0])):
            stage = inverse_roles.get(str(sid), "unknown")
            labels = {"stage": stage, "pipeline": pipeline}
            submit = _value(row, "omni_observed_submit_ms")
            first = _value(row, "omni_observed_first_ms")
            last = _value(row, "omni_observed_last_ms")
            finish = _value(row, "omni_observed_finish_ms")
            raw = _value(row, "omni_observed_raw_terminal_ms")
            codec_first = _value(row, "omni_codec_first_ms")
            codec_last = _value(row, "omni_codec_last_ms")
            codec_recv = _value(row, "omni_codec_recv_ms")
            endpoints = [v for v in (first, last, finish, raw, codec_first, codec_last, codec_recv) if v is not None]
            end = max(endpoints) if endpoints else None
            if submit is None or end is None or end < submit:
                continue  # Do not fabricate a span for an unobserved stage.
            stage_attrs = {"omniduplex.stage.id": str(sid),
                           "omniduplex.stage.role": stage,
                           "omniduplex.stage.complete": finish is not None and finish >= submit,
                           "omniduplex.timing.source": "head_orchestrator"}
            for name in ("omni_llm_input_tokens", "omni_llm_output_tokens",
                         "omni_llm_tps", "omni_llm_tpot_ms"):
                value = _value(row, name)
                if value is not None:
                    stage_attrs["omniduplex." + name] = value
            child = _tracer.start_span("omniduplex.stage." + stage, context=parent,
                                       attributes=stage_attrs, start_time=stamp(submit))
            try:
                for label, point in (("first_output", first), ("raw_terminal", raw),
                                     ("first_codec_frame", codec_first),
                                     ("last_codec_frame", codec_last),
                                     ("codec_receive", codec_recv)):
                    if point is not None and submit <= point <= end:
                        child.add_event(label, timestamp=stamp(point))
            finally:
                child.end(end_time=stamp(end))
            if first is not None and first >= submit:
                _record("first", first - submit, labels)
            _record("duration", end - submit, labels)
            if stage == "llm":
                for name, kind in (("omni_llm_input_tokens", "input"),
                                   ("omni_llm_output_tokens", "output")):
                    _record("tokens", _value(row, name), {"kind": kind, "pipeline": pipeline})

        def point(role, key):
            sid = roles.get(role)
            return _value(rows.get(str(sid), {}), key) if sid is not None else None

        asr_end = point("asr", "omni_observed_finish_ms")
        llm_first = point("llm", "omni_observed_first_ms")
        pcm_first = point("code2wav", "omni_observed_first_ms")
        talker_submit = point("talker", "omni_observed_submit_ms")
        for metric, start, end in (
            ("asr_to_text", asr_end, llm_first),
            ("asr_to_pcm", asr_end, pcm_first),
            ("handoff", llm_first, talker_submit),
        ):
            if start is not None and end is not None and end >= start:
                duration = end - start
                _record(metric, duration, {"pipeline": pipeline})
                root.set_attribute("omniduplex." + metric + "_ms", duration)
    finally:
        root.end(end_time=max(now_ns, started_ns))


def trace_mcp_rpc(fn):
    """Instrument MCP list/call without recording arguments/URLs/error bodies."""
    @wraps(fn)
    async def wrapped(cfg, operation, *args):
        tracer = _tracer
        if tracer is None:
            return await fn(cfg, operation, *args)
        from opentelemetry.trace.status import Status, StatusCode
        started = time.perf_counter()
        span = tracer.start_span("omniduplex.mcp." + str(operation), attributes={
            "mcp.server.label": str(cfg.get("label", "unknown")),
            "mcp.operation": str(operation),
            "mcp.tool.name": str(args[0]) if operation == "call" and args else "",
        })
        outcome = "success"
        try:
            result = await fn(cfg, operation, *args)
            if operation == "call" and (getattr(result, "isError", False) or
                                        getattr(result, "is_error", False)):
                outcome = "tool_error"
                span.set_status(Status(StatusCode.ERROR))
            span.set_attribute("mcp.outcome", outcome)
            return result
        except asyncio.CancelledError:
            outcome = "cancelled"
            span.set_attribute("mcp.outcome", "cancelled")
            raise
        except Exception as exc:
            outcome = "error"
            span.set_attribute("mcp.outcome", "error")
            span.set_attribute("error.type", type(exc).__name__)
            span.set_status(Status(StatusCode.ERROR))
            raise
        finally:
            span.end()
            _record("mcp", (time.perf_counter() - started) * 1000,
                    {"operation": str(operation), "outcome": outcome})
    return wrapped
