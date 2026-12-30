"""Bounded gateway observations. Private messages stay separate from performance traces."""
import asyncio
import base64
import binascii
import hashlib
import logging
import math
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

from sqlalchemy import select, func, update
from sqlalchemy.dialects.postgresql import array, insert

from .access import now
from .session_history import LIMIT, Reply, message
from .models import RealtimeMessage, RealtimeSharedMessage, ProviderAsrSample, ProviderUsageSample, RealtimeMcpCall, RealtimeResponse, RealtimeSession

log = logging.getLogger(__name__)
MAX_MS = 86_400_000
MAX_TOKENS = 10_000_000
MAX_BROWSER_MS = 120_000
BROWSER_FIELDS = ('browser_packet_to_playback_ms', 'browser_asr_to_playback_ms',
                  'browser_endpoint_to_playback_ms')
PLAYBACK_EVENT = 'console.performance.playback'
ASR_OBSERVATION_EVENT = 'duplex.omniduplex.api_asr.observed'
SEMANTIC_PREFLIGHT_EVENT = 'duplex.omniduplex.semantic_preflight.observed'
ASR_OBSERVATION_STATUSES = frozenset({'unknown','succeeded','empty','failed','cancelled'})
STAGE_FIELDS = {
    "omni_observed_submit_ms", "omni_observed_first_ms", "omni_observed_last_ms",
    "omni_observed_finish_ms", "omni_codec_first_ms", "omni_codec_last_ms",
    "omni_codec_recv_ms", "serving_time_to_first_output_ms", "stage_gen_time_ms",
    "omni_llm_decode_ms", "omni_llm_tps", "omni_llm_tpot_ms",
    "omni_llm_input_tokens", "omni_llm_output_tokens",
}
TOKEN_FIELDS = {"omni_llm_input_tokens", "omni_llm_output_tokens"}
FIRST_FIELDS = {"omni_observed_submit_ms", "omni_observed_first_ms", "omni_codec_first_ms",
                "omni_codec_recv_ms", "serving_time_to_first_output_ms"}
TEXT_EVENTS = {"response.output_text.delta", "response.output_audio_transcript.delta"}
TEXT_DONE = {kind.removesuffix("delta") + "done" for kind in TEXT_EVENTS}
AUDIO_EVENTS = {"response.output_audio.delta"}
ASR_EVENTS = {"conversation.item.input_audio_transcription.completed"}


def identifier(value):
    return value if isinstance(value, str) and 0 < len(value) <= 256 else None


def obj(value):
    return value if isinstance(value, dict) else {}


def metric(value, maximum=MAX_MS):
    return value if type(value) in (int, float) and 0 <= value <= maximum and math.isfinite(value) else None


def tokens(value):
    return value if type(value) is int and 0 <= value <= MAX_TOKENS else None


def span(a, b):
    return round((b - a) * 1000) if a is not None and b is not None and 0 <= b - a <= MAX_MS / 1000 else None


def bounded_put(mapping, key, value, limit):
    mapping[key] = value
    mapping.move_to_end(key)
    while len(mapping) > limit:
        mapping.popitem(last=False)


def response_input_refs(event):
    """Wire-level provenance only: never guess by event order or session history."""
    response = obj(event.get("response"))
    response_meta = obj(response.get("metadata"))
    duplex = obj(response_meta.get("duplex_event"))
    candidates = (event.get("input_item_id"), duplex.get("input_item_id"),
                  duplex.get("realtime_item_id"), *(
                      obj(container.get("vllm_omni")).get("omniduplex_input_item_id")
                      for container in (event, obj(event.get("metadata")), response_meta, duplex)))
    return {value for raw in candidates if (value := identifier(raw)) is not None}


def substantive_part(part):
    """Unknown or nonempty content is never classified as a silent placeholder."""
    return (not isinstance(part, dict)
            or part.get("type") not in ("text", "output_text", "audio", "output_audio")
            or any(part.get(field) for field in ("text", "transcript", "audio", "data")))


def substantive_item(item):
    if not isinstance(item, dict) or item.get("type") != "message":
        return True
    content = item.get("content")
    return content is not None and (not isinstance(content, list) or any(map(substantive_part, content)))


def stage_snapshot(event):
    response = obj(event.get("response"))
    for container in (obj(response.get("metadata")), obj(event.get("metadata"))):
        found = obj(obj(container.get("vllm_omni")).get("stage_metrics"))
        if found:
            return found
    return obj(obj(event.get("vllm_omni")).get("stage_metrics"))


