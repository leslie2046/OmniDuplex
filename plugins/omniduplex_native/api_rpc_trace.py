"""Opt-in private Head/worker RPC tracing, without ambient context or content."""
import asyncio
from contextlib import aclosing
from functools import wraps
import math
import os
import re

# Accept only one W3C v00 traceparent; never relay baggage or tracestate.
# Trace flags are a full byte, not a boolean. Newer SDKs also set the
# random-trace-id bit (0x02); preserve valid flags and let OTel interpret
# the sampled bit rather than discarding the entire parent context.
_TRACEPARENT = re.compile(r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}")
_OUTCOMES = frozenset(("success", "empty", "failed", "cancelled", "timeout",
                       "invalid", "too_large", "rate_limited", "network_error",
                       "protocol_error", "capacity_exhausted"))


def valid_traceparent(values):
    if len(values) != 1 or not isinstance(values[0], str):
        return None
    value = values[0]
    if not _TRACEPARENT.fullmatch(value):
        return None
    if int(value[3:35], 16) == 0 or int(value[36:52], 16) == 0:
        return None
    return value


def finish_span(span, outcome, *, phases=None, first=None):
    if span is None:
        return
    try:
        from opentelemetry.trace import Status, StatusCode
        outcome = outcome if outcome in _OUTCOMES else "failed"
        span.set_attribute("omniduplex.outcome", outcome)
        if first is not None and math.isfinite(first) and first >= 0:
            span.set_attribute("omniduplex.first_text_ms", first)
        for name, duration in (phases or {}).items():
            if math.isfinite(duration) and duration >= 0:
                span.set_attribute("omniduplex.phase." + name + "_ms", duration)
        if outcome not in {"success", "empty", "cancelled"}:
            span.set_status(Status(StatusCode.ERROR))
    except Exception:
        pass
    finally:
        try:
            span.end()
        except Exception:
            pass


def head_span(kind):
    """Use the already configured Head tracer. Do not create a second exporter."""
    span = None
    try:
        from omniduplex_native import telemetry
        tracer = telemetry._tracer
        if tracer is None:
            return None, {}
        from opentelemetry.context import Context
        from opentelemetry.trace import SpanKind, set_span_in_context
        from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
        span = tracer.start_span("omniduplex.api_rpc." + kind, context=Context(),
                                 kind=SpanKind.CLIENT,
                                 attributes={"omniduplex.stage": kind})
        carrier = {}
        TraceContextTextMapPropagator().inject(carrier, context=set_span_in_context(span, Context()))
        value = valid_traceparent([carrier.get("traceparent")])
        return span, {"traceparent": value} if value else {}
    except Exception:
        finish_span(span, "failed")
        return None, {}


def error_outcome(exc):
    if isinstance(exc, (asyncio.CancelledError, GeneratorExit)):
        return "cancelled"
    outcome = getattr(exc, "outcome", "failed")
    return outcome if outcome in _OUTCOMES else "failed"


def trace_head_call(kind):
    def decorate(fn):
        @wraps(fn)
        async def wrapped(*args, **kwargs):
            span, headers = head_span(kind)
            outcome = "failed"
            try:
                value = await fn(*args, **kwargs, _trace_headers=headers)
                outcome = "success" if value else "empty"
                return value
            except BaseException as exc:
                outcome = error_outcome(exc)
                raise
            finally:
                finish_span(span, outcome)
        return wrapped
    return decorate


def trace_head_stream(kind):
    def decorate(fn):
        @wraps(fn)
        async def wrapped(*args, **kwargs):
            span, headers = head_span(kind)
            outcome = "failed"
            terminal = False
            try:
                async with aclosing(fn(*args, **kwargs, _trace_headers=headers)) as stream:
                    async for value in stream:
                        terminal = getattr(value, "finish_reason", None) is not None
                        if terminal:
                            outcome = "success"
                        yield value
                        if terminal:
                            return
            except GeneratorExit:
                outcome = "success" if terminal else "cancelled"
                raise
            except BaseException as exc:
                outcome = error_outcome(exc)
                raise
            finally:
                finish_span(span, outcome)
        return wrapped
    return decorate


class WorkerTracing:
    def __init__(self):
        self.tracer = None

    def attach(self, tracer):
        self.tracer = tracer

    def detach(self):
        self.tracer = None

    def start(self, kind, traceparents=()):
        if self.tracer is None:
            return None
        try:
            from opentelemetry.context import Context
            from opentelemetry.trace import SpanKind
            from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
            context = Context()
            value = valid_traceparent(traceparents)
            if value is not None:
                context = TraceContextTextMapPropagator().extract(
                    {"traceparent": value}, context=context)
            return self.tracer.start_span("omniduplex.api_worker." + kind,
                context=context, kind=SpanKind.SERVER,
                attributes={"omniduplex.stage": kind})
        except Exception:
            return None


def configure_worker_tracing(kind, tracing):
    """Worker owns one bounded batch exporter; no global provider mutation."""
    fraction = float(os.getenv("OMNI_OTEL_SAMPLE_RATIO", "1"))
    if not math.isfinite(fraction) or not 0 <= fraction <= 1:
        raise ValueError("Invalid API worker trace sample ratio")
    if os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf") != "http/protobuf":
        raise ValueError("API worker tracing requires OTLP HTTP/protobuf")
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    provider = TracerProvider(resource=Resource.create({
        "service.name": "omniduplex-" + kind + "-api",
        "service.version": "0.34.0-native",
        "omniduplex.observation": "api_worker",
    }), sampler=ParentBased(TraceIdRatioBased(fraction)))
    try:
        provider.add_span_processor(BatchSpanProcessor(
            OTLPSpanExporter(timeout=3), max_queue_size=512, max_export_batch_size=128))
        tracing.attach(provider.get_tracer("omniduplex.api_worker", "1"))
    except Exception:
        provider.shutdown()
        raise
    return provider
