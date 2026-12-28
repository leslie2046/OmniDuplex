"""Opt-in OTLP operational events. Never attach an exporter to the Python log tree."""
import asyncio
from contextlib import asynccontextmanager
from collections import OrderedDict
from functools import lru_cache
import ipaddress
import logging
import math
import os
import re
import threading
import time
from urllib.parse import unquote, urlsplit, urlunsplit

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
LEGACY_EVENTS = frozenset(EVENTS)
DETAIL_EVENTS = {
    "provider.request.started": "Provider request started",
    "provider.request.finished": "Provider request finished",
    "provider.request.timing.finished": "API TTS worker phase timing finished",
    "provider.resolver.timing.finished": "API worker resolver phase timing finished",
    "llm.request.timing.finished": "API LLM request phase timing finished",
    "provider.connection.opened": "Provider connection opened",
    "provider.connection.reused": "Provider connection reused",
    "provider.connection.closed": "Provider connection closed",
    "provider.connection.failed": "Provider connection failed",
    "provider.result": "Provider result received",
    "provider.error": "Provider request failed",
    "stage.error": "Native GPU Stage reported an error",
    "runtime.error": "Native Head reported an error",
}
EVENTS.update(DETAIL_EVENTS)
# TTS worker offsets use a single monotonic clock; resolver durations use
# its own server clock. Missing observations are omitted from OTLP attributes.
TTS_TIMING_FIELDS = (
    "accepted_ms", "first_frame_ms", "resolver_start_ms", "resolver_end_ms",
    "pool_start_ms", "pool_end_ms", "first_effective_text_ms",
    "adapter_start_ms", "adapter_ready_ms", "ws_open_start_ms", "ws_open_end_ms",
    "provider_connected_ms", "provider_init_start_ms", "provider_init_sent_ms", "provider_ready_ms",
    "append_start_ms", "append_end_ms", "wire_text_start_ms", "wire_text_sent_ms",
    "first_pcm_ms", "total_ms", "resolver_queue_ms", "resolver_available_ms",
    "resolver_choice_ms", "resolver_config_ms", "resolver_lookup_ms",
    "resolver_http_start_ms", "resolver_cache_wait_start_ms", "resolver_cache_wait_end_ms",
    "resolver_http_dispatch_ms", "resolver_tcp_start_ms", "resolver_tcp_end_ms",
    "resolver_tls_start_ms", "resolver_tls_end_ms", "resolver_request_sent_ms",
    "resolver_headers_ms", "resolver_body_ms", "resolver_json_ms", "resolver_validated_ms",
    "resolver_server_input_ms", "resolver_server_return_ms", "resolver_server_encode_ms",
    "resolver_server_handler_ms", "resolver_body_bytes",
)
RESOLVER_TIMING_FIELDS = (
    "cache_wait_start_ms", "cache_wait_end_ms", "http_dispatch_ms",
    "tcp_start_ms", "tcp_end_ms", "tls_start_ms", "tls_end_ms",
    "request_sent_ms", "headers_ms", "body_ms", "validated_ms", "total_ms",
    "server_queue_ms", "server_lookup_ms", "server_input_ms", "server_return_ms",
    "server_encode_ms", "server_handler_ms", "body_bytes",
)
RESULT_KINDS = ("partial", "final", "audio_first", "audio_progress", "audio_final", "tool_calls")
_MAX_TEXT, _MAX_MESSAGE = 2048, 512
DEFAULT_OTLP_BASE = "http://127.0.0.1:4318"
_QUEUE, _BATCH = 256, 32
_RATE, _BURST = 20, 40
_sinks = {}
_lock = threading.Lock()


def _after_fork():
    # EngineCore can fork a parent whose SDK/queue/thread locks are active.
    # Never use inherited exporters or locks in the child.
    global _sinks, _lock
    _sinks = {}
    _lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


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


# Explicitly configured transport headers only. HTTP routing, framing, ambient
# credentials and tracing context cannot be overridden by this configuration.
_HEADER_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_BAD_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_RESERVED_HEADERS = frozenset({
    "host", "connection", "keep-alive", "transfer-encoding", "te", "trailer",
    "upgrade", "expect", "forwarded", "via", "cookie", "set-cookie", "referer",
    "origin", "user-agent", "accept", "accept-encoding", "traceparent",
    "tracestate", "baggage", "x-real-ip", "x-http-method-override",
    "x-http-method", "x-method-override",
})
_RESERVED_PREFIXES = ("content-", "proxy-", "x-forwarded-", "x-original-", "x-rewrite-", "sec-")


