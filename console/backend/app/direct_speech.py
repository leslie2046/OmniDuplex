"""One output lane per authorized Realtime socket. The Head owns actual playback."""
import asyncio
import json
import re
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

from .tts_catalog import provider_catalog
from omniduplex_native.tts_text import spoken_text

PREFIX = "speech_text_buffer."
KEY = re.compile(r"[a-zA-Z0-9_-]{1,64}")


def capability(grant):
    if grant.model != "cascade":
        return "disabled"
    if grant.tts_binding is None:
        return "buffered"
    if not grant.tts_profile:
        return "disabled"
    model, adapter = grant.tts_profile
    spec = provider_catalog().get(adapter)
    if (not spec or grant.tts_binding.model_id != model.model_id
            or model.model_id not in spec.get("models", {})):
        return "disabled"
    profile = spec.get("models", {}).get(model.model_id, {})
    incremental = profile.get("streaming_input", spec.get("streaming_input")) is True
    return "incremental" if incremental else "buffered"


@dataclass
class Speech:
    key: str
    wait: bool
    accepted: float
    signal: str = field(default_factory=lambda: "speech_" + uuid4().hex)
    text: str = field(default="", repr=False)
    seq: int = 0
    committed: bool = False
    queued: bool = False
    submitted: float | None = None
    sent: int = 0
    eof: bool = False
    rid: str | None = None
    cancel: str | None = None
    cancel_sent: float | None = None
    cancelling_since: float | None = None
    commit_time: float | None = None

    def expired(self, now):
        return now - self.accepted >= (10 if self.queued else 30)

    def ack(self):
        state = ("cleared" if self.cancel else "synthesizing" if self.rid
                 else "queued" if self.queued else "buffering")
        return {"type": PREFIX + "updated", "request_id": self.key, "state": state,
                "next_seq": self.seq, "committed": self.committed,
                **({"response_id": self.rid} if self.rid else {})}


