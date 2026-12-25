"""Bounded, opt-in private per-stage observations. Never serialize arbitrary model data."""
import base64
import hashlib
import hmac
import json
import re
import time
from collections.abc import Mapping

FIELD = "omniduplex_stage_io_proof"
ENABLED = "_od_stage_io_enabled"
PROMPT_FIELDS = "_od_stage_io_fields"
WIRE = "omniduplex_stage_io"
DOMAIN = b"omniduplex-stage-io-v1\0"
MAX_FIELD = 12 * 1024
MAX_STAGE = 48 * 1024
# Only text from approved, explicit fields. Never dump configs, provider metadata,
# auth headers, reasoning_content, tool arguments or audio/tensor representations.
_PRIVATE = re.compile(r'(?i)(authorization|api[_ -]?key|access[_ -]?token|secret[_ -]?key|password|bearer|client[_ -]?secret|token)(\s*["\']?\s*[:=]?\s*["\']?)([^\s,"\';}\]]{4,})')
_TOKEN = re.compile(r"(?i)\b(?:od_sk_[A-Za-z0-9_-]{12,}|sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9_]{16,}|AKIA[A-Z0-9]{16})\b")
_URI_QUERY = re.compile(r"(?i)(https?://[^\s<>?]+)\?[^\s<>]+")
_LONG = re.compile(r'[A-Za-z0-9+/_=-]{96,}')
_URI_CREDENTIALS = re.compile(r'(?i)https?://[^\s/@]+:[^\s/@]+@')
_TOOL = re.compile(r"<tool_call>.*?(?:</tool_call>|$)", re.S|re.I)
_THINK = re.compile(r'<(?:think|analysis|reasoning)\b[^>]*>.*?(?:</(?:think|analysis|reasoning)>|$)', re.S|re.I)


