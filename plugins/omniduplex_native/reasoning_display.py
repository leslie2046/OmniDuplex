"""Bounded user-display stream, never model context or visible answer.

Only explicitly declared model/provider pairs on official HTTPS API roots
may display the documented provider reasoning field. Unknown or proxy routes
fail closed; encrypted, signed, redacted or other metadata are never copied.
"""
from time import monotonic
from uuid import uuid4

from omniduplex_native.llm_thinking_profiles import profile_for

CLAIM = "api_reasoning_display"
DELTA = "response.reasoning_summary_text.delta"
DONE = "response.reasoning_summary_text.done"
MAX_BYTES = 65536
MAX_CHUNK = 4096
MAX_CHUNKS = 1024
ROOTS = {
    "deepseek": {"https://api.deepseek.com", "https://api.deepseek.com/v1"},
    "qwen": {"https://dashscope.aliyuncs.com/compatible-mode/v1"},
    "siliconflow": {"https://api.siliconflow.cn/v1"},
}


def capable(config):
    if config.base_url not in ROOTS.get(config.provider, ()) or config.enable_thinking is False:
        return False
    # DeepSeek's historical platform default deliberately disables thinking.
    if config.provider == "deepseek" and config.enable_thinking is not True:
        return False
    profile = profile_for(config.provider, config.model)
    return profile is not None and profile.display == "reasoning_content"


def private_event(value):
    """Validate the bounded internal Worker→Head event; no arbitrary metadata."""
    if not isinstance(value, dict):
        return None
    segment = value.get("segment_id")
    if not isinstance(segment, str) or len(segment) != 32 or any(c not in "0123456789abcdef" for c in segment):
        return None
    kind = value.get("type")
    if kind == DELTA and set(value) == {"type", "segment_id", "delta"}:
        delta = value["delta"]
        try:
            if isinstance(delta, str) and 0 < len(delta.encode("utf-8")) <= MAX_CHUNK:
                return dict(value)
        except UnicodeError:
            pass
    if kind == DONE and set(value) == {"type", "segment_id", "status", "duration_ms"}:
        elapsed = value["duration_ms"]
        if value["status"] == "completed" and type(elapsed) is int and 0 <= elapsed < 86400000:
            return dict(value)
    return None


class DisplayStream:
    """Single pre-answer segment per actual provider request."""

    def __init__(self, config, *, clock=monotonic):
        self.allowed = capable(config)
        self.segment = None
        self.started = None
        self.retired = False
        self.bytes = 0
        self.chunks = 0
        self.clock = clock

    def append(self, fragment):
        if not self.allowed or self.retired or not isinstance(fragment, str) or not fragment:
            return
        try:
            raw = fragment.encode("utf-8")
        except UnicodeError:
            return
        if self.bytes >= MAX_BYTES or self.chunks >= MAX_CHUNKS:
            return
        raw = raw[:MAX_BYTES-self.bytes]
        # Byte caps must never split a Unicode scalar value.
        while raw and self.chunks < MAX_CHUNKS:
            text = raw[:MAX_CHUNK].decode("utf-8", errors="ignore")
            consumed = len(text.encode("utf-8"))
            if not consumed:
                break
            if self.segment is None:
                self.segment = uuid4().hex
                self.started = self.clock()
            self.bytes += consumed
            self.chunks += 1
            yield {"type": DELTA, "segment_id": self.segment, "delta": text}
            raw = raw[consumed:]

    def finish(self):
        if self.retired:
            return None
        self.retired = True
        if self.segment is None:
            return None
        return {"type": DONE, "segment_id": self.segment, "status": "completed",
                "duration_ms": max(0, int((self.clock()-self.started)*1000))}


def emit_native(channel, model_result):
    """Called after pinned channel request/epoch fences, before answer handling.

    Never creates a reply for an old request, nor marks first output, appends
    transcript, emits speak, updates history or drives audio.
    """
    event = private_event(model_result.get(CLAIM))
    session = channel._ctx.session
    if event is None or model_result.get("data_plane_request_id") != session.active_request_id:
        return False
    if not isinstance(session.active_request_id, str):
        return False
    turn = model_result.get("model_turn_id")
    if type(turn) is not int:
        return False
    rid = session.active_response_id
    if rid is not None:
        if not session.active_response_accepts_model_turn(turn):
            return False
    else:
        if event["type"] != DELTA or turn != session.turn_id:
            return False
        rid = session.begin_response(turn_id=turn)
        channel._out.emit(channel.response_created_payload(rid, epoch=session.epoch))
    if channel._ctx.run.closing or session.active_response_id != rid:
        return False
    # Use the Native event delivery path, not generic legacy raw wrappers.
    from omniduplex_native.reasoning_wire import typed_event
    channel._out.emit_events([typed_event(event, rid)])
    return True