def _decode_header_part(part):
    if _BAD_ESCAPE.search(part) or ";" in part:
        raise ValueError("Invalid OTLP header configuration")
    return unquote(part, encoding="utf-8", errors="strict")


def _configured_headers(endpoint):
    """Read the explicit Logs-specific list, otherwise the generic OTLP list."""
    raw = (os.getenv("OTEL_EXPORTER_OTLP_LOGS_HEADERS")
           or os.getenv("OTEL_EXPORTER_OTLP_HEADERS") or "")
    if not raw:
        return {}
    if len(raw) > 8192:
        raise ValueError("Invalid OTLP header configuration")
    parts = urlsplit(endpoint)
    if parts.scheme != "https":
        # Do not transmit configured credentials unencrypted outside a local
        # process boundary. A remote Collector must use verified HTTPS.
        host = parts.hostname
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = host == "localhost"
        if not local:
            raise ValueError("Authenticated OTLP requires HTTPS or loopback")
    headers = {}
    for item in raw.split(","):
        key, sep, value = item.partition("=")
        if not sep:
            raise ValueError("Invalid OTLP header configuration")
        key = _decode_header_part(key.strip()).lower()
        value = _decode_header_part(value.strip())
        if (not _HEADER_TOKEN.fullmatch(key) or "%" in key or key in _RESERVED_HEADERS
                or key.startswith(_RESERVED_PREFIXES) or key in headers
                or not value or value != value.strip()
                or any(not 32 <= ord(char) <= 126 for char in value)
                or any(ord(char) < 32 or ord(char) == 127 for char in item)):
            raise ValueError("Invalid OTLP header configuration")
        headers[key] = value
    return headers


def _content_allowed(endpoint):
    if os.getenv("OMNI_OTEL_CONTENT_LOGS_ENABLED", "0").lower() not in {"1", "true", "yes"}:
        return False
    parts = urlsplit(endpoint)
    if parts.scheme == "https":
        return True
    try:
        return ipaddress.ip_address(parts.hostname).is_loopback
    except ValueError:
        return parts.hostname == "localhost"


# Result fields must be strings extracted from explicitly user-visible content,
# never arbitrary response objects, prompts, role messages, exception reprs or
# bytes. Defense in depth for data URIs, tagged hidden content, secret patterns,
# sensitive JSON fields and encoded blobs in otherwise visible text.
_PROTECTED = re.compile(
    r'(?i)(?:data\s*:\s*(?:audio|application/octet-stream)|'
    r'[\x22\x27]?(?:audio(?:_base64|_data|_bytes|_buffer|_pcm)?|pcm|base64|encoded_audio|'
    r'reasoning_content|system_prompt|system_message|hidden_reasoning|input_audio|prompt|transcript_input|tool_arguments|'
    r'authorization|cookie|api[_ -]?key|access[_ -]?token|refresh[_ -]?token|'
    r'client[_ -]?secret|secret[_ -]?key|password|credential)[\x22\x27]?\s*[:=])')
_SECRET = re.compile(r'(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9+/_=.:-]{4,}|'
                     r'\b(?:sk-|od_sk_|gh[pousr]_|glsa_|AIza|AKIA)[A-Za-z0-9_-]{8,}|'
                     r'\beyJ[A-Za-z0-9_=-]{12,}\.[A-Za-z0-9_=-]+(?:\.[A-Za-z0-9_=-]+)?')
_WRAPPED_ENCODING = re.compile(r"(?m)(?:^[A-Za-z0-9+/=_-]{12,}[ \t]*\n){2,}[A-Za-z0-9+/=_-]{12,}")
_SHORT_PADDED_ENCODING = re.compile(r"(?<![A-Za-z0-9+/])[A-Za-z0-9+/]{16,}={1,2}(?![A-Za-z0-9+/])")
_LONG = re.compile(r'[A-Za-z0-9+/_=-]{48,}')
_URL = re.compile(r'(?i)(?:https?|wss?)://[^\s<>"]+')
_TAG = re.compile(r'(?is)<(?:think|analysis|reasoning|tool_call|system)\b[^>]*>.*')
_AUDIO_WORDS = re.compile(r'(?i)\b(?:audio|pcm|base64|binary)\b.{0,64}\b(?:[A-Za-z0-9+/]{12,}={0,2}|0x[0-9a-f]{8,})\b')
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")
_SAFE_REF = re.compile(r"(?:provider|native)_[a-f0-9]{16}\Z")
_SUPPORT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,63}\Z")
_CONNECTION_ID = re.compile(r"(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})\Z")


