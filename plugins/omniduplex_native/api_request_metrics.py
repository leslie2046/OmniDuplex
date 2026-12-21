"""Request-level worker measurements, independent of admission accounting."""
from contextlib import contextmanager
from time import perf_counter

from omniduplex_native import otel_logs
from omniduplex_native.api_rpc_trace import WorkerTracing, finish_span

OUTCOMES = ("success", "empty", "failed", "cancelled", "timeout", "invalid", "too_large",
            "rate_limited", "network_error", "protocol_error")
PHASES = ("request_parse", "audio_encode", "route_resolve", "provider_total",
          "provider_first_text", "provider_after_first_text")


class RequestMetrics:
    def __init__(self, kind=None):
        self.kind = kind
        self.instruments = None
        self.tracing = WorkerTracing()

    def attach(self, meter, kind):
        self.instruments = (
            meter.create_counter("omniduplex.api_worker.requests", unit="{request}"),
            meter.create_histogram("omniduplex.api_worker.request_duration", unit="ms"),
            meter.create_histogram("omniduplex.api_worker.first_text", unit="ms"),
            kind,
            meter.create_histogram("omniduplex.api_worker.phase_duration", unit="ms"),
        )

    def detach(self):
        self.instruments = None

    def begin(self, *, span=None):
        return RequestObservation(self, span=span)

    def record(self, outcome, duration, first):
        instruments = self.instruments
        if instruments is None:
            return
        try:
            counter, latency, first_text, kind, _ = instruments
            attrs = {"stage": kind, "outcome": outcome}
            counter.add(1, attrs)
            latency.record(duration, attrs)
            if first is not None and kind == "llm":
                first_text.record(first, attrs)
        except Exception:
            # Observability must not change request behavior.
            pass


    def record_phase(self, phase, outcome, duration):
        if self.instruments is None or phase not in PHASES:
            return
        try:
            _, _, _, kind, histogram = self.instruments
            histogram.record(duration, {"stage": kind, "outcome": outcome, "phase": phase})
        except Exception:
            pass


class RequestObservation:
    def __init__(self, metrics, *, span=None):
        self.metrics = metrics
        self.span = span
        self.started = perf_counter()
        self.first = None
        self.finished = False
        self.phases = {}

    def visible_text(self):
        if self.first is None:
            self.first = (perf_counter() - self.started) * 1000

    @contextmanager
    def phase(self, name):
        start = perf_counter()
        try:
            yield
        finally:
            end = perf_counter()
            if name in PHASES:
                self.phases[name] = max(0, (end - start) * 1000)
            if name == "provider_total" and self.first is not None:
                first = self.started + self.first / 1000
                if start <= first <= end:
                    self.phases["provider_first_text"] = (first - start) * 1000
                    self.phases["provider_after_first_text"] = (end - first) * 1000

    def finish(self, outcome):
        if self.finished:
            return
        self.finished = True
        outcome = outcome if outcome in OUTCOMES else "failed"
        try:
            duration = (perf_counter() - self.started) * 1000
            otel_logs.emit(self.metrics.kind, "request.finished", outcome=outcome, duration_ms=duration)
            self.metrics.record(outcome, duration, self.first)
            for phase, duration in self.phases.items():
                self.metrics.record_phase(phase, outcome, duration)
        finally:
            finish_span(self.span, outcome, phases=self.phases, first=self.first)