class SpeechLane:
    def __init__(self, grant, send, publish, authorized, clock=monotonic, *, metrics=None):
        self.grant, self.send, self.publish = grant, send, publish
        self.authorized, self.clock = authorized, clock
        self.mode = "disabled"
        self.seen = set()
        self.pending = self.active = None
        self.changed = asyncio.Event()
        self.pending_create = self.speaking = self.tools = False
        self.response = self.item = None
        self.streaming = False
        self.samples = self.played = 0
        self.ack_time = None
        self.playback = None
        self.metrics = metrics
        self.retired = set()

    @property
    def busy(self):
        return (self.active is not None or self.pending_create or self.streaming or self.speaking or self.tools
                or self.samples > 24 * self.played + 23)

    async def error(self, code, key=None, event_id=None):
        details = {"code": code, "message": "Direct speech request rejected"}
        if key:
            details["request_id"] = key
        if event_id:
            details["event_id"] = event_id
        await self.publish({"type": "error", "error": details})

    async def upload(self, event):
        kind = event["type"]
        key = event.get("request_id")
        eid = event.get("event_id")
        if not isinstance(key, str) or not KEY.fullmatch(key):
            return await self.error("speech_invalid")
        if "event_id" in event and (not isinstance(eid, str) or not KEY.fullmatch(eid)):
            return await self.error("speech_invalid", key)
        if self.mode == "disabled":
            return await self.error("speech_unavailable", key, eid)
        job = next((j for j in (self.active, self.pending) if j and j.key == key), None)
        append, commit, clear = (kind == PREFIX + s for s in ("append", "commit", "clear"))
        extra = {"type", "request_id", "event_id"}
        if append:
            extra |= {"text", "seq"} | ({"busy"} if not job else set())
        elif commit:
            extra.add("seq")
        if not (append or commit or clear) or event.keys() - extra:
            return await self.error("speech_invalid", key, eid)
        if clear:
            if not job or job.cancel:
                return await self.error("speech_conflict", key, eid)
            job.cancel = "cancelled"
            if job is self.pending:
                self.pending = None
                await self.publish(job.ack())
            self.changed.set()
            return
        seq = event.get("seq")
        if (type(seq) is not int or seq != (job.seq if job else 0)
                or job and (job.cancel or job.committed)
                or not job and (commit or key in self.seen)):
            return await self.error("speech_conflict", key, eid)
        # The timer runs independently of upload and may be awaiting a DB
        # read. A commit at or past the deadline must never win that race.
        if job and job.expired(self.clock()):
            job.cancel = "speech_timeout"
            if job is self.pending:
                self.pending = None
            self.changed.set()
            return await self.error(job.cancel, key, eid)
        text = event.get("text", "")
        if append and (not isinstance(text, str) or not text.strip() or re.search(r"[\x00\ud800-\udfff]", text)
                       or event.get("busy", "reject") not in ("wait", "reject")):
            return await self.error("speech_invalid", key, eid)
        if append and (len(text) > 512 or seq >= 64 or (job and len(job.text) + len(text) > 2048)):
            return await self.error("speech_limit", key, eid)
        if not job:
            if len(self.seen) >= 4096:
                return await self.error("speech_limit", key, eid)
            wait = event.get("busy") == "wait"
            if self.pending or (self.busy and not wait):
                return await self.error("speech_busy", key, eid)
            self.seen.add(key)
            job = self.pending = Speech(key, wait, self.clock(), queued=bool(self.busy))
        if append:
            job.text += text
            job.seq += 1
        elif not spoken_text(job.text):
            if job is self.pending:
                self.pending = None
            job.cancel = "speech_invalid"
            self.changed.set()
            return await self.error("speech_invalid", key, eid)
        else:
            job.committed = True
            job.commit_time = self.clock()
        await self.publish(job.ack())
        self.changed.set()

    def client_event(self, event):
        kind = event["type"]
        if kind == "session.close":
            self.active = self.playback = None
            self.mode = "disabled"
            self.pending = None
        if kind in ("response.cancel", "output_audio_buffer.clear", "playback.interrupted"):
            if self.active and event.get("response_id", self.active.rid) == self.active.rid:
                self.active.cancel = "cancelled"
                if self.active.rid:
                    self.active.cancel_sent = self.clock()
        if kind == "response.create":
            self.pending_create = True
        self.changed.set()

    async def observe(self, event, ready):
        """Called after route proof checks. Return False to consume private errors."""
        kind = event["type"]
        response = event.get("response") or {}
        rid = event.get("response_id") or response.get("id")
        job = self.active
        if kind.startswith(("response.output_audio", "response.output_text")) and rid and (
                rid in self.retired or job and job.cancel and rid == job.rid):
            return False
        if kind in ("session.created", "session.updated"):
            session = event.get("session") or {}
            supported = session.pop("_omniduplex_speech_v1", None) is True
            session.pop("omniduplex_speech", None)
            if kind == "session.updated":
                self.mode = "disabled"
                if supported:
                    if (ready and "audio" in (session.get("modalities") or [])
                            and session.get("output_audio_format", "pcm16") == "pcm16"
                            and session.get("playback_commit_policy") == "ack_only"):
                        self.mode = capability(self.grant)
                    session["omniduplex_speech"] = self.mode
                if self.mode == "disabled":
                    if job:
                        job.cancel = "speech_unavailable"
                    if self.playback:
                        await self.send(json.dumps({"type": "output_audio_buffer.clear", "response_id": self.playback.rid}))
                        self.playback = None
                    if self.pending:
                        pending, self.pending = self.pending, None
                        await self.error("speech_unavailable", pending.key)
        elif kind == "error":
            details = event.get("error") or {}
            if job and details.get("event_id") == job.signal:
                if job.rid:
                    job.cancel = "speech_update_failed"
                else:
                    self.active = None
                self.changed.set()
                code = details.get("code")
                await self.error(code if code in ("speech_busy", "speech_invalid") else "speech_unavailable", job.key)
                return False
            if not self.response or details.get("code") == "response_already_active":
                self.pending_create = False
        elif kind == "overlap.decision" and event.get("reason") in ("text_stop", "text_listen", "text_cancelled"):
            self.pending_create = False
        elif kind == "response.listen":
            if not job:
                self.pending_create = False
        elif kind == "input_audio_buffer.speech_started":
            self.speaking = True
        elif kind in ("input_audio_buffer.speech_stopped", "input_audio_buffer.cleared", "input_audio_buffer.committed"):
            self.speaking = False
        elif kind == "response.created":
            self.pending_create = False
            self.streaming = True
            self.response, self.item = rid, None
            self.playback = None
            self.samples = self.played = 0
            self.ack_time = None
            self.tools = False
            meta = response.get("metadata") or {}
            if job and meta.get("source") == "speech" and meta.get("request_id") == job.key:
                job.rid = rid
                if not job.cancel:
                    await self.publish(job.ack())
        elif kind == "response.output_audio.delta" and rid and rid == self.response:
            data = event.get("delta") or ""
            if isinstance(data, str):
                self.samples += (len(data.rstrip("=")) * 3 // 4) // 2
            self.item = event.get("item_id") or self.item
        elif kind == "response.done" and rid and rid == self.response:
            # The previous generation may end while another create is queued.
            self.streaming = False
            self.tools = any(isinstance(i, dict) and i.get("type") == "function_call"
                             for i in response.get("output") or [])
            if response.get("status") != "completed":
                self.samples = 0
            if job and job.rid == rid:
                self.active = None
                self.retired.add(rid)
                if self.metrics:
                    self.metrics.speech_timing(rid, job.accepted, job.submitted, job.commit_time, self.played, self.ack_time)
                response["metadata"] = {**(response.get("metadata") or {}), "source": "speech", "request_id": job.key}
                if job.cancel and response.get("status") == "completed":
                    response.update(status="cancelled", status_details={"reason": job.cancel})
                    self.samples = 0
                if response.get("status") == "completed" and (not self.samples or not job.eof):
                    response.update(status="failed", status_details={"reason": "speech_incomplete"})
                    self.samples = 0
                job.text = ""
                self.playback = job if self.samples > self.played * 24 + 23 else None
        elif kind == "output_audio_buffer.cleared" and rid == self.response:
            self.samples = 0
            self.playback = None
        elif kind == "playback.acknowledged":
            ack = event.get("event") or {}
            ms = ack.get("committed_ms")
            if self.item and ack.get("item_id") == self.item and type(ms) is int and 0 <= ms <= 86_400_000:
                if ms > self.played:
                    self.ack_time = self.clock()
                    self.played = ms
                if self.playback and self.samples <= self.played * 24 + 23:
                    if self.metrics:
                        self.metrics.speech_played(self.playback.rid, self.playback.accepted, ms)
                    self.playback = None
        if kind not in ("response.output_audio.delta", "response.output_audio_transcript.delta") and (
                self.pending or self.active):
            self.changed.set()
        return True

    async def pump(self):
        now = self.clock()
        job = self.active
        if job:
            if (now - job.submitted >= 60 or not job.committed and now - job.accepted >= 30) and not job.cancel:
                job.cancel = "speech_timeout"
                await self.error(job.cancel, job.key)
            if job.cancel:
                if job.cancelling_since is None:
                    job.cancelling_since = now
                if job.rid and job.cancel_sent is None:
                    job.cancel_sent = now
                    await self.send(json.dumps({"type": "output_audio_buffer.clear", "response_id": job.rid}))
                if now - job.cancelling_since > 5:
                    return "speech_cancel_unconfirmed", 1011
            elif job.rid and not job.eof and (job.sent < len(job.text) or job.committed):
                await self.dispatch(job, False)
        pending = self.pending
        if not pending:
            return
        if pending.expired(now):
            self.pending = None
            return await self.error("speech_timeout", pending.key)
        if self.busy:
            if not pending.wait:
                self.pending = None
                return await self.error("speech_busy", pending.key)
            if not pending.queued:
                pending.queued = True
                await self.publish(pending.ack())
            return
        if pending.queued:
            pending.queued = False
            await self.publish(pending.ack())
            if self.pending is not pending or self.busy:
                return
        if not pending.committed and (self.mode != "incremental" or not spoken_text(pending.text)):
            return
        if not await self.authorized():
            return "revoked", 1008
        if self.pending is not pending or self.busy or self.mode == "disabled":
            return
        if pending.expired(self.clock()):
            self.pending = None
            return await self.error("speech_timeout", pending.key)
        self.pending, self.active = None, pending
        pending.submitted = self.clock()
        await self.dispatch(pending, True)

    async def dispatch(self, job, start):
        payload = {"request_id": job.key, "text": job.text[job.sent:], "final": job.committed, "start": start}
        job.sent, job.eof = len(job.text), job.committed
        await self.send(json.dumps({"type": "turn.signal", "event": "omniduplex.speech",
                                    "event_id": job.signal, "payload": payload}, ensure_ascii=False))

    async def run(self):
        while True:
            self.changed.clear()
            if result := await self.pump():
                return result
            try:
                async with asyncio.timeout(.25 if self.pending or self.active else None):
                    await self.changed.wait()
            except TimeoutError:
                pass