def _support_id(value, *, connection=False):
    pattern = _CONNECTION_ID if connection else _SUPPORT_ID
    if type(value) is str and pattern.fullmatch(value) and not _SECRET.search(value):
        return value
    return None


def safe_text(value, limit):
    if type(value) is not str:
        return None, False
    if not value:
        return None, False
    # Do not slice off a sensitive prefix and retain its continuation. Scan a
    # bounded prefix (up to four times the export limit), then crop in bytes.
    truncated = len(value) > limit
    value = value[:limit * 4]
    if _PROTECTED.search(value) or _AUDIO_WORDS.search(value):
        return "[protected content withheld]", True
    value = _TAG.sub("[hidden/tool content withheld]", value)
    value = _SECRET.sub("[credential withheld]", value)
    value = _URL.sub("[URL withheld]", value)
    value = _WRAPPED_ENCODING.sub("[encoded content withheld]", value)
    value = _SHORT_PADDED_ENCODING.sub("[encoded content withheld]", value)
    value = _LONG.sub("[encoded content withheld]", value)
    # Reject remaining binary/control characters, retain legitimate newlines.
    if any(ord(c) < 32 and c not in "\n\t" or ord(c) == 127 for c in value):
        return "[binary/control content withheld]", True
    raw = value.encode("utf-8", "replace")
    if len(raw) > limit:
        value = raw[:limit].decode("utf-8", "ignore")
        truncated = True
    return value, truncated


def _identifier(value, limit=128):
    if (type(value) is str and len(value) <= limit and _SAFE_ID.fullmatch(value)
            and not _SECRET.search(value) and not _LONG.search(value)
            and "://" not in value):
        return value
    return None


def _make_exporter(endpoint):
    import requests
    try:
        from opentelemetry.exporter.otlp.proto.common.log_encoder import encode_logs
    except ImportError:  # SDK 1.35
        from opentelemetry.exporter.otlp.proto.common._log_encoder import encode_logs

    # The SDK HTTP exporter may parse ambient headers and log untrusted
    # response bodies. Keep its protobuf encoder, but own the transport so
    # configured secrets never enter SDK diagnostics or redirect requests.
    headers = _configured_headers(endpoint)
    headers["Content-Type"] = "application/x-protobuf"
    expected_url = requests.Request("POST", endpoint).prepare().url
    ca = os.getenv("OTEL_EXPORTER_OTLP_CERTIFICATE") or True
    _, export = _sdk()
    exporter_type = getattr(export, "LogRecordExporter", None) or export.LogExporter
    result_type = getattr(export, "LogRecordExportResult", None) or export.LogExportResult

    class SafeLogsExporter(exporter_type):
        def __init__(self):
            self.adapter = requests.adapters.HTTPAdapter(max_retries=0)
            self.closed = False

        def export(self, batch):
            if self.closed:
                return result_type.FAILURE
            try:
                # Expanded bounded records may exceed the original 64 KiB
                # receiver limit as one SDK batch. Partition before sending,
                # never resend a previously attempted batch or record.
                def partitions(records):
                    wire = encode_logs(records).SerializeToString()
                    if len(wire) <= 65536:
                        yield wire
                    elif len(records) > 1:
                        mid = len(records) // 2
                        yield from partitions(records[:mid])
                        yield from partitions(records[mid:])
                    else:
                        raise ValueError("Native logs record exceeds limit")

                for wire in partitions(batch):
                    request = requests.Request("POST", expected_url, data=wire, headers=headers).prepare()
                    if request.url != expected_url or request.method != "POST":
                        raise ValueError("Unexpected native logs destination")
                    response = self.adapter.send(request, stream=True, timeout=1,
                                                 verify=ca, cert=None, proxies={})
                    try:
                        if response.status_code != 200:
                            logger.warning("OmniDuplex safe OTLP logs rejected (HTTP %d)", response.status_code)
                            return result_type.FAILURE
                    finally:
                        response.close()
                return result_type.SUCCESS
            except Exception:
                logger.warning("OmniDuplex safe OTLP logs transport failed")
            return result_type.FAILURE

        def force_flush(self, timeout_millis=10000):
            return True

        def shutdown(self, timeout_millis=30000, **kwargs):
            self.closed = True
            self.adapter.close()

    return SafeLogsExporter()

