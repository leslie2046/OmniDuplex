"""Request-local worker timings and safe terminal logs; no external metrics exporter."""
from contextlib import contextmanager
from time import perf_counter

from omniduplex_native import otel_logs

OUTCOMES = ("success", "empty", "failed", "cancelled", "timeout", "invalid", "too_large",
            "rate_limited", "network_error", "protocol_error")
PHASES = ("request_parse", "audio_encode", "route_resolve", "provider_total",
          "provider_first_text", "provider_after_first_text")


class RequestMetrics:
    def __init__(self, kind=None):
        self.kind = kind

    def begin(self):
        return RequestObservation(self)


class RequestObservation:
    def __init__(self, metrics):
        self.metrics = metrics
        self.started = perf_counter()
        self.first = None
        self.finished = False
        self.outcome = None
        self.duration_ms = None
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
        self.outcome = outcome if outcome in OUTCOMES else "failed"
        self.duration_ms = (perf_counter() - self.started) * 1000
        otel_logs.emit(self.metrics.kind, "request.finished", outcome=self.outcome, duration_ms=self.duration_ms)