def request_snapshot(event):
    response = obj(event.get("response"))
    for container in (obj(response.get("metadata")), obj(event.get("metadata")), event):
        trace = obj(obj(container.get("vllm_omni")).get("omniduplex_request_trace"))
        ref = trace.get("request_ref")
        if isinstance(ref, str) and re.fullmatch(r"[0-9a-f]{64}", ref) and obj(trace.get("stages")):
            return ref, trace["stages"]
    return None, {}


def api_usage_snapshot(snapshot):
    # Only an explicit terminal remote request is eligible. Never use response
    # aggregates, locally tokenized text, or thinking evidence as a usage proxy.
    rows = [row for key, row in snapshot.items()
            if isinstance(key, str) and re.fullmatch(r"(?:[0-9]|[12][0-9]|3[01])", key)
            and isinstance(row, dict) and row.get("omni_api_request_completed") is True]
    if len(rows) != 1:
        return None
    pair = (tokens(rows[0].get("omni_api_input_tokens")), tokens(rows[0].get("omni_api_output_tokens")))
    return pair if all(v is not None for v in pair) else (None, None)


def merge_stages(target, snapshot):
    for stage_id, values in snapshot.items():
        if not isinstance(stage_id, str) or not re.fullmatch(r"(?:[0-9]|[12][0-9]|3[01])", stage_id):
            continue
        values = obj(values)
        stage = target.setdefault(stage_id, {})
        for name in STAGE_FIELDS:
            value = tokens(values.get(name)) if name in TOKEN_FIELDS else metric(values.get(name))
            if value is not None and (name not in FIRST_FIELDS or name not in stage):
                stage[name] = value
        if stage_id == "5":
            from omniduplex_native.tts_performance import sanitize
            stage.update(sanitize(values))
        if stage_id == "0" and values.get("omni_api_asr_completed") is True:
            elapsed = metric(values.get("omni_api_asr_total_ms"), 60000)
            if elapsed is not None:
                stage["omni_api_asr_completed"] = True
                stage["omni_api_asr_total_ms"] = elapsed
                if type(values.get("omni_asr_streaming")) is bool:
                    stage["omni_asr_streaming"] = values["omni_asr_streaming"]
        if values.get("omni_llm_token_count_invalid") is True:
            stage["omni_llm_token_count_invalid"] = True


def gateway_timeline(row, source, ended):
    # Relative to earliest explicitly associated gateway observation. Use only
    # the same local monotonic clock; do not align native/device clocks.
    observations = {
        "input_ms": source.at if source else None,
        "endpoint_ms": source.endpoint if source else None,
        "response_created_ms": row.created_tick,
        "first_text_ms": row.first_text,
        "first_audio_ms": row.first_audio,
        "response_end_ms": ended,
    }
    observations = {key: value if value is not None and
                    0 <= ended - value <= MAX_MS / 1000 else None
                    for key, value in observations.items()}
    zero = min(v for v in observations.values() if v is not None)
    return {key: span(zero, value) for key, value in observations.items()}


@dataclass
class InputObservation:
    origin: str
    at: float | None = None
    endpoint: float | None = None


@dataclass
class ResponseObservation:
    rid: str
    input_id: str | None
    created: object
    created_tick: float
    first_text: float | None = None
    first_audio: float | None = None
    stages: dict = field(default_factory=dict)
    native_requests: dict = field(default_factory=dict)
    preflight_requests: dict = field(default_factory=dict)
    native_requests_truncated: bool = False
    usage: tuple | None = None
    input_ambiguous: bool = False
    ignored_input: str | None = None
    saw_output_or_error: bool = False
    tool_pending: bool = False
    last_latency: tuple | None = None
    reply: Reply = field(default_factory=Reply, repr=False)
    speech: bool = False
    accepted: float | None = None
    submitted: float | None = None
    commit_time: float | None = None
    confirmed_ms: int = 0
    ack_time: float | None = None
    last_audio: float | None = None
    audio_samples: int = 0