def proof_update(extra, current, secret, *, clock=time.time):
    token = extra.pop(FIELD, None)
    if token is None:
        return {}
    try:
        if not secret or not isinstance(token, str) or len(token) > 512 or not token.startswith("odr1_"):
            raise ValueError
        fingerprint = hashlib.sha256(token.encode()).hexdigest()
        if current.get("_od_stage_io_proof_hash") == fingerprint and current.get(ENABLED) is True:
            return {}
        if current.get("_od_stage_io_proof_hash"):
            raise ValueError
        encoded, signature = token[5:].split(".")
        digest = hmac.new(secret.encode(), DOMAIN + encoded.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(signature, digest):
            raise ValueError
        obj = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
        now = int(clock())
        if (set(obj) != {"exp", "nonce"} or type(obj["exp"]) is not int or not now <= obj["exp"] <= now + 65
                or not isinstance(obj["nonce"], str) or not re.fullmatch(r"[0-9a-f]{32}", obj["nonce"])):
            raise ValueError
        return {ENABLED: True, "_od_stage_io_proof_hash": fingerprint}
    except (ValueError, TypeError, UnicodeError, KeyError, AttributeError, RecursionError):
        raise ValueError("Invalid private stage observation authorization") from None


def safe_field(label, value, *, limit=MAX_FIELD):
    if not isinstance(value, str):
        return None
    # Slice before regex and encoding, bound CPU and transient memory. Truncation
    # is explicit; do not present a preview as the complete model message.
    truncated = len(value) > limit
    value = _THINK.sub("[推理内容已省略]", value[:limit])
    value = _TOOL.sub("[工具参数或结果内容已省略]", value)
    value = _URI_CREDENTIALS.sub("https://[凭据已省略]@", value)
    value = _PRIVATE.sub(lambda m: m[1] + m[2] + "[已脱敏]", value)
    value = _TOKEN.sub("[已脱敏]", value)
    value = _URI_QUERY.sub(r"\1?[已脱敏]", value)
    value = _LONG.sub("[长编码或凭据已省略]", value)
    raw = value.encode("utf-8", "replace")
    if len(raw) > limit:
        truncated = True
        value = raw[:limit].decode("utf-8", "ignore")
    result = {"label": label, "value": value}
    if truncated:
        result["truncated"] = True
    return result


def fields(*pairs):
    return [f for label, value in pairs if (f := safe_field(label, value)) is not None]


def messages_fields(messages):
    """Only the actual post-budget logical input; credentials and tool payloads excluded."""
    if not isinstance(messages, list):
        return []
    bounded = [m for m in messages[-256:] if isinstance(m, Mapping)]
    user = next((i for i in range(len(bounded)-1, -1, -1) if bounded[i].get("role") == "user"), None)
    system = next((m.get("content") for m in messages[:1] if isinstance(m, Mapping) and m.get("role") == "system"), None)
    context = []
    chars = 0
    for i, m in enumerate(bounded):
        if i == user or m.get("role") == "system":
            continue
        role = m.get("role")
        if role not in ("user", "assistant", "tool"):
            continue
        if role == "tool" or m.get("tool_calls"):
            value = "[工具参数或结果内容已省略]"
        elif isinstance(m.get("content"), str):
            value = m["content"][:MAX_FIELD]
        else:
            continue
        part = role + ": " + value
        chars += len(part)
        if chars > MAX_FIELD:
            context.append("… [超过采集上限]")
            break
        context.append(part)
    result = fields(("输入", bounded[user].get("content") if user is not None else None),
                    ("系统提示词", system), ("上下文", "\n".join(context)))
    if chars > MAX_FIELD or len(messages) > 256:
        for entry in result:
            if entry["label"] == "上下文":
                entry["truncated"] = True
    return result


def judge_fields(messages, transcript):
    """Preserve the actual user prompt; the structured bounded previous turn is context."""
    result = messages_fields(messages)
    try:
        obj = json.loads(transcript) if isinstance(transcript, str) and len(transcript) <= MAX_FIELD else None
        if isinstance(obj, dict) and set(obj) == {"previous_turn", "current_utterance"}:
            previous = obj.get("previous_turn")
            context = json.dumps(previous, ensure_ascii=False) if previous is not None else ""
            result = [x for x in result if x["label"] != "上下文"] + fields(("上下文", context))
    except (ValueError, TypeError, RecursionError):
        pass
    return result


def request_ref(request_id):
    return hashlib.sha256(("omniduplex-native-request-v1\0" + request_id).encode()).hexdigest()


def snapshot(request_id, stage_id, items, status):
    """Own native-request reference, small fixed vocabulary, independent of OTel."""
    if not items or status not in ("recorded", "partial"):
        return None
    accepted, budget = [], MAX_STAGE
    for entry in items:
        if not isinstance(entry, Mapping):
            continue
        label = entry.get("label")
        if label not in ("输入", "系统提示词", "上下文", "输出", "输出 · 判定结果", "输出 · 工具调用", "Final Answer"):
            continue
        field = safe_field(label, entry.get("value"), limit=max(0, min(MAX_FIELD, budget)))
        if field is None:
            continue
        if entry.get("truncated"):
            field["truncated"] = True
        budget -= len(field["value"].encode("utf-8"))
        accepted.append(field)
        if budget <= 0 or len(accepted) >= 7:
            break
    return {"request_ref": request_ref(request_id), "stage_id": str(stage_id), "status": status, "fields": accepted} if accepted else None


class Capture:
    def __init__(self):
        self.rows = {}
        self.done = set()
        self.sent = {}

    def input(self, stage, entries, *, append=False):
        row = self.rows.setdefault(stage, {})
        for entry in entries:
            name = entry["label"]
            if append and name in row:
                old = row[name]
                new = safe_field(name, old["value"] + entry["value"])
                if old.get("truncated") or entry.get("truncated"):
                    new["truncated"] = True
                row[name] = new
            else:
                row[name] = entry

    def output(self, stage, entries, *, finished=False):
        self.input(stage, entries)
        if finished:
            self.done.add(stage)

    def flush(self, request_id, *, terminal=False):
        rows = []
        for stage, entries in self.rows.items():
            # Partial captures are not emitted eagerly on every delta. Final
            # rows replace the single partial on a terminal projection if needed.
            status = "recorded" if stage in self.done and "输入" in entries else "partial"
            if status == "partial" and not terminal:
                continue
            if self.sent.get(stage) == status:
                continue
            row = snapshot(request_id, stage, list(entries.values()), status)
            if row:
                rows.append(row)
                self.sent[stage] = status
            if len(rows) == 5:
                break
        return rows
