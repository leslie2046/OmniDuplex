"""Private MCP capture; no content in the ordinary trace writer."""
import asyncio
import hashlib
import json
import re

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from .models import RealtimeSession, RealtimeToolIO, User
from .provider_credentials import CredentialError, decrypt, encrypt
from .stage_io import Writer, clean_text, key_dir, STAGE_LIMIT, SESSION_LIMIT, MAX_RECORDS
from .mcp_trace import TERMINAL

REF = re.compile(r"[0-9a-f]{32}\Z")
PRIVATE_KEY = re.compile(r"(?i)(?:authorization|cookie|password|secret|token|api[-_ ]?key|access[-_ ]?key|private[-_ ]?key|reasoning|chain[-_ ]?of[-_ ]?thought|audio|base64|binary|blob)")


def sanitize(value, depth=0):
    if depth > 24:
        return "[嵌套过深，未记录]"
    if isinstance(value, dict):
        if str(value.get("type", "")).lower() in {"audio", "image", "resource_blob", "blob"}:
            return "[媒体内容已省略]"
        return {clean_text(k): ("[已脱敏]" if PRIVATE_KEY.search(k) or k.lower() == "data" else sanitize(v, depth+1))
                for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize(v, depth+1) for v in value]
    if isinstance(value, str):
        if value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
                cleaned = sanitize(parsed, depth+1)
                return value if cleaned == parsed else json.dumps(cleaned, ensure_ascii=False, allow_nan=False)
            except (ValueError, RecursionError):
                return "[无法安全解析结构化内容，未记录]"
        return clean_text(value)
    return value


def safe_text(value, *, object_only=False):
    try:
        decoded = json.loads(value)
        if object_only and not isinstance(decoded, dict):
            return None
        cleaned = sanitize(decoded)
        return (json.dumps(cleaned, ensure_ascii=False, indent=2, allow_nan=False),
                cleaned != decoded or "[redacted]" in value)
    except (ValueError, RecursionError):
        return None


def project(request_id, arguments, output, status):
    if not REF.fullmatch(request_id) or status not in TERMINAL:
        return None
    fields = []
    arg = safe_text(arguments, object_only=True) if arguments is not None and status != "tool_not_authorized" else None
    result = safe_text(output) if output is not None and status in {"completed", "tool_error"} else None
    if status not in {"completed", "tool_error", "cancelled"}:
        result = ("本地执行错误：" + status, False)
    for label, value in (("输入", arg), ("输出", result)):
        if value is None:
            continue
        value, redacted = value
        limit = (STAGE_LIMIT - 1024)//2
        truncated = len(json.dumps(value, ensure_ascii=False).encode()) > limit
        if truncated:
            value = value.encode()[:limit-8].decode(errors="ignore")
            while len(json.dumps(value, ensure_ascii=False).encode()) > limit:
                value = value[:len(value)//2]
        fields.append(dict(label=label, value=value, truncated=truncated, redacted=redacted))
    if not fields:
        return None
    state = "recorded" if status in {"completed", "tool_error"} and arg is not None and result is not None and not any(f["truncated"] for f in fields) else "partial"
    payload = dict(status=state, fields=fields)
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return request_id, payload, raw


def identity(session, ref):
    return f"tool-io:{session}:{ref}"


def persist(engine, cfg, session_id, batch):
    with engine.begin() as db:
        lock = int.from_bytes(hashlib.sha256(("tool-io:"+session_id).encode()).digest()[:8], "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": lock})
        owner = db.execute(select(User.issuer, RealtimeSession.mcp_trace_enabled)
            .join(RealtimeSession, User.id == RealtimeSession.user_id)
            .where(RealtimeSession.id == session_id)).one_or_none()
        if not owner or not owner.mcp_trace_enabled:
            return
        issuer = owner.issuer
        total, count = db.execute(select(func.coalesce(func.sum(RealtimeToolIO.size_bytes), 0), func.count())
            .where(RealtimeToolIO.session_id == session_id)).one()
        existing = db.scalar(select(RealtimeToolIO.session_id).join(
            RealtimeSession, RealtimeSession.id == RealtimeToolIO.session_id).join(
            User, User.id == RealtimeSession.user_id).where(User.issuer == issuer).limit(1))
        for ref, payload, raw in batch:
            size = len(raw.encode())
            if size > STAGE_LIMIT or total + size > SESSION_LIMIT or count >= MAX_RECORDS:
                continue
            if db.scalar(select(RealtimeToolIO.request_id).where(
                RealtimeToolIO.session_id == session_id, RealtimeToolIO.request_id == ref)):
                continue
            encrypted = encrypt(key_dir(cfg)/"tool_io", issuer, identity(session_id, ref), raw, create=existing is None)
            db.execute(insert(RealtimeToolIO).values(session_id=session_id, request_id=ref,
                status=payload["status"], ciphertext=encrypted, size_bytes=size).on_conflict_do_nothing())
            existing = session_id
            total += size
            count += 1


def read(cfg, issuer, row):
    try:
        return json.loads(decrypt(key_dir(cfg)/"tool_io", issuer, identity(row.session_id, row.request_id), row.ciphertext))
    except (CredentialError, ValueError, TypeError):
        return {"status": "unavailable", "fields": []}


class ToolIOWriter(Writer):
    def __init__(self, engine, cfg, session_id):
        super().__init__(engine, cfg, session_id, None)
        self.hotpath_kind = "tool_io_persist"

    def observe(self, ref, arguments, output, status):
        try:
            if not REF.fullmatch(ref) or status not in TERMINAL or ref in self.seen:
                return
            if any(v is not None and (not isinstance(v, str) or len(v) > STAGE_LIMIT) for v in (arguments, output)):
                return
            size = sum(len(v.encode()) for v in (arguments, output) if v is not None) + 256
            if self.bytes + size > SESSION_LIMIT or len(self.seen) >= MAX_RECORDS:
                return
            self.queue.put_nowait((ref, arguments, output, status))
        except (asyncio.QueueFull, ValueError, TypeError, UnicodeError):
            return
        self.bytes += size
        self.seen[ref] = True

    def persist_batch(self, batch):
        rows = [row for args in batch if (row := project(*args)) is not None]
        if rows:
            persist(self.engine, self.cfg, self.session_id, rows)
