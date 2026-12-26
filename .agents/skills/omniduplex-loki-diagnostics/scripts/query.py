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
}
OUTCOMES = ("success", "closed", "session_closed", "empty", "failed", "cancelled",
            "timeout", "invalid", "too_large", "rate_limited", "network_error", "protocol_error")
STAGES = ("asr", "judge", "llm", "talker", "code2wav")
COMPONENTS = ("cascade", "aura", "asr", "llm", "tts") + tuple("stage_" + s for s in STAGES)
LEVELS = ("INFO", "WARN", "ERROR")
ERRORS = ("stage_nonzero_exit", "stage_uncaught_error")
MAX_BYTES = 1024 * 1024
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
    p.add_argument("--error-code", choices=ERRORS)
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
                         ("omniduplex_error_code", a.error_code), ("omniduplex_node", a.node)):
        if value:
            query += " | " + field + "=" + json.dumps(value)
    return query, start, end, a.limit, a.node


def selected_fields(fields, node):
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
    return safe


def safe_rows(payload, start, end, limit, node):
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
                fields.update(value[2])
            safe = selected_fields(fields, node)
            if "service_name" not in safe:
                continue
            # Never print raw body or unknown metadata, even for matching service.
            event = safe.get("omniduplex_event")
            safe["message"] = EVENTS[event] if event and value[1] == EVENTS[event] else "[body withheld]"
            safe["timestamp_ns"] = value[0]
            rows.append(safe)
    return sorted(rows, key=lambda r: int(r["timestamp_ns"]), reverse=True), seen


def run(argv, env):
    query, start, end, limit, node = parse(argv)
    u, headers, ca, prefix = config(env)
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
        rows, seen = safe_rows(result, start, end, limit, node)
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