class Collector:
    def __init__(self, session_id, emit, *, clock=monotonic, history=False, browser=False, provider_usage=False, provider_asr=False, latency=None):
        self.session_id, self.emit, self.clock = session_id, emit, clock
        self.hotpath = None
        self.history = history
        self.inputs = OrderedDict()
        self.preflight_pending = OrderedDict()
        self.preflight_seen = OrderedDict()
        self.active = OrderedDict()
        self.seen = OrderedDict()
        self.ready = False
        self.browser = browser
        self.playback_offers = OrderedDict()
        self.live_response_ids = OrderedDict()
        self.provider_usage = provider_usage
        self.provider_asr = provider_asr
        self.latency = latency
        self.usage_seen = OrderedDict()

    def ref(self, kind, value):
        return hashlib.sha256((self.session_id + "\0" + kind + "\0" + value).encode()).hexdigest()

    def upload(self, event, stamp=None):
        # Text anchor is the forwarded user item, not response.create or a tool result.
        item = obj(event.get("item"))
        if event["type"] == "conversation.item.create" and item.get("type") == "message" and item.get("role") == "user":
            key = identifier(item.get("id"))
            content = item.get("content")
            if not isinstance(content, list) or key in self.inputs:
                return
            text = ""
            for part in content:
                value = obj(part).get("text")
                if obj(part).get("type") == "input_text" and isinstance(value, str):
                    text += value[:LIMIT+1-len(text)]
                    if len(text) > LIMIT:
                        break
            if text.strip():
                if key:
                    bounded_put(self.inputs, key, InputObservation("text", self.clock() if stamp is None else stamp), 128)
                if self.history:
                    self.emit(message(self.session_id, self.ref("input", key or uuid4().hex), "user", text))

    def observe_asr(self, event):
        if not self.provider_asr:
            return
        value = obj(event.get("event"))
        attempt, status, duration = value.get("attempt_id"), value.get("status"), value.get("total_ms")
        if (value.get("type") != "omniduplex.api_asr.observed"
                or not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt)
                or not isinstance(status, str) or status not in ASR_OBSERVATION_STATUSES
                or (duration is not None and (type(duration) is not int or not 0 <= duration <= 60000))
                or (status == "unknown" and duration is not None)):
            return
        item = identifier(value.get("input_item_id"))
        self.emit(("provider_asr", {"id": self.ref("provider_asr", attempt),
            "session_id": self.session_id, "input_ref": self.ref("input", item) if item else None,
            "observed_at": now(), "status": status, "total_ms": duration}))

    def record_ignored(self, key, duration, native):
        if self.history:
            self.emit(("judge", {"id": self.ref("input", key), "duration_ms": duration,
                                 "session_id": self.session_id, "native_request": native}))
        if native and self.latency:
            self.latency({"type": "console.performance.ignored", "input_item_id": key,
                          "session_id": self.session_id, "native_request": native})

    def observe_preflight(self, event, stamp):
        """Private Head observations tied to an explicitly owned input."""
        value = obj(event.get("event"))
        item = identifier(value.get("input_item_id"))
        source = self.inputs.get(item)
        snapshots = value.get("requests")
        outcome = value.get("text_outcome")
        typed = "text_outcome" in value
        if (value.get("type") != "omniduplex.semantic_preflight.observed"
                or not item or item in self.preflight_seen
                or source is None or source.at is None or source.origin != ("text" if typed else "asr")
                or typed and outcome not in ("reply", "ignore", "fallback")
                or not isinstance(snapshots, list) or not 0 < len(snapshots) <= 2):
            return
        requests = {}
        stages_seen = set()
        accepted = set()
        valid_stages = {"1"} if typed else {"0", "1"}
        for snapshot in snapshots:
            snapshot = obj(snapshot)
            ref = snapshot.get("request_ref")
            stages = obj(snapshot.get("stages"))
            if not isinstance(ref, str) or not re.fullmatch(r"[0-9a-f]{64}", ref) or len(stages) != 1:
                return
            stage, values = next(iter(stages.items()))
            values = obj(values)
            duration = metric(values.get("omni_observed_finish_ms"), 60000)
            key = self.ref("native_request", ref)
            submit_only = outcome == "fallback" and "omni_observed_finish_ms" not in values
            if (stage not in valid_stages or stage in stages_seen or key in requests
                    or metric(values.get("omni_observed_submit_ms")) != 0
                    or (duration is None and not submit_only)):
                return
            stages_seen.add(stage)
            accepted.add((ref, stage))
            # Only genuine auxiliary submit/finish observations; never accept
            # LLM usage, arbitrary fields, or invented first-output boundaries.
            observed = {"omni_observed_submit_ms": 0.0}
            if duration is not None:
                observed["omni_observed_finish_ms"] = duration
            if (stage == "0" and values.get("omni_api_asr_completed") is True
                    and metric(values.get("omni_api_asr_total_ms"), 60000) == duration):
                observed.update(omni_api_asr_completed=True, omni_api_asr_total_ms=duration,
                                omni_observed_first_ms=duration, omni_observed_last_ms=duration)
            request = {"request_ref": key, "stages": {stage: observed}}
            # Anchor the Head's relative age to receipt of this event, never
            # to wall time. Voice probes may precede the final transcript.
            age = metric(snapshot.get("submit_age_ms"), 60000)
            if age is not None and age >= (duration or 0) and 0 <= stamp - source.at <= MAX_MS / 1000:
                offset = (stamp - source.at) * 1000 - age
                if not typed or offset >= 0:
                    request["preflight_offset_ms"] = offset
            requests[key] = request
        bounded_put(self.preflight_seen, item, True, 4096)
        if outcome == "ignore":
            # Text probes must contain exactly one Judge request.
            judge, = requests.values()
            self.record_ignored(item, judge["stages"]["1"]["omni_observed_finish_ms"], judge)
        else:
            bounded_put(self.preflight_pending, item, requests, 128)
        return accepted

    def observe(self, event, stamp=None):
        t = event.get("type")
        if t == ASR_OBSERVATION_EVENT:
            self.observe_asr(event)
            return
        if t == SEMANTIC_PREFLIGHT_EVENT:
            return self.observe_preflight(event, self.clock() if stamp is None else stamp)
        stamp = self.clock() if stamp is None else stamp
        response = obj(event.get("response"))
        rid = identifier(event.get("response_id")) or identifier(response.get("id"))
        if t in {"session.created", "session.updated"} and not self.ready:
            self.ready = True
            self.emit(("ready", now()))
        if t == "response.listen":
            metadata = obj(response.get("metadata"))
            source = obj(metadata.get("vllm_omni")).get("listen_source") or metadata.get("reason")
            refs = response_input_refs(event)
            if source == "response_judge" and len(refs) == 1:
                key = refs.pop()
                stage = obj(stage_snapshot(event).get("1"))
                start = metric(stage.get("omni_observed_submit_ms"))
                end = metric(stage.get("omni_observed_finish_ms"))
                duration = end - start if start is not None and end is not None and end >= start else None
                ref, measurements = request_snapshot(event)
                observed = {}
                if ref:
                    merge_stages(observed, {k: v for k, v in measurements.items() if k in {"0", "1"}})
                native = ({"request_ref": self.ref("native_request", ref), "stages": observed}
                          if ref and observed.get("1") else None)
                self.record_ignored(key, duration, native)
                # A precreated response may be a silent Judge lifecycle shell.
                # Require the same response and an actual, uniquely owned input.
                row = self.active.get(rid)
                observation = self.inputs.get(key)
                if (row is not None and not row.input_ambiguous
                        and metadata.get("model_listen") is True
                        and row.input_id in (None, key) and row.ignored_input in (None, key)
                        and observation is not None
                        and observation.at is not None):
                    row.ignored_input = key
                elif row is not None:
                    row.ignored_input = None
                    row.saw_output_or_error = True
            else:
                row = self.active.get(rid)
                if row is not None and row.ignored_input is not None:
                    row.ignored_input = None
                    row.saw_output_or_error = True
            return
        if t in ASR_EVENTS or t == "input_audio_buffer.speech_stopped":
            key = identifier(event.get("item_id")) or identifier(event.get("input_item_id"))
            if not key and self.history and t in ASR_EVENTS:
                # Preserve an unlinked final transcript without guessing a response.
                key = uuid4().hex
            if key:
                previous = self.inputs.get(key) or InputObservation("asr")
                if previous.origin == "asr":
                    if t == "input_audio_buffer.speech_stopped" and previous.endpoint is None:
                        previous.endpoint = stamp
                    elif t in ASR_EVENTS and previous.at is None:
                        transcript = event.get("transcript") or event.get("text") or event.get("delta")
                        if isinstance(transcript, str) and transcript.strip():
                            previous.at = stamp
                            if self.history:
                                self.emit(message(self.session_id, self.ref("input", key), "user", transcript))
                    bounded_put(self.inputs, key, previous, 128)
        if t == "response.created" and rid and rid not in self.seen and rid not in self.active:
            refs = response_input_refs(event)
            key = next(iter(refs)) if len(refs) == 1 else None
            if len(self.active) >= 32:
                oldest = next(iter(self.active))
                self.finish(oldest, "incomplete")
            speech = obj(response.get("metadata")).get("source") == "speech"
            self.active[rid] = ResponseObservation(rid, None if speech else key, now(), stamp,
                                                   input_ambiguous=speech or len(refs) > 1, speech=speech)
        ref, snapshot = request_snapshot(event)
        if self.provider_usage and ref is not None and ref not in self.usage_seen:
            pair = api_usage_snapshot(snapshot)
            if pair is not None:
                bounded_put(self.usage_seen, ref, True, 4096)
                self.emit(("provider_usage", {"id": self.ref("provider_usage", ref),
                    "session_id": self.session_id, "observed_at": now(),
                    "input_tokens": pair[0], "output_tokens": pair[1]}))
        if t == "error":
            # An unscoped error is conservatively retained on all open rows.
            for active in ([self.active[rid]] if rid in self.active else self.active.values() if not rid else []):
                active.saw_output_or_error = True
        row = self.active.get(rid)
        if not row:
            return
        if not row.input_ambiguous:
            refs = response_input_refs(event)
            if row.input_id:
                refs.add(row.input_id)
            if len(refs) > 1:
                row.input_id = None
                row.input_ambiguous = True
                row.preflight_requests.clear()
            elif refs:
                row.input_id = next(iter(refs))
                if not row.preflight_requests:
                    row.preflight_requests = self.preflight_pending.pop(row.input_id, {})
        if t in TEXT_EVENTS or t in TEXT_DONE:
            if self.history:
                row.reply.receive(event)
            if any(isinstance(event.get(k), str) and event[k].strip() for k in ("text", "delta", "transcript")):
                row.saw_output_or_error = True
        if (t == "response.speak"
                or t in AUDIO_EVENTS and event.get("delta")
                or t in {"response.output_item.added", "response.output_item.done"} and substantive_item(event.get("item"))
                or t in {"response.content_part.added", "response.content_part.done"} and substantive_part(event.get("part"))):
            row.saw_output_or_error = True
        if t in (TEXT_EVENTS | TEXT_DONE) and row.first_text is None:
            # A final reply is fallback only when no nonblank delta was observed.
            delta = event.get("delta") if t in TEXT_EVENTS else event.get("text") or event.get("transcript") or event.get("delta")
            if isinstance(delta, str) and delta.strip():
                row.first_text = stamp
        if t in AUDIO_EVENTS and (row.first_audio is None or row.speech):
            data = event.get("delta")
            if (isinstance(data, str) and data and len(data) % 4 == 0
                    and (self.hotpath.call('trace_audio_validate',re.fullmatch,r'[A-Za-z0-9+/]+={0,2}',data)
                         if self.hotpath is not None else re.fullmatch(r'[A-Za-z0-9+/]+={0,2}', data))):
                size = len(data) // 4 * 3 - (2 if data.endswith('==') else 1 if data.endswith('=') else 0)
                if size > 0 and size % 2 == 0:
                    try:
                        decoded = (self.hotpath.call("trace_audio_decode",base64.b64decode,data,validate=True)
                                   if self.hotpath is not None else base64.b64decode(data, validate=True))
                    except (ValueError, binascii.Error):
                        decoded = b""
                    if len(decoded) == size:
                        if row.first_audio is None:
                            row.first_audio = stamp
                        row.last_audio = stamp
                        row.audio_samples += size // 2
        if (t.startswith("response.function_call_arguments.") or
                (t in {"response.output_item.added", "response.output_item.done"}
                 and obj(event.get("item")).get("type") == "function_call")):
            row.tool_pending = True
        if not row.speech and self.latency and (row.first_text is not None or row.first_audio is not None):
            source = self.inputs.get(row.input_id)
            at = source.at if source else None
            metrics = (span(at, row.first_text), span(at, row.first_audio))
            if metrics != row.last_latency:
                row.last_latency = metrics
                # Response ID already visible on this socket; no input ID or content.
                self.latency({"type": "console.performance.first_packet", "response_id": rid,
                              "ttft_ms": metrics[0], "ttfa_ms": metrics[1]})
        # Legacy upstream response aggregate is kept for compatibility only.
        merge_stages(row.stages, stage_snapshot(event))
        # Group request-local snapshots only when the native service explicitly
        # identifies the originating request. No "last request" inference.
        if ref is not None:
            key = self.ref("native_request", ref)
            if key in row.native_requests or len(row.native_requests) < 8:
                merge_stages(row.native_requests.setdefault(key, {}), snapshot)
            else:
                row.native_requests_truncated = True
        usage = obj(response.get("usage"))
        pair = (tokens(usage.get("input_tokens")), tokens(usage.get("output_tokens")))
        if all(v is not None for v in pair):
            row.usage = pair
        if t == "response.done":
            status = response.get("status")
            if status not in ("completed", "cancelled", "failed", "incomplete"):
                status = "incomplete"
            output = response.get("output")
            if (event.get("console_mcp_pending") is True or (isinstance(output, list) and any(
                    obj(item).get("type") == "function_call" for item in output))):
                row.tool_pending = True
            # A response.done may contain text/audio/function outputs without
            # deltas. Retain any unknown/nonempty output, failure or usage.
            if output is not None and (not isinstance(output, list) or any(map(substantive_item, output))):
                row.saw_output_or_error = True
            if (status == "completed" and not response.get("status_details")
                    and row.ignored_input and not row.input_ambiguous
                    and row.input_id in (None, row.ignored_input) and not row.saw_output_or_error
                    and not row.tool_pending and row.first_text is None and row.first_audio is None
                    and not row.reply.final(response).strip() and not (row.usage and row.usage[1])):
                self.active.pop(rid)
                bounded_put(self.seen, rid, True, 4096)
                return
            self.finish(rid, status, response, stamp)

    def speech_timing(self, rid, accepted, submitted, commit_time, confirmed_ms=0, ack_time=None):
        row = self.active.get(rid)
        if row and row.speech:
            row.accepted, row.submitted, row.commit_time = accepted, submitted, commit_time
            row.confirmed_ms, row.ack_time = confirmed_ms, ack_time

    def speech_played(self, rid, accepted, confirmed_ms):
        self.emit(("speech_played", {"id": self.ref("response", rid), "confirmed_ms": confirmed_ms,
                                    "playback_ack_ms": span(accepted, self.clock())}))

    def finish(self, rid, status, response=None, stamp=None):
        row = self.active.pop(rid)
        bounded_put(self.seen, rid, True, 4096)
        source = self.inputs.get(row.input_id)
        origin = "speech" if row.speech else source.origin if source else None
        at = source.at if source else None
        endpoint = source.endpoint if source else None
        pair, token_source = row.usage, "response_usage" if row.usage else None
        if row.speech:
            pair = token_source = None
        elif pair is None and status == "completed":
            # Do not treat a merged multi-request snapshot as a full usage count.
            stage_source = (next(iter(row.native_requests.values())) if len(row.native_requests) == 1
                            else row.stages if not row.native_requests else {})
            candidates = [(s.get("omni_llm_input_tokens"), s.get("omni_llm_output_tokens"))
                          for s in stage_source.values()
                          if not s.get("omni_llm_token_count_invalid")
                          and "omni_observed_finish_ms" in s
                          and tokens(s.get("omni_llm_input_tokens")) is not None
                          and tokens(s.get("omni_llm_output_tokens")) is not None]
            if len(candidates) == 1:
                pair, token_source = candidates[0], "native_stage"
        # Preflight requests are independent clocks, not part of the LLM
        # response's Token-usage calculation. Keep the existing total cap.
        requests = dict(row.preflight_requests) if source and not row.input_ambiguous else {}
        requests.update({key: {"request_ref": key, "stages": values}
                         for key, values in row.native_requests.items()})
        truncated = row.native_requests_truncated or len(requests) > 8
        ref = self.ref("response", rid)
        if self.browser:
            # Browser-only routing for tool-only and text responses. Never persist raw IDs.
            bounded_put(self.live_response_ids, ref, rid, 128)
        if self.browser and row.first_audio is not None:
            bounded_put(self.playback_offers, ref, (rid,
                source is not None and source.origin == "asr" and at is not None and at <= row.first_audio,
                source is not None and source.origin == "asr" and endpoint is not None and endpoint <= row.first_audio), 512)
        if self.history:
            content = row.reply.final(response)
            if content.strip():
                self.emit(message(self.session_id, ref, "assistant", content, row.reply.at))
        self.emit(("response", {
            "id": ref, "session_id": self.session_id,
            "input_ref": self.ref("input", row.input_id) if source and row.input_id else None,
            "origin": origin, "started_at": row.created, "ended_at": now(), "status": status,
            "ttft_ms": span(at, row.first_text), "ttfa_ms": span(at, row.first_audio),
            "endpoint_to_audio_ms": span(endpoint, row.first_audio),
            "input_tokens": pair[0] if pair else None, "output_tokens": pair[1] if pair else None,
            "token_source": token_source, "stages": row.stages,
            "trace_detail": {"gateway": gateway_timeline(row, source, self.clock() if stamp is None else stamp),
                **({"speech": {"source": "speech", "audio_samples": row.audio_samples,
                               "confirmed_ms": row.confirmed_ms,
                               "playback_ack_ms": span(row.accepted, row.ack_time),
                               "submit_ms": span(row.accepted, row.submitted),
                               "commit_ms": span(row.accepted, row.commit_time),
                               "end_ms": span(row.accepted, stamp),
                               "accepted_to_first_audio_ms": span(row.accepted, row.first_audio),
                               "accepted_to_last_audio_ms": span(row.accepted, row.last_audio),
                               "first_audio_ms": span(row.created_tick, row.first_audio),
                               "last_audio_ms": span(row.created_tick, row.last_audio)}} if row.speech else {}),
                "turn_pending": status == "completed" and row.tool_pending,
                "native_requests": list(requests.values())[:8],
                "native_requests_truncated": truncated},
        }))

    def report_playback(self, event):
        """Accept at most one bounded report for a finished, audio-bearing browser response.

        Values are client observations, not independently verified server timings.
        A bad optional sample must not terminate a call.
        """
        if not self.browser or set(event) != {"type", "response_ref", *BROWSER_FIELDS}:
            return False
        ref = event.get("response_ref")
        if not isinstance(ref, str) or ref not in self.playback_offers:
            return False
        packet, asr, endpoint = (event[field] for field in BROWSER_FIELDS)
        if type(packet) is not int or not 0 <= packet <= MAX_BROWSER_MS:
            return False
        if any(v is not None and (type(v) is not int or not packet <= v <= MAX_BROWSER_MS)
               for v in (asr, endpoint)):
            return False
        _, asr_allowed, endpoint_allowed = self.playback_offers.pop(ref)
        self.emit(("playback", {"id": ref, "session_id": self.session_id,
            BROWSER_FIELDS[0]: packet, BROWSER_FIELDS[1]: asr if asr_allowed else None,
            BROWSER_FIELDS[2]: endpoint if endpoint_allowed else None}))
        return True

    def close(self):
        for rid in list(self.active):
            self.finish(rid, "incomplete")


