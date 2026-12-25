"""Opt-in OTLP operational events. Never attach an exporter to the Python log tree."""
import asyncio
from contextlib import asynccontextmanager
from functools import lru_cache
import logging
import math
import os
import threading
import time
from urllib.parse import urlsplit, urlunsplit

logger = logging.getLogger(__name__)
SCOPE = "omniduplex.native.operational"
SERVICES = {"cascade": "omniduplex-head", "aura": "omniduplex-head",
            "asr": "omniduplex-asr-api", "llm": "omniduplex-llm-api",
            "tts": "omniduplex-tts-api"}
WORKERS = ("asr", "llm", "tts")
NATIVE_STAGES = {"cascade": ("asr", "judge", "llm", "talker", "code2wav"),
                 "aura": ("asr", "llm", "talker", "code2wav")}
STAGE_ROLES = NATIVE_STAGES["cascade"]
STAGE_COMPONENTS = tuple("stage_" + role for role in STAGE_ROLES)
SERVICES.update({key: "omniduplex-" + key.replace("_", "-") for key in STAGE_COMPONENTS})
STAGE_ERRORS = ("stage_nonzero_exit", "stage_uncaught_error")
PROCESS_EVENTS = ("stage.starting", "stage.restarted", "stage.exited", "stage.failed")
OUTCOMES = ("success", "closed", "session_closed", "empty", "failed", "cancelled",
            "timeout", "invalid", "too_large", "rate_limited", "network_error", "protocol_error")
EVENTS = {"runtime.started": "Native process entered its service lifecycle",
          "runtime.stopping": "Native process is stopping",
          "request.finished": "Native request reached its terminal state",
          "worker.capacity_rejected": "API worker rejected a request at capacity",
          "stage.starting": "Native GPU Stage entered startup",
          "stage.restarted": "Native GPU Stage process relaunched in the same container",
          "stage.exited": "Native GPU Stage process exit was observed",
          "stage.failed": "Native GPU Stage process reported a fixed failure code",
          "stage.routable": "Native Head observed a routable GPU Stage"}
DEFAULT_OTLP_BASE = "http://127.0.0.1:4318"
_QUEUE, _BATCH = 256, 32
_RATE, _BURST = 20, 40
_sinks = {}
_lock = threading.Lock()


def enabled():
    return os.getenv("OMNI_OTEL_ENABLED", "0").lower() in {"1", "true", "yes"}


def _endpoint():
    base = os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or DEFAULT_OTLP_BASE
    if (base != base.strip() or any(ord(ch) < 33 or ch == "\\" for ch in base)
            or "?" in base or "#" in base):
        raise ValueError("Invalid OTLP/HTTP base endpoint")
    parts = urlsplit(base)
    port = parts.port  # Detect malformed ports before constructing the exporter.
    if (parts.scheme not in ("http", "https") or not parts.hostname or port == 0
            or parts.username is not None or parts.password is not None):
        raise ValueError("An OTLP/HTTP base endpoint without URI credentials is required")
    return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/") + "/v1/logs", "", ""))


def _make_exporter(endpoint):
    import requests
    try:
        from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
    except ImportError:  # SDK 1.35
        from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter

    # requests normalizes the operator-provided host and URL encoding (e.g. IPv6).
    expected_url = requests.Request("POST", endpoint).prepare().url
    ca = os.getenv("OTEL_EXPORTER_OTLP_CERTIFICATE") or True

    class LogsSession(requests.Session):
        def send(self, request, **kwargs):
            if request.url != expected_url or request.method != "POST":
                raise ValueError("Unexpected native logs destination")
            # Some SDK versions merge inherited OTEL headers even when headers
            # are explicit. Enforce the final wire allowlist after preparation.
            for name in list(request.headers):
                if name.lower() not in ("content-type", "content-length", "content-encoding"):
                    request.headers.pop(name)
            kwargs.update(allow_redirects=False, verify=ca, cert=None, proxies={})
            return super().send(request, **kwargs)

    session = LogsSession()
    session.trust_env = False
    return OTLPLogExporter(endpoint=expected_url, timeout=1, session=session,
                           headers={"Content-Type": "application/x-protobuf"})


class _Sink:
    def __init__(self, component, exporter):
        sdk, export = _sdk()
        from opentelemetry.sdk.resources import Resource

        self.pid = os.getpid()
        self.provider = sdk.LoggerProvider(resource=Resource({
            "service.name": SERVICES[component], "omniduplex.component": component,
        }), shutdown_on_exit=False)
        self.provider.add_log_record_processor(export.BatchLogRecordProcessor(
            exporter, max_queue_size=_QUEUE, max_export_batch_size=_BATCH,
            schedule_delay_millis=500, export_timeout_millis=1000))
        self.log = self.provider.get_logger(SCOPE, "1")
        self.bucket = threading.Lock()
        self.tokens, self.refilled = _BURST, time.monotonic()

    def allow(self):
        # Prefer dropping diagnostics to blocking the runtime at high request rates.
        if not self.bucket.acquire(blocking=False):
            return False
        try:
            now = time.monotonic()
            self.tokens = min(_BURST, self.tokens + (now - self.refilled) * _RATE)
            self.refilled = now
            if self.tokens < 1:
                return False
            self.tokens -= 1
            return True
        finally:
            self.bucket.release()


