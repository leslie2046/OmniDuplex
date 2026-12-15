"""Request-level worker measurements, independent of admission accounting."""
from time import perf_counter

OUTCOMES = ("success", "empty", "failed", "cancelled", "timeout", "invalid", "too_large")


class RequestMetrics:
    def __init__(self):
        self.instruments = None

    def attach(self, meter, kind):
        self.instruments = (
            meter.create_counter("omniduplex.api_worker.requests", unit="{request}"),
            meter.create_histogram("omniduplex.api_worker.request_duration", unit="ms"),
            meter.create_histogram("omniduplex.api_worker.first_text", unit="ms"),
            kind,
        )

    def detach(self):
        self.instruments = None

    def begin(self):
        return RequestObservation(self)

    def record(self, outcome, duration, first):
        instruments = self.instruments
        if instruments is None:
            return
        try:
            counter, latency, first_text, kind = instruments
            attrs = {"stage": kind, "outcome": outcome}
            counter.add(1, attrs)
            latency.record(duration, attrs)
            if first is not None and kind == "llm":
                first_text.record(first, attrs)
        except Exception:
            # Observability must not change request behavior.
            pass


class RequestObservation:
    def __init__(self, metrics):
        self.metrics = metrics
        self.started = perf_counter()
        self.first = None
        self.finished = False

    def visible_text(self):
        if self.first is None:
            self.first = (perf_counter() - self.started) * 1000

    def finish(self, outcome):
        if self.finished:
            return
        self.finished = True
        self.metrics.record(outcome if outcome in OUTCOMES else "failed",
                            (perf_counter() - self.started) * 1000, self.first)
