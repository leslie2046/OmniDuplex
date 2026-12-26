"""Bounded, response-scoped provider telemetry. The SDK owns redaction/export."""
import asyncio
import json
import re
from time import monotonic

import httpx
from uuid import uuid4

from omniduplex_native import otel_logs

# No provider response bodies, request payloads, exception repr or audio frames.
# Upstream codes not documented/supported as enums remain unknown.
CODES = frozenset({
    "invalid_request_error", "authentication_error", "permission_error", "rate_limit_error",
    "api_error", "overloaded_error", "not_found_error", "internal_error", "server_error",
    "invalid_api_key", "invalid_request", "insufficient_quota", "rate_limit_exceeded",
    "context_length_exceeded", "model_not_found", "invalid_parameter", "invalid_parameters",
    "invalid_value", "unauthorized", "forbidden", "timeout", "task_failed",
    "content_filter", "content_policy_violation", "validation_error", "unknown",
    "InvalidParameter", "Throttling", "AuthenticationFailed", "InternalError",
    "DataInspectionFailed", "InvalidApiKey", "Arrearage", "ModelNotFound",
})


def safe_code(value):
    if type(value) is int and -999999999 <= value <= 999999999:
        return value
    if type(value) is str:
        if value in CODES:
            return value
        if len(value) <= 9 and value.isascii() and value.lstrip("-").isdigit():
            return int(value)
    return None


# Accept only explicitly decoded error fields, not JSON blobs, raw responses or
# messages with evident request/input dumps. The SDK additionally sanitizes and
# truncates before serialization. Preserve ordinary short upstream diagnostics.
_ERROR_SENSITIVE = re.compile(
    r"(?i)(?:\b(?:system|user|assistant)\s*[:=]|\b(?:request|response)\s*(?:body|payload|headers)|"
    r"\b(?:input|output|prompt|messages|transcript|reasoning|audio|base64|pcm|authorization|cookie|"
    r"api[_ -]?key|access[_ -]?token|secret[_ -]?key|password|credential)\s*[:=]|data\s*:|"
    r"<(?:think|analysis|system|tool_call)\b)"
)


def support_id(value):
    # Deliberately narrow: only a protocol's designated support ID, never any
    # raw upstream session ID or arbitrary untrusted identifier.
    if type(value) is str and re.fullmatch(r"(?:[0-9A-Fa-f]{16,64}|[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12})", value):
        return value
    return None


def explicit_error_message(value):
    if type(value) is not str or not value.strip():
        return None
    # Do not split a long/structured message and accidentally expose a raw dump.
    if len(value) > 2048 or any(c in value for c in "\r\n{}[]<>") or _ERROR_SENSITIVE.search(value):
        return "Provider error detail withheld (structured or unsafe)"
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        return "Provider error detail withheld (control characters)"
    return value.strip()


def attach_error_detail(exc, detail):
    if isinstance(detail, dict):
        code = safe_code(detail.get("code"))
        category = safe_code(detail.get("type"))
        if code is not None or category is not None:
            exc.provider_code = code if code is not None else category
        if category is not None:
            exc.provider_error_type = category
        exc.provider_message = explicit_error_message(detail.get("message"))
    return exc


async def read_http_error_detail(response):
    """Only inspect a complete small JSON error body; never expose its object."""
    try:
        async with asyncio.timeout(1):
            async for chunk in response.aiter_bytes(chunk_size=4097):
                if len(chunk) > 4096:
                    return None, b""
                value = json.loads(chunk)
                if not isinstance(value, dict):
                    return None, b""
                detail = value.get("error", value)
                return (detail if isinstance(detail, dict) else None), chunk
    except (TimeoutError, httpx.HTTPError, ValueError, RecursionError, UnicodeError):
        pass
    return None, b""