class _Sink:
    def __init__(self, component, exporter, *, content_enabled=False):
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
        self.content_enabled = content_enabled
        now = time.monotonic()
        self.detail_buckets = {"ordinary": (40.0, now), "partial": (10.0, now),
                               "priority": (40.0, now)}
        self.partial_counts = OrderedDict()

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


    def allow_detail(self, event, result_kind, request_ref):
        if not self.bucket.acquire(blocking=False):
            return False
        try:
            now = time.monotonic()
            kind = ("partial" if result_kind in ("partial", "audio_progress") else
                    "priority" if event.endswith((".error", ".failed", ".finished")) or
                    result_kind in ("final", "audio_final") else "ordinary")
            rate, burst = (5, 10) if kind == "partial" else (20, 40)
            tokens, last = self.detail_buckets[kind]
            tokens = min(burst, tokens + (now - last) * rate)
            if tokens < 1:
                self.detail_buckets[kind] = (tokens, now)
                return False
            if kind == "partial":
                if not request_ref:
                    return False
                count, seen = self.partial_counts.get(request_ref, (0, -1e9))
                if count >= 12 or now - seen < 0.2:
                    return False
                self.partial_counts[request_ref] = (count + 1, now)
                self.partial_counts.move_to_end(request_ref)
                while len(self.partial_counts) > 256:
                    self.partial_counts.popitem(last=False)
            elif event == "provider.request.finished" and request_ref:
                self.partial_counts.pop(request_ref, None)
            self.detail_buckets[kind] = (tokens - 1, now)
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
            endpoint = _endpoint()
            _sinks[component] = _Sink(component, _make_exporter(endpoint),
                                      content_enabled=_content_allowed(endpoint))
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
    if sink is None or sink.pid != os.getpid() or event not in LEGACY_EVENTS:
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