def persist(engine, session_id, batch):
    rows = [value for kind, value in batch if kind == "response"]
    messages = [v for k, v in batch if k == "message" and v["session_id"] == session_id]
    decisions = [v for k, v in batch if k == "judge" and v["session_id"] == session_id]
    parameters = next((v for k, v in batch if k == "parameters"), None)
    ready = next((value for kind, value in batch if kind == "ready"), None)
    usage = [value for kind, value in batch if kind == "provider_usage" and value["session_id"] == session_id]
    # Coalesce each attempt's start and terminal before a single UPSERT.
    asr = {}
    for kind, value in batch:
        if kind != "provider_asr" or value["session_id"] != session_id:
            continue
        old = asr.get(value["id"])
        if old is None:
            asr[value["id"]] = value
        elif old["status"] == "unknown" and value["status"] != "unknown":
            asr[value["id"]] = {**value, "observed_at":old["observed_at"],
                                "input_ref":old["input_ref"] or value["input_ref"]}
    # Coalesce start and terminal snapshots before PostgreSQL UPSERT.
    calls = {}
    for kind, value in batch:
        if kind == "mcp" and (value["id"] not in calls or calls[value["id"]]["ended_at"] is None):
            calls[value["id"]] = value
    with engine.begin() as conn:
        if ready is not None:
            conn.execute(update(RealtimeSession).where(RealtimeSession.id == session_id,
                         RealtimeSession.ready_at.is_(None)).values(ready_at=ready))
        if parameters is not None:
            conn.execute(update(RealtimeSession).where(RealtimeSession.id == session_id,
                         RealtimeSession.connection_parameters.is_(None)).values(connection_parameters=parameters))
        if messages or decisions:
            session = conn.execute(select(RealtimeSession.user_id, RealtimeSession.browser_user_id)
                                   .where(RealtimeSession.id == session_id)).one_or_none()
            if session:
                owner, actor = session
                table = RealtimeSharedMessage if actor is not None and actor != owner else RealtimeMessage
                if messages:
                    conn.execute(insert(table).values(messages).on_conflict_do_nothing(index_elements=["id"]))
                for decision in decisions:
                    conn.execute(update(table).where(table.session_id == session_id, table.role == "user",
                                 table.id == decision["id"], table.ignored_judge.is_(None))
                                 .values(ignored_judge={"duration_ms": decision["duration_ms"],
                                                        **({"native_request": decision["native_request"]}
                                                           if decision.get("native_request") else {})}))
        if rows:
            conn.execute(insert(RealtimeResponse).values(rows).on_conflict_do_nothing(index_elements=["id"]))
        if usage:
            conn.execute(insert(ProviderUsageSample).values(usage).on_conflict_do_nothing(index_elements=["id"]))
        if asr:
            stmt = insert(ProviderAsrSample).values(list(asr.values()))
            conn.execute(stmt.on_conflict_do_update(index_elements=["id"],
                set_={"status":stmt.excluded.status, "total_ms":stmt.excluded.total_ms,
                      "input_ref":func.coalesce(ProviderAsrSample.input_ref, stmt.excluded.input_ref)},
                where=((ProviderAsrSample.status == "unknown") & (stmt.excluded.status != "unknown")
                       & (ProviderAsrSample.session_id == stmt.excluded.session_id))))
        for kind, sample in batch:
            if kind == "speech_played":
                detail = RealtimeResponse.trace_detail
                values = {k:sample[k] for k in ("confirmed_ms", "playback_ack_ms")}
                conn.execute(update(RealtimeResponse).where(
                    RealtimeResponse.id == sample["id"], RealtimeResponse.session_id == session_id,
                    RealtimeResponse.origin == "speech"
                ).values(trace_detail=func.jsonb_set(detail, array(["speech"]), detail["speech"].concat(values))))
            if kind == 'playback':
                conn.execute(update(RealtimeResponse).where(
                    RealtimeResponse.id == sample['id'], RealtimeResponse.session_id == session_id,
                    RealtimeResponse.browser_packet_to_playback_ms.is_(None)
                ).values(**{name: sample[name] for name in BROWSER_FIELDS}))
        if calls:
            stmt = insert(RealtimeMcpCall).values(list(calls.values()))
            # A retry or late initial snapshot must never replace a terminal record.
            conn.execute(stmt.on_conflict_do_update(index_elements=["id"],
                set_={key: getattr(stmt.excluded, key) for key in
                      ("ended_at", "status", "queue_ms", "execution_ms", "total_ms")},
                where=(RealtimeMcpCall.ended_at.is_(None) & stmt.excluded.ended_at.is_not(None)
                       & (RealtimeMcpCall.session_id == stmt.excluded.session_id))))