def configure(component):
    if component not in SERVICES or not enabled():
        return False
    try:
        if os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL", "http/protobuf") != "http/protobuf":
            raise ValueError("Native logs use OTLP HTTP/protobuf")
        with _lock:
            old = _sinks.get(component)
            if old is not None and old.pid == os.getpid():
                return True
            _sinks[component] = _Sink(component, _make_exporter(_endpoint()))
    except Exception:
        # Never include endpoint, exception body, or headers in diagnostics.
        logger.warning("OmniDuplex safe OTLP logs unavailable; native service continues")
        return False
    return True


@lru_cache(maxsize=1)
def _sdk():
    try:
        from opentelemetry.sdk import logs as sdk
        from opentelemetry.sdk.logs import export
    except ImportError:  # SDK 1.35
        from opentelemetry.sdk import _logs as sdk
        from opentelemetry.sdk._logs import export
    return sdk, export


@lru_cache(maxsize=1)
def _api():
    try:
        from opentelemetry import logs
    except ImportError:  # SDK 1.35
        from opentelemetry import _logs as logs
    return logs


def _record(resource, **fields):
    sdk, _ = _sdk()
    # SDK 1.35 requires Resource on its LogRecord; newer SDKs attach it from
    # the LoggerProvider when the API record is emitted.
    legacy = getattr(sdk, "LogRecord", None)
    return legacy(resource=resource, **fields) if legacy is not None else _api().LogRecord(**fields)


def active_head():
    for name in NATIVE_STAGES:
        sink = _sinks.get(name)
        if sink is not None and sink.pid == os.getpid():
            return name
    return None


def emit(component, event, *, outcome=None, duration_ms=None, error_code=None, stage=None):
    # This is a data contract, not a forwarding handler. Body and names are
    # constants; no arbitrary record, request ID, trace context or vendor error.
    if type(component) is not str or type(event) is not str:
        return
    sink = _sinks.get(component)
    if sink is None or sink.pid != os.getpid() or event not in EVENTS:
        return
    if event == "worker.capacity_rejected" and component not in WORKERS:
        return
    if (component in STAGE_COMPONENTS) != (event in PROCESS_EVENTS):
        return
    if event == "stage.routable" and (component not in NATIVE_STAGES
                                     or type(stage) is not str or stage not in NATIVE_STAGES[component]):
        return
    if event == "stage.failed" and (type(error_code) is not str or error_code not in STAGE_ERRORS):
        return
    if not sink.allow():
        return
    try:
        from opentelemetry.context import Context
        SeverityNumber = _api().SeverityNumber

        attrs = {"omniduplex.component": component, "omniduplex.event": event}
        severity = SeverityNumber.INFO
        if component in STAGE_COMPONENTS:
            attrs["omniduplex.stage"] = component.removeprefix("stage_")
        if event == "stage.routable":
            attrs["omniduplex.stage"] = stage
        elif event == "stage.failed":
            attrs["omniduplex.error_code"] = error_code
            severity = SeverityNumber.ERROR
        elif event == "request.finished":
            outcome = outcome if type(outcome) is str and outcome in OUTCOMES else "failed"
            attrs["omniduplex.outcome"] = outcome
            if type(duration_ms) in (int, float) and 0 <= duration_ms <= 86_400_000 and math.isfinite(duration_ms):
                attrs["omniduplex.duration_ms"] = round(duration_ms)
            if outcome not in ("success", "closed", "session_closed", "empty", "cancelled"):
                severity = SeverityNumber.WARN
        elif event == "worker.capacity_rejected":
            severity = SeverityNumber.WARN
        sink.log.emit(_record(sink.provider.resource, timestamp=time.time_ns(), context=Context(),
                              body=EVENTS[event], severity_text=severity.name,
                              severity_number=severity, attributes=attrs))
    except Exception:
        # No retries or I/O in the inference or request path.
        pass


def shutdown(component, *, stopping=True):
    if stopping:
        emit(component, "runtime.stopping")
    with _lock:
        sink = _sinks.get(component)
        if sink is None or sink.pid != os.getpid():
            return
        _sinks.pop(component)
    # Provider shutdown drains the bounded queue. Keep shutdown itself off the
    # inference event loop and let the caller wait at most one small deadline.
    worker = threading.Thread(target=_close, args=(sink,), name="omniduplex-logs-shutdown", daemon=True)
    worker.start()
    worker.join(2)


def _close(sink):
    try:
        sink.provider.shutdown()
    except Exception:
        pass


def request_finished(component, started_perf, outcome):
    """Only emit the whitelisted lifecycle log; stage timing stays local."""
    duration = ((time.perf_counter() - started_perf) * 1000
                if type(started_perf) in (int, float) else None)
    emit(component, "request.finished", outcome=outcome, duration_ms=duration)


def worker_lifespan(component):
    """ASR/LLM CPU workers use the same optional, bounded log lifecycle."""
    @asynccontextmanager
    async def lifespan(app):
        logs = configure(component)
        if logs:
            emit(component, "runtime.started")
        try:
            yield
        finally:
            if logs:
                await asyncio.to_thread(shutdown, component)
    return lifespan