def emit_detail(component, event, *, provider=None, model=None, transport=None,
                phase=None, outcome=None, http_status=None, error_code=None,
                error_type=None, message=None, text=None, result_kind=None,
                audio_bytes=None, duration_ms=None, request_ref=None, reused=None,
                stage=None, provider_request_id=None, connection_id=None,
                protocol=None, source=None, source_line=None, timing=None):
    """Explicit operational result/error observation, independent of inference."""
    try:
        if type(component) is not str or type(event) is not str or event not in DETAIL_EVENTS:
            return
        sink = _sinks.get(component)
        if sink is None or sink.pid != os.getpid():
            return
        if (event.startswith("provider.") and component not in WORKERS or
                event == "stage.error" and component not in STAGE_COMPONENTS or
                event == "runtime.error" and component not in NATIVE_STAGES or
                event == "llm.request.timing.finished" and component not in ("cascade","llm")):
            return
        ref = request_ref if type(request_ref) is str and _SAFE_REF.fullmatch(request_ref) else None
        kind = result_kind if type(result_kind) is str and result_kind in RESULT_KINDS else None
        if not sink.allow_detail(event, kind, ref):
            return
        from opentelemetry.context import Context
        SeverityNumber = _api().SeverityNumber
        attrs = {"omniduplex.component": component, "omniduplex.event": event}
        if ref:
            attrs["omniduplex.request_ref"] = ref
        # These are explicitly observed protocol correlation identifiers, not
        # arbitrary request/session IDs. Never promote to an index label.
        if event.startswith("provider."):
            support = _support_id(provider_request_id)
            connection = _support_id(connection_id, connection=True)
            if support:
                attrs["omniduplex.provider_request_id"] = support
            if connection:
                attrs["omniduplex.connection_id"] = connection
        if component in STAGE_COMPONENTS:
            attrs["omniduplex.stage"] = component.removeprefix("stage_")
        elif stage in STAGE_ROLES:
            attrs["omniduplex.stage"] = stage
        for field, value, max_len in (("provider", provider, 48), ("model", model, 128),
                                      ("transport", transport, 16), ("phase", phase, 48),
                                      ("error_code", error_code, 64), ("error_type", error_type, 64)):
            if field == "error_code" and type(value) is int:
                value = str(value)
            valid = _identifier(value, max_len)
            if valid:
                attrs["omniduplex." + field] = valid
        if outcome in OUTCOMES:
            attrs["omniduplex.outcome"] = outcome
        if kind:
            attrs["omniduplex.result_kind"] = kind
        if type(http_status) is int and 100 <= http_status <= 599:
            attrs["omniduplex.http_status"] = http_status
        if type(audio_bytes) is int and 0 <= audio_bytes <= 1 << 40:
            attrs["omniduplex.audio_bytes"] = audio_bytes
        if type(duration_ms) in (int, float) and 0 <= duration_ms <= 86_400_000 and math.isfinite(duration_ms):
            attrs["omniduplex.duration_ms"] = round(duration_ms)
        if event == "provider.request.finished" and component == "tts" and provider == "volcengine_seed3" and type(protocol) is dict:
            for key in ("first_text_ms", "last_text_ms", "end_start_ms", "end_sent_ms",
                        "first_audio_ms", "last_audio_ms", "terminal_ms", "text_chunks", "text_chars", "audio_bytes"):
                value = protocol.get(key)
                if type(value) is int and 0 <= value <= (1 << 40 if key == "audio_bytes" else 86_400_000):
                    attrs["omniduplex." + key] = value
            for key, allowed in (("end_command", ("flush", "close")),
                                 ("end_state_at_terminal", ("not_started", "sending", "sent")),
                                 ("terminal", ("flushed", "closed", "invalid_final", "error"))):
                if protocol.get(key) in allowed:
                    attrs["omniduplex." + key] = protocol[key]
        if event == "provider.request.timing.finished" and component == "tts" and type(timing) is dict:
            for key in TTS_TIMING_FIELDS:
                value = timing.get(key)
                if type(value) is int and 0 <= value <= (2**20 if key == "resolver_body_bytes" else 86_400_000):
                    attrs["omniduplex.tts_" + key] = value
        if event == "llm.request.timing.finished" and type(timing) is dict:
            from omniduplex_native.api_llm_timing import FIELDS
            for key in FIELDS:
                value=timing.get(key)
                if type(value) is int and 0 <= value <= 86_400_000:
                    attrs["omniduplex.llm_"+key]=value
        if event == "provider.resolver.timing.finished" and component in ("asr", "llm") and type(timing) is dict:
            for key in RESOLVER_TIMING_FIELDS:
                value = timing.get(key)
                if type(value) is int and 0 <= value <= (2**20 if key == "body_bytes" else 86_400_000):
                    attrs["omniduplex.resolver_" + key] = value
        if event in ("stage.error", "runtime.error") and source in ("vllm", "vllm_omni"):
            attrs["omniduplex.source"] = source
            if type(source_line) is int and 0 < source_line <= 1_000_000:
                attrs["omniduplex.source_line"] = source_line
        if type(reused) is bool:
            attrs["omniduplex.reused"] = reused
        if event in ("provider.error", "provider.connection.failed", "stage.error", "runtime.error"):
            msg, truncated = safe_text(message, _MAX_MESSAGE)
            if msg is not None:
                attrs["omniduplex.message"] = msg
                if truncated:
                    attrs["omniduplex.truncated"] = True
        # Audio/tool-call results only carry metadata. Text is only an
        # approved API ASR or LLM visible output, and explicitly opted in.
        if (sink.content_enabled and event == "provider.result"
                and component in ("asr", "llm") and kind in ("partial", "final")):
            visible, truncated = safe_text(text, _MAX_TEXT)
            if visible is not None:
                attrs["omniduplex.text"] = visible
                if truncated:
                    attrs["omniduplex.truncated"] = True
        severity = (SeverityNumber.ERROR if event in ("stage.error", "runtime.error") else
                    SeverityNumber.WARN if event in ("provider.error", "provider.connection.failed") or
                    outcome in ("failed", "timeout", "invalid", "too_large", "rate_limited", "network_error", "protocol_error") else
                    SeverityNumber.INFO)
        sink.log.emit(_record(sink.provider.resource, timestamp=time.time_ns(), context=Context(),
                              body=DETAIL_EVENTS[event], severity_text=severity.name,
                              severity_number=severity, attributes=attrs))
    except Exception:
        # Diagnostic errors must never impact inference.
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

