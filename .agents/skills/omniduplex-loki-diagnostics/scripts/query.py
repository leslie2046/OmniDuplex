#!/usr/bin/env python3
"""Bounded, read-only query of OmniDuplex native events, with safe output."""
import argparse
from datetime import datetime, timezone
import http.client
import ipaddress
import json
import os
import re
import ssl
import stat
import sys
from urllib.parse import urlsplit, urlencode

SERVICES = ("head", "asr-api", "llm-api", "tts-api", "stage-asr", "stage-judge",
            "stage-llm", "stage-talker", "stage-code2wav")
EVENTS = {
    "runtime.started": "Native process entered its service lifecycle",
    "runtime.stopping": "Native process is stopping",
    "request.finished": "Native request reached its terminal state",
    "worker.capacity_rejected": "API worker rejected a request at capacity",
    "stage.starting": "Native GPU Stage entered startup",
    "stage.restarted": "Native GPU Stage process relaunched in the same container",
    "stage.exited": "Native GPU Stage process exit was observed",
    "stage.failed": "Native GPU Stage process reported a fixed failure code",
    "stage.routable": "Native Head observed a routable GPU Stage",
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
OUTCOMES = ("success", "closed", "session_closed", "empty", "failed", "cancelled",
            "timeout", "invalid", "too_large", "rate_limited", "network_error", "protocol_error")
STAGES = ("asr", "judge", "llm", "talker", "code2wav")
COMPONENTS = ("cascade", "aura", "asr", "llm", "tts") + tuple("stage_" + s for s in STAGES)
LEVELS = ("INFO", "WARN", "ERROR")
ERRORS = ("stage_nonzero_exit", "stage_uncaught_error")
MAX_BYTES = 1024 * 1024
DETAIL_EVENTS = frozenset(e for e in EVENTS if e.startswith("provider.")) | {"stage.error", "runtime.error", "llm.request.timing.finished"}
ERROR_EVENTS = frozenset({"provider.error", "provider.connection.failed", "stage.error", "runtime.error"})
RESULT_KINDS = ("partial", "final", "audio_first", "audio_progress", "audio_final", "tool_calls")
REQUEST_REF = re.compile(r"(?:provider|native)_[0-9a-f]{16}\Z")
PROVIDER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{7,63}\Z")
CONNECTION_ID = re.compile(r"(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12})\Z")
CREDENTIAL_PREFIX = re.compile(r"(?i)^(?:sk-|ghp_|gho_|ghu_|ghs_|ghr_|glsa_|xox[baprs]-|AIza|AKIA|od_sk_|bearer|basic)")


def clean_provider_id(value, secrets=(), *, connection=False):
    # Explicit provider-support/transport IDs may legitimately be UUIDs/long
    # hex strings. Do not apply general prose/blob matching to these two fields.
    pattern = CONNECTION_ID if connection else PROVIDER_ID
    if (isinstance(value, str) and pattern.fullmatch(value)
            and not CREDENTIAL_PREFIX.search(value)
            and not any(secret and secret in value for secret in secrets)):
        return value
    return None
IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z")
SAFE_CODE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z")
# Defense in depth for untrusted stored data, not a guarantee that arbitrary human text is secret-free.
# A value with credential/audio/blob/hidden-reasoning indicators is withheld in its entirety.
SENSITIVE = re.compile(
    r"(?i)(?:https?://|wss?://|data:[^,\s]{0,80};base64|data:audio|"
    r"\b(?:bearer|basic)\s+\S+|\b(?:sk-|ghp_|glsa_|xox[baprs]-)[A-Za-z0-9_-]+|\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+|"
    r"-----BEGIN [A-Z ]+PRIVATE KEY-----|<(?:think|analysis|reasoning|system)(?:[ >])|"
    r"\b(?:authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|password|secret|credentials?|cookie|session[_-]?id|audio(?:[_-]?base64)?|pcm|wav|reasoning[_-]?content|system[_-]?prompt|tool[_-]?arguments)\s*[\"']?\s*[:=])"
)
BLOB = re.compile(r"(?:[A-Za-z0-9+/_=-]{32,}|(?:\b[0-9A-Fa-f]{2}\s+){16,}|(?:-?\d{1,6}\s*,\s*){16,})")


def clean_detail(value, max_bytes, secrets=()):
    if not isinstance(value, str) or not value or any(not c.isprintable() and c not in "\n\t" for c in value):
        return None
    if len(value.encode("utf-8")) > max_bytes:
        return None
    if (SENSITIVE.search(value) or BLOB.search(value)
            or any(secret and secret in value for secret in secrets)):
        return None
    return value


def clean_identifier(value, pattern, secrets=(), limit=64):
    return clean_detail(value, limit, secrets) if isinstance(value, str) and pattern.fullmatch(value) else None


def bounded_number(value, lower, upper):
    if type(value) is int or (isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value)):
        n = int(value)
        if lower <= n <= upper:
            return n
    return None


