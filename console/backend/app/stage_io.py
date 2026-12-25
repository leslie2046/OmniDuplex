"""Private Stage observations. Never use this module for public trace events."""
import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from pathlib import Path

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from .models import RealtimeSession, RealtimeStageIO, User
from .provider_credentials import CredentialError, decrypt, encrypt

PROOF_FIELD = "omniduplex_stage_io_proof"
CONTENT_FIELD = "omniduplex_stage_io"
PROOF_DOMAIN = b"omniduplex-stage-io-v1\0"
STAGE_LIMIT = 64 * 1024
SESSION_LIMIT = 512 * 1024
MAX_RECORDS = 128
HEX_REF = re.compile(r"[0-9a-f]{64}\Z")
# Native Cascade roles; the codec receives tokens, not text, and its internal
# payload must not be treated as a synthetic text-to-speech observation.
LABELS = {
    "0": {"输入", "输出"},
    "1": {"输入", "系统提示词", "上下文", "输出", "输出 · 判定结果", "Final Answer"},
    "2": {"输入", "系统提示词", "上下文", "输出", "输出 · 工具调用", "Final Answer"},
    "3": {"输入", "输出"},
    "5": {"输入", "输出"},
}
# Defense in depth on *text* supplied by the trusted capture. Credentials,
# provider headers/tool parameters must not enter the structured capture in
# the first place. These are conservative redactions of recognizable patterns,
# not a generic guarantee that conversational prose contains no private facts.
_SECRET = re.compile(
    r"""(?i)(["']?(?:authorization|proxy-authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|secret(?:[_-]?key)?|password|cookie|set-cookie|reasoning_content|reasoning|chain_of_thought)["']?\s*[:=]\s*)(?:"[^"\n]*"|'[^'\n]*'|[^\r\n,;}]+)"""
)
_BEARER = re.compile(r"(?i)\b(?:bearer|basic)\s+[A-Za-z0-9._~+/=-]+")
_PROOF = re.compile(r"odr1_[A-Za-z0-9_-]{1,4096}\.[0-9a-f]{64}")
_URL_CREDS = re.compile(r"(?i)(https?://)[^\s/@]+:[^\s/@]+@")
_URL_QUERY = re.compile(r"(?i)(https?://[^\s<>?]+)\?[^\s<>]+")
_PEM = re.compile(r"-----BEGIN [^\n]*PRIVATE KEY-----[\s\S]*?(?:-----END [^\n]*PRIVATE KEY-----|$)")
_THINK = re.compile(r"(?is)<(?:think|analysis|reasoning)\b[^>]*>.*?(?:</(?:think|analysis|reasoning)>|$)")
_TOKEN = re.compile(r"(?i)\b(?:od_sk_[A-Za-z0-9_-]{12,}|sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{16,}|AKIA[A-Z0-9]{16})\b")
_DATA = re.compile(r"(?i)data:[^\s;,]*;base64,[A-Za-z0-9+/=_-]+")
_BASE64 = re.compile(r"(?<![A-Za-z0-9+/=_-])[A-Za-z0-9+/_-]{80,}={0,2}(?![A-Za-z0-9+/=_-])")


def proof(key, *, clock=time.time):
    claims = {"exp": int(clock()) + 60, "nonce": secrets.token_hex(16)}
    encoded = base64.urlsafe_b64encode(json.dumps(claims, separators=(",", ":"), ensure_ascii=True).encode()).decode().rstrip("=")
    return "odr1_" + encoded + "." + hmac.new(key.encode(), PROOF_DOMAIN + encoded.encode(), hashlib.sha256).hexdigest()


def has_private(value):
    if isinstance(value, dict):
        return any(k in (PROOF_FIELD, CONTENT_FIELD) or has_private(v) for k, v in value.items())
    if isinstance(value, list):
        return any(has_private(v) for v in value)
    return False


def strip_private(value):
    """Unexpected placements are removed too, but never collected."""
    if isinstance(value, dict):
        for key in list(value):
            if key in (PROOF_FIELD, CONTENT_FIELD):
                value.pop(key)
            else:
                strip_private(value[key])
    elif isinstance(value, list):
        for entry in value:
            strip_private(entry)


def extract_private(event):
    """Return only canonical upstream snapshots; erase all private markers."""
    snapshots = []
    for container in (event, event.get("response"), event.get("item")):
        metadata = container.get("metadata") if isinstance(container, dict) else None
        namespace = metadata.get("vllm_omni") if isinstance(metadata, dict) else None
        value = namespace.get(CONTENT_FIELD) if isinstance(namespace, dict) else None
        if isinstance(value, list) and len(value) <= 5:
            snapshots.extend(value)
    strip_private(event)
    return snapshots