class ProviderObservation:
    def __init__(self, component, config, transport, *, credentials=(), private_inputs=()):
        self.component = component
        self.provider = getattr(config, "provider", getattr(config, "name", None))
        self.model = getattr(config, "model", None)
        self.transport = transport
        self.ref = "provider_" + uuid4().hex[:16]
        self.started = monotonic()
        self.partial_at = 0.0
        self.partial_count = 0
        self.last_length = 0
        self.audio_at = self.started
        self.audio_count = 0
        self.ended = False
        self.connection_id = None
        self._credentials = tuple(v for v in (getattr(config, "api_key", ""), *credentials)
                                  if type(v) is str and len(v) >= 4)
        self._private_inputs = []
        for v in private_inputs:
            if len(self._private_inputs) >= 32:
                break
            self.protect_input(v)

    def emit(self, event, **fields):
        try:
            if self.connection_id is not None:
                fields.setdefault("connection_id", self.connection_id)
            otel_logs.emit_detail(self.component, event, provider=self.provider,
                                  model=self.model, transport=self.transport,
                                  request_ref=self.ref, **fields)
        except Exception:
            # Observability is never allowed to break a provider call.
            pass

    def start(self):
        self.emit("provider.request.started")

    def safe_text(self, text):
        if type(text) is str:
            text = text[:8192]  # bound secret scanning before SDK serialization
            for credential in self._credentials:
                text = text.replace(credential, "[redacted]")
        return text

    def partial(self, text):
        # Cumulative parsed visible transcript/assistant output only. First
        # snapshot, then progress checkpoints; final always bypasses this cap.
        if type(text) is not str or self.partial_count >= 32:
            return
        now = monotonic()
        if self.partial_count and now - self.partial_at < .25 and abs(len(text) - self.last_length) < 32:
            return
        self.partial_at = now
        self.last_length = len(text)
        self.partial_count += 1
        self.emit("provider.result", result_kind="partial", text=self.safe_text(text),
                  duration_ms=(now - self.started) * 1000)

    def audio_progress(self, total):
        now = monotonic()
        if self.audio_count < 32 and now - self.audio_at >= 1:
            self.audio_at = now
            self.audio_count += 1
            self.result("audio_progress", audio_bytes=total)

    def result(self, kind, **fields):
        if "text" in fields:
            fields["text"] = self.safe_text(fields["text"])
        self.emit("provider.result", result_kind=kind,
                  duration_ms=(monotonic() - self.started) * 1000, **fields)

    def finish(self, outcome, *, reused=None, http_status=None, protocol=None):
        if not self.ended:
            self.ended = True
            self.emit("provider.request.finished", outcome=outcome, reused=reused,
                      http_status=http_status, protocol=protocol, duration_ms=(monotonic() - self.started) * 1000)
            # The socket may remain pooled; do not retain content or credentials.
            self._credentials = ()
            self._private_inputs.clear()

    def protect_input(self, text):
        if type(text) is str and len(text) >= 4 and len(self._private_inputs) < 32:
            self._private_inputs.append(text[:2048])

    def error(self, *, phase=None, code=None, error_type=None, status=None, message=None, outcome="failed", reused=None, provider_request_id=None):
        message = self.safe_text(message)
        if type(message) is str:
            # Protect exact system/user inputs if an upstream error echoes them.
            for value in self._private_inputs:
                if value in message:
                    message = "Provider error detail withheld (echoed input)"
                    break
        self.emit("provider.error", phase=phase, error_code=code, error_type=error_type,
                  http_status=status, message=message, outcome=outcome, reused=reused,
                  provider_request_id=support_id(provider_request_id))

    def exception(self, exc, *, phase, outcome="failed"):
        # API error objects may carry an upstream response; NEVER inspect or log
        # freeform str(exc), repr(exc), message, URL or raw response body.
        diagnostics = getattr(exc, "diagnostics", None)
        status = getattr(exc, "http_status", None)
        if status is None:
            from websockets.exceptions import InvalidStatus
            if isinstance(exc, InvalidStatus):
                status = exc.response.status_code
        if isinstance(diagnostics, tuple) and len(diagnostics) == 6:
            phase, status = diagnostics[:2]
        code = getattr(exc, "provider_code", None)
        if code is None:
            code = getattr(exc, "error_code", None) or getattr(exc, "kind", None) or type(exc).__name__
        category = getattr(exc, "provider_error_type", None) or getattr(exc, "error_type", None) or getattr(exc, "kind", None) or type(exc).__name__
        if type(category) is not str:
            category = type(exc).__name__
        message = getattr(exc, "provider_message", None) or type(exc).__name__
        self.error(phase=getattr(exc, "phase", phase), code=code, error_type=category,
                   status=status, outcome=outcome, message=message,
                   provider_request_id=getattr(exc, "provider_request_id", None))