def safe_bool(value):
    if type(value) is bool:
        return value
    if isinstance(value, str) and value in ("true", "false"):
        return value == "true"
    return None


ALIAS = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")


class DiagnosticError(Exception):
    """Messages here are fixed, controlled diagnostics; never echo upstream data."""


CONFIG_KEYS = frozenset({
    "OD_LOKI_QUERY_URL", "OD_LOKI_QUERY_GRAFANA_UID", "OD_LOKI_QUERY_AUTHORIZATION",
    "OD_LOKI_QUERY_API_KEY", "OD_LOKI_QUERY_TENANT", "OD_LOKI_QUERY_CA_FILE",
})


def operator_config(env):
    """Read only the owner-selected private config file, never discover secrets."""
    path = env.get("OD_LOKI_QUERY_CONFIG")
    if not path:
        return env
    if os.name != "posix" or not hasattr(os, "O_NOFOLLOW"):
        raise DiagnosticError("Private config file mode requires POSIX; use injected environment instead")
    if any(env.get(k) for k in CONFIG_KEYS):
        raise DiagnosticError("Use either private config file or injected query variables, not both")
    try:
        if not os.path.isabs(path):
            raise ValueError()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError()
            body = f.read(16385)
            if len(body) > 16384:
                raise ValueError()
        values = json.loads(body)
        if not isinstance(values, dict) or not set(values) <= CONFIG_KEYS or not all(isinstance(v, str) for v in values.values()):
            raise ValueError()
        return values
    except (OSError, ValueError, UnicodeError, RecursionError):
        raise DiagnosticError("Private Loki config unavailable or invalid; require owner-only regular JSON file") from None


def config(env):
    env = operator_config(env)
    base = env.get("OD_LOKI_QUERY_URL", "")
    if not base:
        raise DiagnosticError("OD_LOKI_QUERY_URL is not configured")
    if not re.fullmatch(r"https?://[A-Za-z0-9.\[\]:-]+(?:/[A-Za-z0-9_./-]*)?", base):
        raise DiagnosticError("Invalid Loki query base URL")
    try:
        u = urlsplit(base)
        port = u.port
        if not u.hostname or port == 0 or ".." in u.path.split("/") or "." in u.path.split("/"):
            raise ValueError()
        if u.path.rstrip("/").endswith(("/otlp", "/loki/api/v1/query_range", "/loki/api/v1/push")):
            raise ValueError()
        try:
            ip = ipaddress.ip_address(u.hostname)
        except ValueError:
            ip = None
        if ip and (ip.is_link_local or ip.is_unspecified or ip.is_multicast):
            raise ValueError()
        if u.hostname in ("metadata", "metadata.google.internal"):
            raise ValueError()
    except ValueError:
        raise DiagnosticError("Invalid Loki query base URL") from None
    loopback = u.hostname == "localhost" or bool(ip and ip.is_loopback)
    if u.scheme != "https" and not loopback:
        raise DiagnosticError("Remote Loki query requires verified HTTPS")

    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    auth = env.get("OD_LOKI_QUERY_AUTHORIZATION", "")
    key = env.get("OD_LOKI_QUERY_API_KEY", "")
    if auth and key:
        raise DiagnosticError("Choose one Loki query authentication method")
    for value in (auth, key):
        if value and (len(value) > 4096 or value != value.strip()
                      or any(not 32 <= ord(c) <= 126 for c in value)):
            raise DiagnosticError("Invalid Loki query credential format")
    if auth:
        if not re.fullmatch(r"(?:Basic|Bearer) [!-~]+", auth):
            raise DiagnosticError("Expected Basic or Bearer authorization")
        headers["Authorization"] = auth
    if key:
        headers["X-Api-Key"] = key
    tenant = env.get("OD_LOKI_QUERY_TENANT", "")
    if tenant:
        if not ALIAS.fullmatch(tenant):
            raise DiagnosticError("Expected exactly one configured Loki tenant")
        headers["X-Scope-OrgID"] = tenant
    uid = env.get("OD_LOKI_QUERY_GRAFANA_UID", "")
    if uid:
        if not ALIAS.fullmatch(uid):
            raise DiagnosticError("Invalid Grafana data source UID")
        if not auth or not auth.startswith("Bearer ") or tenant or key:
            raise DiagnosticError("Grafana proxy requires Bearer token and uses its configured data source tenant")
    prefix = ("/api/datasources/proxy/uid/" + uid) if uid else ""
    return u, headers, env.get("OD_LOKI_QUERY_CA_FILE") or None, prefix