def clean_text(value):
    value = _THINK.sub("[内部推理已省略]", value)
    value = _PEM.sub("[已脱敏]", value)
    value = _SECRET.sub(r"\1[已脱敏]", value)
    for pattern in (_BEARER, _PROOF, _TOKEN, _DATA, _BASE64):
        value = pattern.sub("[已脱敏]", value)
    value = _URL_CREDS.sub(r"\1[已脱敏]@", value)
    value = _URL_QUERY.sub(r"\1?[已脱敏]", value)
    # Keep only useful layout controls; discard NUL, escape and bidi controls.
    return "".join(c for c in value if c in "\n\r\t" or
                   (c >= " " and not 0x7f <= ord(c) <= 0x9f and
                    ord(c) not in {*range(0x202a, 0x202f), *range(0x2066, 0x206a)}))


def header(snapshot):
    """Fast schema/size admission; called on the realtime relay."""
    if not isinstance(snapshot, dict) or set(snapshot) != {"request_ref", "stage_id", "status", "fields"}:
        return None
    ref, stage = snapshot["request_ref"], snapshot["stage_id"]
    if not isinstance(ref, str) or not HEX_REF.fullmatch(ref) or not isinstance(stage, str) or stage not in LABELS:
        return None
    status, raw = snapshot["status"], snapshot["fields"]
    if status not in ("recorded", "partial") or not isinstance(raw, list) or not 1 <= len(raw) <= 7:
        return None
    seen, size = set(), 1024
    for item in raw:
        if not isinstance(item, dict) or not {"label", "value"} <= item.keys() or item.keys() - {"label", "value", "truncated"}:
            return None
        label, value = item["label"], item["value"]
        truncated = item.get("truncated", False)
        if (not isinstance(label, str) or label not in LABELS[stage] or label in seen
                or not isinstance(value, str) or type(truncated) is not bool):
            return None
        seen.add(label)
        audio = (stage == "0" and label == "输入") or (stage in ("3", "5") and label == "输出")
        if audio and value != "[音频]":
            return None
        # Python Unicode stores up to four bytes/codepoint. Refuse unbounded
        # upstream payloads before hashing or queueing. Native emits bounded
        # snapshots; 4x accommodates CJK and escaping prior to redaction.
        size += len(value)
        if size > STAGE_LIMIT * 4:
            return None
    return ref, stage, status


def project(snapshot):
    """Strict, byte-bounded text-only projection. Performed off the relay."""
    admitted = header(snapshot)
    if admitted is None:
        return None
    ref, stage, status = admitted
    raw = snapshot["fields"]
    fields = []
    # Budget includes JSON framing and UTF-8; do not regex unbounded values.
    remaining = STAGE_LIMIT - 1024
    for item in raw:
        label, value = item["label"], item["value"]
        truncated = item.get("truncated", False)
        if len(value) > STAGE_LIMIT * 2:
            # Do not truncate a secret into a recognizable prefix. Drop the
            # whole oversized field rather than examine unbounded text.
            value, truncated = "[内容过长，未记录]", True
        else:
            value = clean_text(value)
        encoded = json.dumps(value, ensure_ascii=False).encode("utf-8")
        if len(encoded) > remaining:
            # JSON escaping may increase bytes. Try a safe UTF-8 prefix,
            # recompute escaped size and shrink as needed.
            value = value.encode("utf-8")[:max(0, remaining - 4)].decode("utf-8", errors="ignore")
            while len(json.dumps(value, ensure_ascii=False).encode()) > remaining and value:
                value = value[:len(value)//2]
            truncated = True
        field = {"label": label, "value": value, "truncated": truncated}
        remaining = max(2, remaining - len(json.dumps(field, ensure_ascii=False).encode()))
        fields.append(field)
    if any(f["truncated"] for f in fields):
        status = "partial"
    projected = {"status": status, "fields": fields}
    raw = json.dumps(projected, ensure_ascii=False, separators=(",", ":"))
    if len(raw.encode()) > STAGE_LIMIT:
        return None
    return ref, stage, projected, raw


def identity(session_id, ref, stage):
    return "stage-io:" + session_id + ":" + ref + ":" + stage


def key_dir(cfg):
    # Separate encrypted content from provider secrets. The already-backed-up
    # credential volume contains this directory; the RSA key is issuer scoped.
    return Path(cfg.provider_key_dir) / "stage_io"


def persist(engine, cfg, session_id, batch):
    with engine.begin() as db:
        # Session-specific lock for the content budget; do not hold a row
        # lock on an active RealtimeSession / admission lease.
        lock = int.from_bytes(hashlib.sha256(("stage-io:" + session_id).encode()).digest()[:8], "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": lock})
        owner = db.execute(select(User.issuer, RealtimeSession.trace_enabled)
            .join(RealtimeSession, User.id == RealtimeSession.user_id)
            .where(RealtimeSession.id == session_id)).one_or_none()
        if not owner or not owner.trace_enabled:
            return
        issuer = owner.issuer
        total = db.scalar(select(func.coalesce(func.sum(RealtimeStageIO.size_bytes), 0))
                          .where(RealtimeStageIO.session_id == session_id))
        count = db.scalar(select(func.count()).select_from(RealtimeStageIO)
                          .where(RealtimeStageIO.session_id == session_id))
        # Never regenerate a missing encryption key for an issuer whose Stage
        # history still depends on it.
        existing = db.scalar(select(RealtimeStageIO.session_id).join(
            RealtimeSession, RealtimeSession.id == RealtimeStageIO.session_id).join(
            User, User.id == RealtimeSession.user_id).where(User.issuer == issuer).limit(1))
        for ref, stage, payload, raw in batch:
            keys = (RealtimeStageIO.session_id == session_id, RealtimeStageIO.request_ref == ref,
                    RealtimeStageIO.stage_id == stage)
            old = db.execute(select(RealtimeStageIO.status, RealtimeStageIO.size_bytes).where(*keys)).one_or_none()
            if old and old.status == "recorded":
                continue
            size = len(raw.encode())
            delta = size - (old.size_bytes if old else 0)
            if total + delta > SESSION_LIMIT or (not old and count >= MAX_RECORDS):
                continue
            ciphertext = encrypt(key_dir(cfg), issuer, identity(session_id, ref, stage), raw,
                                 create=existing is None)
            stmt = insert(RealtimeStageIO).values(session_id=session_id, request_ref=ref, stage_id=stage,
                        status=payload["status"], ciphertext=ciphertext, size_bytes=size)
            db.execute(stmt.on_conflict_do_update(index_elements=["session_id", "request_ref", "stage_id"],
                set_={"status": stmt.excluded.status, "ciphertext": stmt.excluded.ciphertext,
                      "size_bytes": stmt.excluded.size_bytes},
                where=(RealtimeStageIO.status == "partial")))
            total += delta
            if not old:
                count += 1
            existing = session_id