class TraceWriter:
    """Bounded queue, one worker per connection. No database calls in audio relay."""
    def __init__(self, engine, session_id, *, browser=False, provider_usage=False, provider_asr=False):
        self.engine, self.session_id = engine, session_id
        self.hotpath = None
        self.queue = asyncio.Queue(maxsize=256)
        self.dropped = 0
        self.live = []
        self.latencies = []
        self.collector = Collector(session_id, self.enqueue, history=True, browser=browser, provider_usage=provider_usage,
                                   provider_asr=provider_asr, latency=self.latencies.append if browser else None)
        self.task = asyncio.create_task(self.run())

    def enqueue(self, value):
        if value[0] == 'response':
            row = value[1]
            self.live.append({**row, 'started_at': row['started_at'].isoformat(),
                              'ended_at': row['ended_at'].isoformat()})
        try:
            self.queue.put_nowait(value)
        except asyncio.QueueFull:
            self.dropped += 1

    def drain(self):
        rows, self.live = self.live, []
        return rows

    def drain_latency(self):
        rows = self.latencies[:]
        self.latencies.clear()
        return rows

    def live_event(self, row):
        event = {"type": "console.performance.response", "trace": row}
        rid = self.collector.live_response_ids.pop(row["id"], None)
        if rid:
            event["console_response_id"] = rid
        offer = self.collector.playback_offers.get(row["id"])
        if offer:
            # The raw response ID is already visible on the realtime connection;
            # only the salted reference is persisted. This is also feature negotiation.
            event["playback_response_id"] = offer[0]
        return event

    def report_playback(self, event):
        try:
            return self.collector.report_playback(event)
        except Exception:
            self.dropped += 1
            return False

    def upload(self, event, stamp=None):
        try:
            self.collector.upload(event, stamp)
        except Exception:
            self.dropped += 1

    def observe(self, event, stamp=None):
        try:
            return self.collector.observe(event, stamp)
        except Exception:
            self.dropped += 1

    async def run(self):
        while True:
            first = await self.queue.get()
            if first is None:
                return
            batch = [first]
            stop = False
            while len(batch) < 32 and not self.queue.empty():
                item = self.queue.get_nowait()
                if item is None:
                    stop = True
                    break
                batch.append(item)
            try:
                if self.hotpath is not None:
                    self.hotpath.count("trace_persist_batches")
                    self.hotpath.count("trace_persist_rows",len(batch))
                    await self.hotpath.persist(persist,self.engine,self.session_id,batch)
                else:
                    await asyncio.to_thread(persist, self.engine, self.session_id, batch)
            except Exception:
                self.dropped += len(batch)
            if stop:
                return

    async def close(self):
        self.collector.close()
        try:
            async with asyncio.timeout(5):
                await self.queue.put(None)
                await self.task
        except TimeoutError:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.dropped += self.queue.qsize() + 1
        if self.dropped:
            log.warning("Realtime performance observations dropped: %d", self.dropped)