def utc_ns(value):
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            raise ValueError()
        delta = dt.astimezone(timezone.utc) - datetime(1970, 1, 1, tzinfo=timezone.utc)
        return (delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000
    except (ValueError, OverflowError):
        raise DiagnosticError("Time must be ISO 8601 with timezone") from None


def parse(argv):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--service", choices=SERVICES)
    p.add_argument("--level", choices=LEVELS)
    p.add_argument("--event", choices=tuple(EVENTS))
    p.add_argument("--outcome", choices=OUTCOMES)
    p.add_argument("--stage", choices=STAGES)
    p.add_argument("--error-code", help="Exact fixed/bounded error code (not full error text)")
    p.add_argument("--request-ref", help="Exact synthetic provider_/native_ request reference")
    p.add_argument("--provider-request-id", help="Exact safe provider support request ID, if observed")
    p.add_argument("--connection-id", help="Exact safe actual connection ID, if observed")
    p.add_argument("--include-content", action="store_true", help="Return bounded visible textual provider results only when specifically authorized")
    p.add_argument("--node", help="Known Collector alias; omit if node attribution unavailable")
    p.add_argument("--start", help="ISO 8601 with timezone; requires --end")
    p.add_argument("--end", help="ISO 8601 with timezone; requires --start")
    p.add_argument("--minutes", type=int, default=15, help="Relative window, 1–60 minutes")
    p.add_argument("--limit", type=int, default=100, help="Rows 1–500; one request, no automatic pagination")
    a = p.parse_args(argv)
    if not 1 <= a.limit <= 500 or not 1 <= a.minutes <= 60:
        raise DiagnosticError("Query bounds: 1–60 minutes, 1–500 rows")
    if a.node and not ALIAS.fullmatch(a.node):
        raise DiagnosticError("Invalid node alias")
    if a.error_code and not clean_identifier(a.error_code, SAFE_CODE):
        raise DiagnosticError("Invalid error code")
    if a.request_ref and not REQUEST_REF.fullmatch(a.request_ref):
        raise DiagnosticError("Invalid synthetic request reference")
    if ((a.provider_request_id and not clean_provider_id(a.provider_request_id))
            or (a.connection_id and not clean_provider_id(a.connection_id, connection=True))):
        raise DiagnosticError("Invalid provider support/connection ID")
    if bool(a.start) != bool(a.end):
        raise DiagnosticError("Supply both absolute start and end")
    end = utc_ns(a.end) if a.end else utc_ns(datetime.now(timezone.utc).isoformat())
    start = utc_ns(a.start) if a.start else end - a.minutes * 60 * 1_000_000_000
    if start < 0 or not 0 < end-start <= 3600 * 1_000_000_000:
        raise DiagnosticError("Absolute time range must be within one hour")
    query = ('{service_name="omniduplex-' + a.service + '"}' if a.service else
             '{service_name=~"omniduplex-(' + "|".join(SERVICES) + ')"}')
    for field, value in (("severity_text", a.level), ("omniduplex_event", a.event),
                         ("omniduplex_outcome", a.outcome), ("omniduplex_stage", a.stage),
                         ("omniduplex_error_code", a.error_code), ("omniduplex_request_ref", a.request_ref),
                         ("omniduplex_provider_request_id", a.provider_request_id),
                         ("omniduplex_connection_id", a.connection_id), ("omniduplex_node", a.node)):
        if value:
            query += " | " + field + "=" + json.dumps(value)
    return query, start, end, a.limit, a.node, a.include_content


def selected_fields(fields, node, *, include_content=False, trusted_event=False, secrets=()):
    safe = {}
    for field, allowed in (
        ("service_name", tuple("omniduplex-" + s for s in SERVICES)),
        ("severity_text", LEVELS), ("omniduplex_component", COMPONENTS),
        ("omniduplex_event", EVENTS), ("omniduplex_outcome", OUTCOMES),
        ("omniduplex_stage", STAGES), ("omniduplex_error_code", ERRORS),
    ):
        v = fields.get(field)
        if isinstance(v, str) and v in allowed:
            safe[field] = v
    duration = fields.get("omniduplex_duration_ms")
    if type(duration) is int or (isinstance(duration, str) and re.fullmatch(r"[0-9]{1,8}", duration)):
        n = int(duration)
        if 0 <= n <= 86400000:
            safe["omniduplex_duration_ms"] = n
    # Report only the explicitly requested trusted alias, never arbitrary metadata.
    if node and fields.get("omniduplex_node") == node:
        safe["omniduplex_node"] = node
    event = safe.get("omniduplex_event")
    if trusted_event and event in DETAIL_EVENTS:
        for field, pattern, limit in (("provider", IDENTIFIER, 48), ("model", IDENTIFIER, 128),
                                      ("transport", IDENTIFIER, 16), ("phase", IDENTIFIER, 48),
                                      ("error_type", IDENTIFIER, 64), ("error_code", IDENTIFIER, 64)):
            key = "omniduplex_" + field
            raw = fields.get(key)
            if field == "error_code" and type(raw) is int and 0 <= raw <= 2**31 - 1:
                raw = str(raw)
            value = clean_identifier(raw, pattern, secrets, limit)
            if value is not None:
                safe[key] = value
        for field, low, high in (("http_status", 100, 599), ("audio_bytes", 0, 1 << 40)):
            key = "omniduplex_" + field
            n = bounded_number(fields.get(key), low, high)
            if n is not None:
                safe[key] = n
        if event == "provider.request.finished" and safe.get("omniduplex_provider") == "volcengine_seed3":
            for field in ("first_text_ms", "last_text_ms", "end_start_ms", "end_sent_ms",
                          "first_audio_ms", "last_audio_ms", "terminal_ms", "text_chunks", "text_chars"):
                key = "omniduplex_" + field
                n = bounded_number(fields.get(key), 0, 86_400_000)
                if n is not None:
                    safe[key] = n
            for field, allowed in (("end_command", ("flush", "close")),
                                 ("end_state_at_terminal", ("not_started", "sending", "sent")),
                                   ("terminal", ("flushed", "closed", "invalid_final", "error"))):
                key = "omniduplex_" + field
                if fields.get(key) in allowed:
                    safe[key] = fields[key]
        if event == "provider.request.timing.finished" and safe.get("service_name") == "omniduplex-tts-api":
            for field in (
                    "accepted_ms", "first_frame_ms", "resolver_start_ms", "resolver_end_ms",
                    "pool_start_ms", "pool_end_ms", "first_effective_text_ms", "adapter_start_ms",
                    "adapter_ready_ms", "ws_open_start_ms", "ws_open_end_ms", "provider_connected_ms",
                    "provider_init_start_ms", "provider_init_sent_ms", "provider_ready_ms", "append_start_ms",
                    "append_end_ms", "wire_text_start_ms", "wire_text_sent_ms", "first_pcm_ms",
                    "total_ms", "resolver_queue_ms", "resolver_available_ms", "resolver_choice_ms",
                    "resolver_config_ms", "resolver_lookup_ms",
                    "resolver_http_start_ms", "resolver_cache_wait_start_ms", "resolver_cache_wait_end_ms",
                    "resolver_http_dispatch_ms", "resolver_tcp_start_ms", "resolver_tcp_end_ms", "resolver_tls_start_ms",
                    "resolver_tls_end_ms", "resolver_request_sent_ms", "resolver_headers_ms", "resolver_body_ms",
                    "resolver_json_ms", "resolver_validated_ms", "resolver_server_input_ms", "resolver_server_return_ms",
                    "resolver_server_encode_ms", "resolver_server_handler_ms", "resolver_body_bytes",
            ):
                key = "omniduplex_tts_" + field
                n = bounded_number(fields.get(key), 0, 2**20 if field == "resolver_body_bytes" else 86_400_000)
                if n is not None:
                    safe[key] = n
        if event == "llm.request.timing.finished" and safe.get("service_name") in ("omniduplex-head","omniduplex-llm-api"):
            for field in ('head_dispatch_ms', 'head_task_start_ms', 'head_rpc_end_ms', 'head_first_output_enqueued_ms', 'head_terminal_enqueued_ms', 'head_first_output_dequeued_ms', 'head_terminal_dequeued_ms', 'head_rpc_start_ms', 'head_request_sent_ms', 'head_headers_ms', 'head_first_text_ms', 'head_terminal_ms', 'request_parse_end_ms', 'resolver_start_ms', 'resolver_end_ms', 'pool_start_ms', 'pool_end_ms', 'http_start_ms', 'tcp_start_ms', 'tcp_end_ms', 'tls_start_ms', 'tls_end_ms', 'http_headers_send_start_ms', 'http_request_sent_ms', 'http_headers_ms', 'first_sse_ms', 'first_text_ms', 'provider_terminal_ms', 'drain_end_ms', 'total_ms'):
                key="omniduplex_llm_"+field
                n=bounded_number(fields.get(key),0,86_400_000)
                if n is not None:safe[key]=n
        if event == "provider.resolver.timing.finished" and safe.get("service_name") in ("omniduplex-asr-api", "omniduplex-llm-api"):
            for field in ("cache_wait_start_ms", "cache_wait_end_ms", "http_dispatch_ms",
                          "tcp_start_ms", "tcp_end_ms", "tls_start_ms", "tls_end_ms",
                          "request_sent_ms", "headers_ms", "body_ms", "validated_ms", "total_ms",
                          "server_queue_ms", "server_lookup_ms", "server_input_ms", "server_return_ms",
                          "server_encode_ms", "server_handler_ms", "body_bytes"):
                key = "omniduplex_resolver_" + field
                n = bounded_number(fields.get(key), 0, 2**20 if field == "body_bytes" else 86_400_000)
                if n is not None:
                    safe[key] = n
        if event in ("stage.error", "runtime.error") and fields.get("omniduplex_source") in ("vllm", "vllm_omni"):
            safe["omniduplex_source"] = fields["omniduplex_source"]
            line = bounded_number(fields.get("omniduplex_source_line"), 1, 1_000_000)
            if line is not None:
                safe["omniduplex_source_line"] = line
        ref = fields.get("omniduplex_request_ref")
        if isinstance(ref, str) and REQUEST_REF.fullmatch(ref):
            safe["omniduplex_request_ref"] = ref
        if event.startswith("provider."):
            for key in ("omniduplex_provider_request_id", "omniduplex_connection_id"):
                provider_id = clean_provider_id(fields.get(key), secrets, connection=(key == "omniduplex_connection_id"))
                if provider_id is not None:
                    safe[key] = provider_id
        for field in ("reused", "truncated"):
            key = "omniduplex_" + field
            value = safe_bool(fields.get(key))
            if value is not None:
                safe[key] = value
        kind = fields.get("omniduplex_result_kind")
        if event == "provider.result" and isinstance(kind, str) and kind in RESULT_KINDS:
            safe["omniduplex_result_kind"] = kind
            if (kind in ("partial", "final") and "omniduplex_text" in fields
                    and safe.get("service_name") in ("omniduplex-asr-api", "omniduplex-llm-api")
                    and fields.get("omniduplex_component") in (None, "asr", "llm")):
                value = clean_detail(fields.get("omniduplex_text"), 2048, secrets) if include_content else None
                safe["omniduplex_text"] = value if value is not None else "[content withheld]"
        if event in ERROR_EVENTS and "omniduplex_message" in fields:
            value = clean_detail(fields.get("omniduplex_message"), 512, secrets)
            safe["omniduplex_message"] = value if value is not None else "[message withheld]"
    return safe


def safe_rows(payload, start, end, limit, node, include_content=False, secrets=()):
    if not isinstance(payload, dict) or payload.get("status") != "success":
        raise DiagnosticError("Unexpected Loki response status")
    data = payload.get("data")
    if not isinstance(data, dict) or data.get("resultType") != "streams" or not isinstance(data.get("result"), list):
        raise DiagnosticError("Expected Loki log streams")
    rows = []
    seen = 0
    for stream in data["result"]:
        if not isinstance(stream, dict) or not isinstance(stream.get("stream"), dict) or not isinstance(stream.get("values"), list):
            raise DiagnosticError("Malformed Loki log stream")
        for value in stream["values"]:
            seen += 1
            if seen > limit:
                raise DiagnosticError("Loki returned more rows than requested")
            if not isinstance(value, list) or len(value) < 2 or not isinstance(value[0], str) or not re.fullmatch(r"[0-9]{1,20}", value[0]):
                raise DiagnosticError("Malformed Loki log timestamp")
            ns = int(value[0])
            if not start <= ns < end:
                continue
            fields = dict(stream["stream"])
            if len(value) >= 3 and isinstance(value[2], dict):
                fields.update({k: v for k, v in value[2].items() if k != "service_name"})
            event = fields.get("omniduplex_event")
            trusted_event = isinstance(event, str) and event in EVENTS and value[1] == EVENTS[event]
            safe = selected_fields(fields, node, include_content=include_content,
                                   trusted_event=trusted_event, secrets=secrets)
            if "service_name" not in safe:
                continue
            # Never print raw body or unknown metadata, even for matching service.
            event = safe.get("omniduplex_event")
            safe["message"] = EVENTS[event] if event and value[1] == EVENTS[event] else "[body withheld]"
            safe["timestamp_ns"] = value[0]
            rows.append(safe)
    return sorted(rows, key=lambda r: int(r["timestamp_ns"]), reverse=True), seen


def run(argv, env):
    query, start, end, limit, node, include_content = parse(argv)
    u, headers, ca, prefix = config(env)
    auth = headers.get("Authorization", "")
    secrets = (auth, auth.partition(" ")[2], headers.get("X-Api-Key", ""))
    # Explicit endpoint only; stdlib direct connection has no proxies or redirects.
    # TLS uses OS trust or an operator-supplied CA; verification cannot be disabled.
    conn = None
    try:
        if u.scheme == "https":
            conn = http.client.HTTPSConnection(u.hostname, u.port, timeout=10,
                                                context=ssl.create_default_context(cafile=ca))
        else:
            conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
        path = u.path.rstrip("/") + prefix + "/loki/api/v1/query_range?" + urlencode({
            "query": query, "start": start, "end": end, "limit": limit, "direction": "backward"
        })
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            status = response.status
            raise DiagnosticError("Loki query returned HTTP %d" % status)
        if response.getheader("Content-Encoding", "identity").lower() != "identity":
            raise DiagnosticError("Unexpected compressed Loki response")
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise DiagnosticError("Loki response exceeds 1 MiB; narrow the range")
        try:
            result = json.loads(body)
        except (UnicodeError, ValueError, RecursionError):
            raise DiagnosticError("Invalid Loki JSON response") from None
        rows, seen = safe_rows(result, start, end, limit, node, include_content, secrets)
        return {"start_ns": str(start), "end_ns": str(end), "rows": rows,
                "returned": len(rows), "source_rows": seen, "possibly_truncated": seen >= limit}
    except (OSError, http.client.HTTPException, ValueError):
        raise DiagnosticError("Loki query transport/TLS failed") from None
    finally:
        if conn:
            conn.close()


def main():
    try:
        result = run(sys.argv[1:], os.environ)
    except DiagnosticError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