def read(cfg, issuer, row):
    try:
        raw = decrypt(key_dir(cfg), issuer, identity(row.session_id, row.request_ref, row.stage_id), row.ciphertext)
        return json.loads(raw)
    except (CredentialError, ValueError, TypeError):
        return {"status": "unavailable", "fields": []}


class Writer:
    """Separate bounded async persistence path: content never enters TraceWriter."""
    def __init__(self, engine, cfg, session_id, salt):
        self.engine, self.cfg, self.session_id, self.salt = engine, cfg, session_id, salt
        self.queue = asyncio.Queue(maxsize=8)
        self.bytes = 0
        self.seen = {}
        self.task = asyncio.create_task(self.run())

    def observe(self, snapshots):
        for snapshot in snapshots:
            try:
                result = header(snapshot)
                if result is None:
                    continue
                ref, stage, status = result
                # Small bounded serialization for dedup; the CPU-heavier
                # redaction and crypto happen exclusively in the worker.
                encoded = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).encode()
                size = len(encoded)
                if size > STAGE_LIMIT * 4:
                    continue
                ref = self.salt("native_request", ref)
                key = (ref, stage)
                previous = self.seen.get(key)
                signature = (status, hashlib.sha256(encoded).hexdigest())
                if previous is not None and (previous[0] == "recorded" or previous == signature):
                    continue
                if self.bytes + size > SESSION_LIMIT or len(self.seen) >= MAX_RECORDS and key not in self.seen:
                    continue
                self.queue.put_nowait((ref, snapshot))
            except (asyncio.QueueFull, UnicodeError, ValueError, TypeError, RecursionError):
                continue
            self.bytes += size
            self.seen[key] = signature

    def persist_batch(self, batch):
        safe = []
        for ref, snapshot in batch:
            result = project(snapshot)
            if result is not None:
                _, stage, payload, raw = result
                safe.append((ref, stage, payload, raw))
        if safe:
            persist(self.engine, self.cfg, self.session_id, safe)

    async def run(self):
        while True:
            first = await self.queue.get()
            if first is None:
                return
            batch = [first]
            stop = False
            while not self.queue.empty() and len(batch) < 8:
                item = self.queue.get_nowait()
                if item is None:
                    stop = True
                    break
                batch.append(item)
            try:
                await asyncio.to_thread(self.persist_batch, batch)
            except Exception:
                # Isolate disk/DB/key failures; raw text never enters logs.
                pass
            if stop:
                return

    async def close(self):
        try:
            async with asyncio.timeout(1):
                await self.queue.put(None)
                await self.task
        except TimeoutError:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
