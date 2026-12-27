#!/usr/bin/env python3
"""Bounded two-application Realtime latency benchmark.

No arguments: load the repository-root .env.test. Explicit CLI stays dry-run
unless --run; configured execution requires OD_TEST_RUN=1 and confirmation.

Measures a single client's PCM-feed/receive clock and exact correlated Gateway
trace durations separately. No grade model, admin API, provider keys or audio
capture. Workload input is supplied by the operator.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import binascii
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import parse_qsl, urlsplit, urlunsplit
import uuid
import wave

VERSION = 2
RATE = 16000
CHUNK = RATE * 20 // 1000  # 20 ms, PCM16 mono
MAX_FRAME = 4 << 20
MAX_EVENTS = 8192
LOCAL_KEY = "OD_PERF_LOCAL_KEY"
API_KEY = "OD_PERF_API_KEY"
KEY = re.compile(r"od_sk_[A-Za-z0-9_-]{4,512}\Z")
ASR_FINAL = {"conversation.item.input_audio_transcription.completed"}
AUDIO = {"response.output_audio.delta"}
TEXT = {"response.output_audio_transcript.delta"}
# OD-v2 has one event vocabulary; the voice benchmark also disallows the
# text-only modality, which is not an audio transcript.
OLD_ALIASES = {"conversation.item.input_audio_transcription.done", "input_audio_transcript.done",
               "asr.transcript", "response.audio.delta", "response.audio.done",
               "response.audio_transcript.delta", "response.audio_transcript.done",
               "response.text.delta", "response.text.done"}
VOICE_DISALLOWED = {"response.output_text.delta", "response.output_text.done"}
SAFE_UPSTREAM_EVENTS = {"session.update", "session.close", "input_audio_buffer.append", "playback.ack"}
SAFE_ERRORS = {"capacity_exhausted", "service_maintenance", "no_healthy_instance",
               "authorization_error", "invalid_frame", "upstream_error",
               "semantic_interrupt_unavailable", "llm_route_unconfirmed",
               "asr_route_unconfirmed", "tts_route_unconfirmed", "provider_error",
               "invalid_request_error", "server_error", "rate_limit_exceeded",
               "resource_exhausted", "replica_unavailable", "session_exists", "session_closed",
               "internal_error", "runtime_append_failed", "runtime_data_plane_stream_failed",
               "response_already_active", "response_create_without_input",
               "request_context_budget_exceeded", "context_length_exceeded",
               "api_asr_turn_failed", "api_llm_turn_failed", "api_tts_turn_failed",
               "native_tts_input_stream_closed", "unsupported_turn_detection"}
ADMISSION_BLOCKERS = {"capacity_exhausted", "resource_exhausted", "replica_unavailable"}
SAFE_EVENTS = ASR_FINAL | AUDIO | TEXT | {
    "session.created", "session.updated", "session.closed", "session.expired",
    "input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped",
    "input_audio_buffer.committed", "conversation.item.input_audio_transcription.partial",
    "conversation.item.input_audio_transcription.failed", "response.created",
    "response.done", "response.listen", "response.function_call_arguments.delta",
    "response.function_call_arguments.done", "response.output_item.added",
    "response.output_item.done", "console.mcp.started", "console.mcp.completed",
    "console.performance.response", "console.performance.first_packet",
    "console.performance.ignored", "error", "response.output_audio.done",
    "response.output_audio_transcript.done", "response.content_part.added", "response.content_part.done",
    "conversation.item.added", "conversation.item.done", "response.speak", "overlap.decision",
    "input.processed", "input_audio_buffer.cleared", "session.heartbeat.ack",
}
STAGES = {
    "local": {"0": "Local ASR", "1": "Response Judge (local)", "2": "Local LLM",
              "3": "Talker", "4": "Code2Wav"},
    "api": {"0": "API ASR", "1": "Response Judge (local)", "2": "API LLM",
            "5": "API TTS"},
}
TURN_METRICS = ("e2e_ttfa_estimate_ms", "client_asr_to_audio_ms",
                "client_endpoint_to_audio_ms", "client_e2e_total_ms",
                "gateway_ttft_ms", "gateway_ttfa_ms", "gateway_endpoint_to_audio_ms")
STAGE_METRICS = ("first_output_ms", "total_ms")
FATAL = {"unexpected_tool", "unexpected_session_tools", "unexpected_session_end", "unexpected_response", "foreign_response",
         "duplicate_input", "duplicate_response", "invalid_target", "auth_rejected",
         "session_contract", "unsafe_rate_limit", "invalid_audio", "output_limit",
         "response_before_input", "unexpected_stage", "authorization_error",
         "service_maintenance", "no_healthy_instance", "llm_route_unconfirmed",
         "asr_route_unconfirmed", "tts_route_unconfirmed", "semantic_interrupt_unavailable",
         "unsupported_turn_detection", "legacy_protocol_event", "unexpected_output_modality"}


class Check(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def require(condition, code):
    if not condition:
        raise Check(code)


def obj(value):
    return value if isinstance(value, dict) else {}


def ident(value):
    return value if isinstance(value, str) and 0 < len(value) <= 256 else None


def num(value):
    return value if type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 86_400_000 else None


def delta(start, end):
    a, b = num(start), num(end)
    return round(b-a, 3) if a is not None and b is not None and b >= a else None


def elapsed(start, end):
    # Both values from the same process monotonic clock, seconds.
    return round((end-start)*1000, 3) if start is not None and end is not None and end >= start else None


def ref(session, kind, value):
    return hashlib.sha256((session+"\0"+kind+"\0"+value).encode()).hexdigest()


def decode(raw):
    def unique(pairs):
        result = {}
        for k, v in pairs:
            if k in result:
                raise ValueError("duplicate")
            result[k] = v
        return result
    def reject(_):
        raise ValueError("nonfinite")
    require(isinstance(raw, str), "invalid_frame")
    try:
        e = json.loads(raw, object_pairs_hook=unique, parse_constant=reject)
    except (ValueError, RecursionError):
        raise Check("invalid_frame") from None
    require(isinstance(e, dict) and ident(e.get("type")), "invalid_frame")
    return e


def response_id(e):
    refs = [v for v in (e.get("response_id"), obj(e.get("response")).get("id")) if v is not None]
    require(all(ident(v) for v in refs) and len(set(refs)) <= 1, "foreign_response")
    return refs[0] if refs else None


def has_tool(e):
    return (e["type"].startswith(("response.function_call_arguments.", "console.mcp."))
            or obj(e.get("item")).get("type") in ("function_call", "function_call_output")
            or any(obj(v).get("type") == "function_call"
                   for v in obj(e.get("response")).get("output", []) or []))


def empty_wire_traffic():
    return {"upstream": {}, "downstream": {}}


def count_wire(traffic, direction, event, byte_count):
    known = SAFE_UPSTREAM_EVENTS if direction == "upstream" else SAFE_EVENTS | OLD_ALIASES | VOICE_DISALLOWED
    event = event if event in known else "other"
    bucket = traffic[direction].setdefault(event, {"count": 0, "utf8_bytes": 0})
    bucket["count"] += 1
    bucket["utf8_bytes"] += byte_count


def aggregate_wire(rows):
    total = empty_wire_traffic()
    for row in rows:
        for direction, events in row.get("connection_wire_traffic", {}).items():
            for event, value in events.items():
                bucket = total[direction].setdefault(event, {"count": 0, "utf8_bytes": 0})
                bucket["count"] += value["count"]
                bucket["utf8_bytes"] += value["utf8_bytes"]
    return total


def aggregate_wire_groups(rows):
    groups = defaultdict(list)
    for row in rows:
        if "connection_wire_traffic" in row:
            groups[(row["profile"], row["requested_concurrency"])].append(row)
    return [{"profile": profile, "requested_concurrency": concurrency,
             "wire_traffic": aggregate_wire(group)}
            for (profile, concurrency), group in sorted(groups.items())]


def validate_url(url):
    try:
        p = urlsplit(url)
        port = p.port
    except ValueError:
        raise Check("invalid_target") from None
    require(p.scheme in ("wss", "ws") and p.hostname and p.username is None and p.password is None
            and not p.fragment and p.path == "/v1/realtime"
            and (not p.query or parse_qsl(p.query, keep_blank_values=True) == [("model", "cascade")])
            and (port is None or port > 0)
            and not any(c.isspace() or ord(c) < 32 for c in url), "invalid_target")
    require(p.scheme == "wss" or p.hostname in ("127.0.0.1", "::1"), "insecure_remote_target")
    return url


def protocol_url(url):
    # Validate the configured base independently; never accept credentials or
    # arbitrary query overrides from user input. Negotiation is runner-owned.
    p = urlsplit(validate_url(url))
    query = "&".join(filter(None, (p.query, "protocol=od-v2", "diagnostics=performance")))
    return urlunsplit((p.scheme, p.netloc, p.path, query, ""))


@dataclass(frozen=True)
class Fixture:
    pcm: bytes
    speech_end_sample: int
    tail_samples: int

    @property
    def frames(self):
        return self.speech_end_sample + self.tail_samples

    def chunks(self):
        # Split exactly at the annotated speech end, even mid-frame.
        for start, end in ((0, self.speech_end_sample),
                           (self.speech_end_sample, self.frames)):
            for pos in range(start, end, CHUNK):
                stop = min(end, pos+CHUNK)
                yield stop, self.pcm[2*pos:2*stop]


def load_audio(path, end_sample, tail_ms):
    try:
        with wave.open(str(path), "rb") as wav:
            require((wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getcomptype())
                    == (1, 2, RATE, "NONE"), "invalid_wav_format")
            count = wav.getnframes()
            require(0 < end_sample <= count <= RATE * 30 and end_sample <= RATE*15,
                    "invalid_speech_annotation")
            data = wav.readframes(count)
        require(len(data) == count*2 and any(data[:2*end_sample]), "invalid_wav")
        # Require the supplied endpoint annotation to be unambiguous about
        # discarded samples. A recorded noisy tail should first be trimmed.
        require(not any(data[2*end_sample:]), "nonzero_annotated_tail")
    except (OSError, wave.Error, EOFError):
        raise Check("invalid_wav") from None
    tail = RATE * tail_ms // 1000
    return Fixture(data[:end_sample*2] + bytes(tail*2), end_sample, tail)


def stage_rows(profile, trace):
    """Only request-local timings, no merging clocks or inferring finish."""
    data = obj(trace.get("trace_detail"))
    requests = data.get("native_requests")
    if not isinstance(requests, list) or len(requests) > 8:
        return [], False
    rows, seen = [], set()
    for ordinal, request in enumerate(requests, 1):
        request = obj(request)
        request_ref = request.get("request_ref")
        if not isinstance(request_ref, str) or not re.fullmatch(r"[a-f0-9]{64}", request_ref) or request_ref in seen:
            return [], False
        seen.add(request_ref)
        stages = obj(request.get("stages"))
        for sid, value in sorted(stages.items()):
            if not re.fullmatch(r"(?:[0-9]|[12][0-9]|3[01])", sid):
                continue
            s = obj(value)
            start_basis = "orchestrator_submit"
            first_basis = "orchestrator_output"
            start = s.get("omni_observed_submit_ms")
            first = s.get("omni_observed_first_ms")
            if sid == "3" and num(s.get("omni_codec_first_ms")) is not None:
                first, first_basis = s["omni_codec_first_ms"], "codec_frame"
            if sid == "4":
                # Actual decoder receive is preferred; do not approximate
                # receive from another Stage or from the request's zero.
                start, start_basis = s.get("omni_codec_recv_ms"), "codec_receive"
            if sid == "0" and s.get("omni_api_asr_completed") is True:
                first_basis = "remote_recognition_result"
            f = delta(start, first)
            finish = s.get("omni_observed_finish_ms")
            total = delta(start, finish)
            if total is not None and f is not None and total < f:
                total = None
            # Explicit remote final recognition duration, not provider partial.
            api_asr = s.get("omni_api_asr_completed") is True if sid == "0" else None
            rows.append({"request": ordinal, "stage_id": sid,
                         "stage": STAGES[profile].get(sid, "Unexpected Stage "+sid),
                         "start_basis": start_basis, "first_basis": first_basis,
                         "first_output_ms": f, "total_ms": total, "api_asr_completed": api_asr,
                         "observation": "complete" if f is not None and total is not None else
                             "partial" if f is not None or total is not None else "NOT_OBSERVED"})
    return rows, data.get("native_requests_truncated") is not True and bool(requests)


def match_trace(profile, trace, rid, input_id):
    """SDK lacks browser-only raw response routing; verify Gateway salted refs."""
    session = ident(trace.get("session_id"))
    if not session or not rid or trace.get("id") != ref(session, "response", rid):
        return None
    if not input_id or trace.get("input_ref") != ref(session, "input", input_id) or trace.get("origin") != "asr":
        return {"status": "UNLINKED"}
    if trace.get("status") != "completed":
        return {"status": "TERMINAL_MISMATCH"}
    detail, complete = stage_rows(profile, trace)
    if any(row["stage_id"] not in STAGES[profile] for row in detail):
        raise Check("unexpected_stage")
    if profile == "local" and any(row["api_asr_completed"] for row in detail):
        raise Check("unexpected_stage")
    observed = {row["stage_id"] for row in detail if row["observation"] != "NOT_OBSERVED"}
    # Missing expected Stage rows must not disappear from the machine-readable
    # output. The placeholder has no request ordinal or fabricated duration.
    for sid, label in STAGES[profile].items():
        if not any(row["stage_id"] == sid for row in detail):
            detail.append({"request": None, "stage_id": sid, "stage": label,
                           "start_basis": None, "first_basis": None, "first_output_ms": None,
                           "total_ms": None, "api_asr_completed": None, "observation": "NOT_OBSERVED"})
    gateway = {"gateway_ttft_ms": num(trace.get("ttft_ms")),
               "gateway_ttfa_ms": num(trace.get("ttfa_ms")),
               "gateway_endpoint_to_audio_ms": num(trace.get("endpoint_to_audio_ms"))}
    complete = (complete and observed == set(STAGES[profile])
                and all(any(row["stage_id"] == sid and row["first_output_ms"] is not None
                            and row["total_ms"] is not None for row in detail) for sid in STAGES[profile])
                and gateway["gateway_ttfa_ms"] is not None)
    return {"status": "complete" if complete else "partial",
            "stages": detail, **gateway, "native_requests_complete": bool(detail) and
                obj(trace.get("trace_detail")).get("native_requests_truncated") is not True}


def pct(values, fraction):
    # Nearest-rank quantile, retain n. No claims of population SLOs.
    return sorted(values)[max(0, math.ceil(len(values)*fraction)-1)] if values else None


def describe(values):
    values = [v for v in values if num(v) is not None]
    return {"n": len(values), "p50_ms": pct(values, .5), "p95_ms": pct(values, .95),
            "max_ms": max(values, default=None)}


def summarize(rows):
    groups = defaultdict(list)
    for row in rows:
        if not row["warmup"]:
            groups[(row["profile"], row["requested_concurrency"], row.get("admitted_concurrency", 0))].append(row)
    summaries = []
    for (profile, requested, admitted), members in sorted(groups.items()):
        ok = [row for row in members if row["outcome"] == "completed"]
        stage_summaries = []
        for sid, label in STAGES[profile].items():
            selected = [(r, s) for r in ok for s in r.get("stages", []) if s["stage_id"] == sid]
            bases = {(s["start_basis"], s["first_basis"]) for _, s in selected}
            if not bases:
                bases = {(None, None)}
            for start_base, first_base in sorted(bases, key=str):
                subset = [(r, s) for r, s in selected if (s["start_basis"], s["first_basis"]) == (start_base, first_base)]
                stage_summaries.append({"stage_id": sid, "stage": label, "start_basis": start_base,
                    "first_basis": first_base, "observed_turns": len({r["sample"] for r, s in subset
                                                                    if s["observation"] != "NOT_OBSERVED"}),
                    **{metric: describe([s[metric] for _, s in subset]) for metric in STAGE_METRICS}})
        rounds = {r["round"]: r["round_elapsed_ms"] for r in members
                  if num(r.get("round_elapsed_ms")) is not None}
        elapsed_s = sum(rounds.values())/1000
        summaries.append({"profile": profile, "requested_concurrency": requested,
                          "admitted_concurrency": admitted, "attempts": len(members),
                          "completed": len(ok), "measured_round_wall_seconds": round(elapsed_s, 3),
                          "completed_turns_per_second": round(len(ok)/elapsed_s, 3) if elapsed_s > 0 else None,
                          "outcomes": dict(Counter(r["outcome"] for r in members)),
                          "reasons": dict(Counter(r["reason"] for r in members if r.get("reason"))),
                          "trace_status": dict(Counter(r.get("metrics_status", "NOT_OBSERVED") for r in ok)),

                          **{metric: describe([r.get(metric) for r in ok]) for metric in TURN_METRICS},
                          "stages": stage_summaries})
    return summaries


def classify(exc):
    if isinstance(exc, Check):
        return exc.code
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
        return "timeout"
    from websockets.exceptions import InvalidStatus, ConnectionClosed
    if isinstance(exc, InvalidStatus):
        status = getattr(exc.response, "status_code", None)
        return "auth_rejected" if status in (401, 403) else (
            "unsafe_rate_limit" if status == 429 else "handshake_failed")
    if isinstance(exc, ConnectionClosed):
        # Close reason may contain private provider content; never render it.
        return "connection_closed"
    return "transport_or_protocol_failure"


class Client:
    def __init__(self, url, key, profile, args):
        self.url, self.key, self.profile, self.args = url, key, profile, args
        self.ws = None
        self.seen_responses = set()
        self.audio_cursor = 0
        self.output_rate = None
        self.session_id = None
        self.admission_evidence = {"phase": "connect", "received_event_counts": {}}
        self.close_status = "NOT_OBSERVED"
        self.closed = False
        self.wire_traffic = empty_wire_traffic()

    async def send(self, kind, **fields):
        raw = json.dumps({"type": kind, "event_id": uuid.uuid4().hex, **fields},
                         allow_nan=False, separators=(",", ":"))
        await self.ws.send(raw)
        count_wire(self.wire_traffic, "upstream", kind, len(raw.encode("utf-8")))

    async def receive(self, evidence, *, closing=False):
        raw = await self.ws.recv()
        stamp = time.monotonic()
        try:
            e = decode(raw)
        except Check:
            if isinstance(raw, str):
                count_wire(self.wire_traffic, "downstream", "other", len(raw.encode("utf-8")))
            raise
        kind = e["type"]
        count_wire(self.wire_traffic, "downstream", kind, len(raw.encode("utf-8")))
        require(kind not in OLD_ALIASES, "legacy_protocol_event")
        require(kind not in VOICE_DISALLOWED, "unexpected_output_modality")
        event_key = kind if kind in SAFE_EVENTS else "other"
        counts = evidence.setdefault("received_event_counts", {})
        counts[event_key] = counts.get(event_key, 0) + 1
        if kind == "session.created" and not closing:
            self.session_id = ident(obj(e.get("session")).get("id"))
        if kind == "error":
            error = obj(e.get("error"))
            code = error.get("code")
            safe_code = code if isinstance(code, str) and code in SAFE_ERRORS else "server_error"
            evidence["server_error_code"] = safe_code
            if safe_code == "resource_exhausted":
                message = error.get("message")
                match = re.fullmatch(r"duplex_session_capacity_exhausted: limit=([1-9][0-9]{0,5})", message) if isinstance(message, str) and len(message) < 100 else None
                if match:
                    evidence.update(capacity_scope="head", capacity_limit=int(match.group(1)))
                elif message == "replica_capacity_exhausted: no replica group has capacity on every stage":
                    evidence["capacity_scope"] = "native_replica"
            if not closing:
                raise Check(safe_code)
        if not closing:
            require(kind not in ("session.closed", "session.expired"), "unexpected_session_end")
            require(not has_tool(e), "unexpected_tool")
        return stamp, e

    def requested_session(self):
        return {"type": "realtime", "model": "cascade", "output_modalities": ["audio"], "tools": [],
                "audio": {"input": {"format": {"type": "audio/pcm", "rate": RATE},
                                    "turn_detection": {"type": "semantic_vad", "create_response": True,
                                        "interrupt_response": False, "candidate_silence_ms": 500,
                                        "max_silence_ms": 1500, "completion_threshold": .5}},
                          "output": {"format": {"type": "audio/pcm", "rate": 24000}}},
                # Native model auto-response does not mean natural VAD commit.
                "playback_commit_policy": "ack_only",
                "max_output_tokens": self.args.max_output_tokens, "extra_body": {"auto_response": False}}

    async def open(self):
        from websockets.asyncio.client import connect
        class FixedTarget(connect):
            def process_redirect(self, exc):
                return exc
        self.ws = await FixedTarget(protocol_url(self.url), additional_headers={"Authorization": "Bearer "+self.key},
                                    proxy=None, open_timeout=self.args.timeout, close_timeout=1,
                                    max_size=MAX_FRAME, max_queue=16)
        self.admission_evidence["phase"] = "session_update"
        body = self.requested_session()
        await self.send("session.update", session=body)
        created = updated = None
        async with asyncio.timeout(self.args.timeout):
            for _ in range(128):
                _, e = await self.receive(self.admission_evidence)
                if e["type"] in ("session.created", "session.updated"):
                    if e["type"] == "session.created":
                        created = obj(e.get("session"))
                    else:
                        updated = obj(e.get("session"))
                    if created is not None and updated is not None:
                        break
        require(created is not None and updated is not None
                and ident(created.get("id")) and created.get("id") == updated.get("id")
                and updated.get("type") == "realtime" and updated.get("model") == "cascade"
                and updated.get("output_modalities") == ["audio"], "session_contract")
        # This is a pre-input configuration refusal, distinct from observing
        # an actual function-call event. Never echo tools or permit a call.
        self.admission_evidence["phase"] = "session_contract"
        if isinstance(updated.get("tools"), list):
            self.admission_evidence["exposed_tools_count"] = len(updated["tools"])
        require(not updated.get("tools"), "unexpected_session_tools")
        # Echoes are optional in the public session shape. If supplied, compare
        # only the shared requested fields; never store prompt or tool contents.
        input_config = obj(obj(updated.get("audio")).get("input"))
        output = obj(obj(updated.get("audio")).get("output"))
        expected_input = body["audio"]["input"]["format"]
        expected_output = body["audio"]["output"]["format"]
        require(input_config.get("format") == expected_input and output.get("format") == expected_output,
                "session_contract")
        turn = input_config.get("turn_detection")
        required = body["audio"]["input"]["turn_detection"]
        observed = isinstance(turn, dict) and all(k in turn for k in required)
        if isinstance(turn, dict):
            require(all(k not in turn or turn[k] == v for k, v in required.items()), "session_contract")
        observed_auto = obj(updated.get("extra_body")).get("auto_response")
        if "auto_response" in obj(updated.get("extra_body")):
            require(observed_auto is False, "session_contract")
        if "max_output_tokens" in updated:
            require(updated["max_output_tokens"] == body["max_output_tokens"], "session_contract")
        self.output_rate = expected_output["rate"]
        self.session_report = {"vad_readback": "confirmed" if observed else "NOT_OBSERVED",
                               "turn_based_readback": "confirmed" if observed_auto is False else "NOT_OBSERVED",
                               "output_cap_readback": "confirmed" if "max_output_tokens" in updated else "NOT_OBSERVED",
                               "audio_format_readback": "confirmed",
                               "route_identity": "operator_configured_not_verified"}
        self.admission_evidence["phase"] = "ready"

    async def close(self):
        if self.closed:
            return self.close_status
        self.closed = True
        if self.ws is not None:
            try:
                # Native Cascade supports detached/resumable lease on a bare
                # transport close (#328). Explicit close only this socket.
                if self.session_id is not None:
                    self.close_status = "unconfirmed"
                    if self.ws.close_code is None:
                        async with asyncio.timeout(min(5, self.args.timeout)):
                            await self.send("session.close")
                            evidence = {}
                            for _ in range(128):
                                _, event = await self.receive(evidence, closing=True)
                                if event["type"] == "session.closed":
                                    if (event.get("reason") == "client_close"
                                            and event.get("session_id") == self.session_id):
                                        self.close_status = "confirmed"
                                    break
            except Exception:
                # Do not replace the original failure or retry a close.
                pass
            finally:
                try:
                    await self.ws.close()
                except Exception:
                    pass
        return self.close_status

    async def turn(self, fixture, row, go):
        # A shared monotonic schedule sets every admitted socket's first
        # capture slot; record its actual send timestamp and pacing lag.
        stamps = {}
        evidence = {"received_event_counts": {}, "input_chunks_sent": 0,
                    "input_samples_sent": 0, "input_feed_complete": False,
                    "speech_end_sent": False, "output_pcm_bytes_received": 0,
                    "final_transcript_nonempty": False}
        row["diagnostics"] = evidence
        async def feed():
            offset_start = self.audio_cursor
            for stop, pcm in fixture.chunks():
                scheduled = go + stop/RATE
                await asyncio.sleep(max(0, scheduled-time.monotonic()))
                tick = time.monotonic()
                stamps.setdefault("first_send", tick)
                stamps["max_feed_lag_ms"] = max(stamps.get("max_feed_lag_ms", 0), (tick-scheduled)*1000)
                await self.send("input_audio_buffer.append", audio=base64.b64encode(pcm).decode("ascii"),
                                format="pcm16", sample_rate_hz=RATE,
                                duration_ms=len(pcm)/32, audio_end_ms=(offset_start+stop)/16)
                evidence["input_chunks_sent"] += 1
                evidence["input_samples_sent"] += len(pcm)//2
                if stop == fixture.speech_end_sample:
                    stamps["speech_end"] = time.monotonic()
                    evidence["speech_end_sent"] = True
            self.audio_cursor += fixture.frames
            evidence["input_feed_complete"] = True

        async def read():
            rid = input_id = None
            done = first_audio = asr_final = endpoint = None
            audio_bytes = 0
            trace_result = None
            candidate_traces = []
            count = 0
            while count < MAX_EVENTS:
                try:
                    if done is None:
                        at, e = await self.receive(evidence)
                    else:
                        left = done + self.args.trace_grace - time.monotonic()
                        if left <= 0:
                            break
                        at, e = await asyncio.wait_for(self.receive(evidence), left)
                except TimeoutError:
                    if done is not None:
                        break
                    raise
                count += 1
                kind = e["type"]
                erid = response_id(e)
                if kind == "input_audio_buffer.speech_started":
                    stamps.setdefault("speech_started", at)
                elif kind == "input_audio_buffer.speech_stopped":
                    endpoint = endpoint if endpoint is not None else at
                    stamps.setdefault("endpoint", at)
                elif kind == "input_audio_buffer.committed":
                    stamps.setdefault("committed", at)
                elif kind in ASR_FINAL:
                    text = e.get("transcript")
                    if isinstance(text, str) and text.strip():
                        item = ident(e.get("item_id"))
                        require(item is not None and input_id in (None, item), "duplicate_input")
                        input_id, asr_final = item, asr_final if asr_final is not None else at
                        evidence["final_transcript_nonempty"] = True
                        stamps.setdefault("asr_final", at)
                elif kind == "response.created":
                    require(obj(e.get("response")).get("output_modalities") == ["audio"], "unexpected_output_modality")
                    require(erid and erid not in self.seen_responses and rid in (None, erid), "duplicate_response")
                    rid = erid
                    stamps.setdefault("response_created", at)
                elif kind == "response.listen":
                    # Native Listen._wire_fields puts the entire internal event
                    # in canonical response.metadata; no legacy reason aliases.
                    metadata = obj(obj(e.get("response")).get("metadata"))
                    duplex = obj(metadata.get("duplex_event"))
                    containers = (e, obj(e.get("metadata")), metadata, duplex)
                    sources = [v for v in (obj(metadata.get("vllm_omni")).get("listen_source"),
                                           metadata.get("reason")) if v is not None]
                    source = next((v for v in sources if v in ("asr_empty", "response_judge")), None)
                    # Check both public association and the native event echoed
                    # under metadata. Never discard an owned input rejection.
                    associated = erid is not None or any(
                        c.get(k) is not None for c in containers
                        for k in ("response_id", "input_item_id", "realtime_item_id", "item_id")) or any(
                        obj(c.get("vllm_omni")).get("omniduplex_input_item_id") is not None for c in containers)
                    if not associated and source is None:
                        if sources and all(v == "silence_or_noise" for v in sources):
                            evidence["silence_or_noise_events"] = evidence.get("silence_or_noise_events", 0) + 1
                            continue
                        if not any(k in stamps for k in ("speech_started", "endpoint", "committed", "asr_final", "response_created")):
                            # Only before seeing any owned utterance; unknown
                            # listening notifications after onset remain failures.
                            evidence["unassociated_pre_input_listen_events"] = evidence.get("unassociated_pre_input_listen_events", 0) + 1
                            continue
                    evidence["listen_source"] = source if source is not None else "other"
                    raise Check("judge_no_response" if source == "response_judge" else
                                "asr_empty" if source == "asr_empty" else "no_response")
                elif kind in AUDIO:
                    require(rid is not None and erid == rid and done is None, "foreign_response")
                    b64 = e.get("delta")
                    require(isinstance(b64, str), "invalid_audio")
                    if not b64:
                        continue
                    # Explicit non-PCM formats must never be counted as PCM16
                    # merely because their decoded byte length is even.
                    require(e.get("format") is None or e.get("format") == "pcm16", "invalid_audio")
                    try:
                        pcm = base64.b64decode(b64, validate=True)
                    except (ValueError, binascii.Error):
                        raise Check("invalid_audio") from None
                    require(len(pcm) > 0 and len(pcm) % 2 == 0, "invalid_audio")
                    first_audio = first_audio if first_audio is not None else at
                    audio_bytes += len(pcm)
                    evidence["output_pcm_bytes_received"] = audio_bytes
                    stamps.setdefault("first_audio", at)
                    # Match the shipped Console/client PCM24k fallback when
                    # the server does not put a sample rate on each delta.
                    reported = e.get("sample_rate_hz")
                    rate = reported or self.output_rate or 24000
                    row["output_rate_source"] = ("event" if reported is not None else
                                                  "session_or_prior_event" if self.output_rate is not None
                                                  else "client_default_24000")
                    require((reported is None or type(reported) is int and reported == rate)
                            and type(rate) is int and 8000 <= rate <= 96000, "invalid_audio")
                    require(self.output_rate in (None, rate), "invalid_audio")
                    self.output_rate = rate
                    cursor = round(audio_bytes * 500 / rate)
                    require(cursor <= self.args.max_output_seconds*1000, "output_limit")
                    # Synthetic sink only, no claim of device playback.
                    fields = {"response_id": rid, "played_ms": cursor, "committed_ms": cursor}
                    if ident(e.get("item_id")):
                        fields["item_id"] = e["item_id"]
                    await self.send("playback.ack", **fields)
                elif kind == "response.done":
                    require(rid and erid == rid and done is None, "duplicate_response")
                    terminal = obj(e.get("response")).get("status")
                    evidence["response_status"] = terminal if terminal in ("completed", "failed", "cancelled", "incomplete") else "other"
                    stamps.setdefault("done", at)
                    require(terminal == "completed", "response_not_completed")
                    require(first_audio is not None, "no_audio")
                    done = at
                    self.seen_responses.add(rid)
                elif kind == "console.performance.response":
                    trace = obj(e.get("trace"))
                    if rid and done is not None:
                        candidate = match_trace(self.profile, trace, rid, input_id)
                        if candidate:
                            trace_result = candidate
                            break
                    elif len(candidate_traces) < 4:
                        candidate_traces.append(trace)
                elif kind in TEXT:
                    require(erid == rid and done is None, "foreign_response")
                    if isinstance(e.get("delta"), str) and e["delta"].strip():
                        stamps.setdefault("first_text", at)
                if done is not None and candidate_traces:
                    for trace in candidate_traces:
                        candidate = match_trace(self.profile, trace, rid, input_id)
                        if candidate:
                            trace_result = candidate
                            break
                    candidate_traces.clear()
                    if trace_result:
                        break
            require(count < MAX_EVENTS, "event_limit")
            require(done is not None and first_audio is not None, "no_audio")
            stamps.update(first_audio=first_audio, asr_final=asr_final, endpoint=endpoint, done=done)
            row["output_audio_ms"] = round(audio_bytes*500/self.output_rate, 3)
            row["output_sample_rate_hz"] = self.output_rate
            row["event_count"] = count
            row["metrics_status"] = (trace_result or {}).get("status", "NOT_OBSERVED")
            if trace_result:
                row.update({k: v for k, v in trace_result.items() if k != "status"})

        tasks = [asyncio.create_task(feed()), asyncio.create_task(read())]
        try:
            async with asyncio.timeout(self.args.timeout + fixture.frames/RATE):
                await asyncio.gather(*tasks)
            require(stamps.get("speech_end") is not None and stamps.get("first_audio", 0) >= stamps["speech_end"],
                    "response_before_input")
            row.update(outcome="completed", reason=None,
                       e2e_ttfa_estimate_ms=elapsed(stamps["speech_end"], stamps["first_audio"]),
                       client_asr_to_audio_ms=elapsed(stamps.get("asr_final"), stamps["first_audio"]),
                       client_endpoint_to_audio_ms=elapsed(stamps.get("endpoint"), stamps["first_audio"]),
                       client_e2e_total_ms=elapsed(stamps["speech_end"], stamps["done"]))
        except Exception as exc:
            reason = classify(exc)
            row.update(outcome="failed", reason=reason)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            # Timing offsets are same-client monotonic evidence, not server
            # timing. Keep them on failed turns but exclude those from latency
            # statistics; unknown/unforwarded events remain unobserved.
            row["diagnostics"]["event_offsets_ms"] = {
                name: elapsed(go, stamps.get(name)) for name in
                ("first_send", "speech_end", "speech_started", "endpoint", "committed",
                 "asr_final", "response_created", "first_text", "first_audio", "done")
            }
            if not evidence["input_feed_complete"]:
                evidence["phase"] = "input_feed"
            elif "done" in stamps:
                evidence["phase"] = "terminal_observed"
            elif "first_audio" in stamps:
                evidence["phase"] = "await_response_done"
            elif "response_created" in stamps and evidence["final_transcript_nonempty"]:
                evidence["phase"] = "await_first_audio"
            elif evidence["final_transcript_nonempty"]:
                evidence["phase"] = "await_response_created"
            elif "committed" in stamps or "response_created" in stamps:
                evidence["phase"] = "await_asr_final"
            elif "endpoint" in stamps:
                evidence["phase"] = "await_turn_commit"
            else:
                evidence["phase"] = "await_speech_endpoint"
            if evidence.get("listen_source"):
                evidence["phase"] = "listen_decision"
            row["feed_max_lag_ms"] = round(stamps["max_feed_lag_ms"], 3) if "max_feed_lag_ms" in stamps else None
            row["first_send_offset_ms"] = elapsed(go, stamps.get("first_send"))
            row["pacing_status"] = ("degraded" if (row["feed_max_lag_ms"] or 0) > 100 else
                                     "ok" if "max_feed_lag_ms" in stamps else "NOT_OBSERVED")


def selected_profiles(args):
    profile = getattr(args, "profile", "both")
    require(profile in ("both", "local", "api"), "invalid_profile")
    return ("local", "api") if profile == "both" else (profile,)


def plan(args, fixture):
    profiles = selected_profiles(args)
    groups = len(args.concurrency)*len(profiles)
    connections = sum(args.concurrency)*len(profiles)
    turns = connections*(args.warmup+args.repeats)
    require(turns <= args.max_turns and connections <= 64, "turn_budget_exceeded")
    return {"profiles": list(profiles), "groups": groups, "planned_connections": connections, "planned_turns": turns,
            "max_audio_input_seconds": round(turns*fixture.frames/RATE, 3),
            "requested_max_output_tokens_per_turn": args.max_output_tokens,
            "max_received_audio_seconds_per_turn": args.max_output_seconds,
            "max_run_seconds": args.max_run_seconds,
            "concurrency": args.concurrency, "repeats": args.repeats, "warmup": args.warmup,
            "wav_sha256": hashlib.sha256(fixture.pcm).hexdigest(),
            "speech_end_sample": fixture.speech_end_sample, "tail_ms": args.tail_ms,
            "audio_rate": RATE, "frame_ms": 20,
            "protocol": "od-v2", "diagnostics": "performance", "output_modalities": ["audio"],
            "workload": "synchronized_closed_loop_same_fixture_one_turn_per_session_per_round",
            "route_identity": "operator_configured_not_verified",
            "turn_mode": "cascade_turn_based_natural_vad",
            "cost_boundary": "bounded stimulus count only; actual provider billing may differ; no retry"}


def make_rows(args):
    rows = []
    for c in args.concurrency:
        for profile in selected_profiles(args):
            for round_index in range(args.warmup+args.repeats):
                for client in range(c):
                    rows.append({"sample": len(rows)+1, "profile": profile, "requested_concurrency": c,
                                 "admitted_concurrency": 0, "round": round_index+1, "client": client+1,
                                 "warmup": round_index < args.warmup, "outcome": "not_run", "reason": "not_started",
                                 "metrics_status": "NOT_OBSERVED", "stages": [],
                                 **{metric: None for metric in TURN_METRICS}})
    return rows


async def run_group(args, fixture, key, profile, concurrency, rows):
    clients = [Client(args.url, key, profile, args) for _ in range(concurrency)]
    active = {}
    admission = {}
    fatal = False
    async def open_client(i, client):
        t = time.monotonic()
        try:
            await client.open()
            active[i] = client
            admission[i] = ("admitted", elapsed(t, time.monotonic()))
        except Exception as exc:
            admission[i] = (classify(exc), elapsed(t, time.monotonic()))
            await client.close()
    try:
        await asyncio.gather(*(open_client(i, c) for i, c in enumerate(clients, 1)))
        lookup = {(r["round"], r["client"]): r for r in rows}
        fatal = any(reason in FATAL or reason == "rate_limit_exceeded" for reason, _ in admission.values())
        for n in range(1, args.warmup+args.repeats+1):
            admitted = len(active)
            pending = []
            go = time.monotonic()+.05
            for i in range(1, concurrency+1):
                row = lookup[n, i]
                row.update(admitted_concurrency=admitted,
                           admission_ms=admission[i][1],
                           admission_diagnostics=clients[i-1].admission_evidence)
                if i not in active:
                    row["reason"] = admission[i][0] if admission[i][0] != "admitted" else "prior_turn_failed"
                    row["outcome"] = ("rejected" if row["reason"] in ADMISSION_BLOCKERS and n == 1 else
                                      "failed" if admission[i][0] != "admitted" and n == 1 else "not_run")
                elif not fatal:
                    row.update(active[i].session_report)
                    row.update(reason="in_progress")
                    pending.append((i, asyncio.create_task(active[i].turn(fixture, row, go))))
                else:
                    row["reason"] = "safety_stop"
            if pending:
                await asyncio.gather(*(t for _, t in pending))
                duration = elapsed(go, time.monotonic())
                for i, _ in pending:
                    lookup[n, i]["round_elapsed_ms"] = duration
            for i, _ in pending:
                row = lookup[n, i]
                if row["outcome"] != "completed":
                    if row["reason"] in FATAL or row["reason"] == "rate_limit_exceeded":
                        fatal = True
                    await active.pop(i).close()
            if fatal:
                break
    finally:
        await asyncio.gather(*(c.close() for c in clients), return_exceptions=True)
        for row in rows:
            client = clients[row["client"]-1]
            row["session_close_status"] = client.close_status
            # Record each connection once, including admission, warmup, failed
            # turns and close. Never repeat its bytes for every round.
            if row["round"] == 1:
                row["connection_wire_traffic"] = client.wire_traffic
        # Do not advance to the next load group if a known session's close
        # cannot be confirmed: a detached lease would contaminate its load.
        if any(c.close_status == "unconfirmed" for c in clients):
            fatal = True
    return fatal


async def run_matrix(args, fixture, keys, rows):
    # Alternate which configuration runs first by concurrency level; groups
    # never overlap each other or share history.
    for index, concurrency in enumerate(args.concurrency):
        profiles = selected_profiles(args)
        if index % 2:
            profiles = profiles[::-1]
        for profile in profiles:
            selected = [r for r in rows if r["profile"] == profile and r["requested_concurrency"] == concurrency]
            if await run_group(args, fixture, keys[profile], profile, concurrency, selected):
                return "safety_stop"
    return "finished"


def write_report(report, directory):
    # Dedicated new directory only: avoid overwriting a previous run or
    # traversing pre-existing report symlinks.
    os.mkdir(directory, mode=0o700)
    def write(name, fn):
        path = directory / name
        fd = os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            fn(f)
    write("report.json", lambda f: json.dump(report, f, ensure_ascii=False, allow_nan=False, indent=2))
    common = ("sample", "profile", "requested_concurrency", "admitted_concurrency", "round", "client", "warmup")
    fields = (*common, "outcome", "reason", "metrics_status", "admission_ms",
              "first_send_offset_ms", "feed_max_lag_ms", "pacing_status", "round_elapsed_ms", "session_close_status",
              "output_audio_ms", "output_sample_rate_hz", "output_rate_source", *TURN_METRICS)
    def turns(f):
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(report["rows"])
    def stages(f):
        w = csv.DictWriter(f, fieldnames=(*common, "request", "stage_id", "stage", "start_basis", "first_basis",
                                         "first_output_ms", "total_ms", "observation", "api_asr_completed"))
        w.writeheader()
        for row in report["rows"]:
            for stage in row["stages"]:
                w.writerow({**{k: row[k] for k in common}, **stage})
    write("turns.csv", turns)
    write("stages.csv", stages)
    def summary(f):
        header = ("profile", "requested_concurrency", "admitted_concurrency", "stage", "stage_id",
                  "start_basis", "first_basis", "metric", "observed_turns", "n", "p50_ms", "p95_ms", "max_ms")
        w = csv.DictWriter(f, fieldnames=header)
        w.writeheader()
        for group in report.get("summary", []):
            common_group = {k: group[k] for k in header[:3]}
            for metric in TURN_METRICS:
                w.writerow({**common_group, "metric":metric, **group[metric]})
            for stage in group["stages"]:
                base = {k: stage[k] for k in ("stage","stage_id","start_basis","first_basis","observed_turns")}
                for metric in STAGE_METRICS:
                    w.writerow({**common_group, **base, "metric":metric, **stage[metric]})
    write("summary.csv", summary)


def parse(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="wss://YOUR_TEST_GATEWAY/v1/realtime")
    parser.add_argument("--wav", required=True, type=Path)
    parser.add_argument("--speech-end-sample", required=True, type=int,
                        help="Exclusive sample index: last speech sample + 1 at 16 kHz")
    parser.add_argument("--profile", choices=("both", "local", "api"), default="both",
                        help="Select dedicated benchmark application(s)")
    parser.add_argument("--concurrency", default="1,2,4")
    parser.add_argument("--repeats", type=int, default=2)
    parser.add_argument("--warmup", type=int, default=1)
    parser.add_argument("--tail-ms", type=int, default=3500)
    parser.add_argument("--max-turns", type=int, default=64)
    parser.add_argument("--max-run-seconds", type=int, default=600)
    parser.add_argument("--max-output-tokens", type=int, default=128)
    parser.add_argument("--max-output-seconds", type=int, default=30)
    parser.add_argument("--timeout", type=int, default=30)
    parser.add_argument("--trace-grace", type=float, default=2)
    parser.add_argument("--report-dir", type=Path)
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--confirm-test-target", action="store_true",
                        help="Confirm selected dedicated nonproduction test app(s), tools disabled and billing authorized")
    args = parser.parse_args(argv)
    try:
        args.concurrency = [int(v) for v in args.concurrency.split(",")]
    except ValueError:
        parser.error("invalid concurrency")
    if not (1 <= len(args.concurrency) <= 8 and len(set(args.concurrency)) == len(args.concurrency)
            and all(1 <= n <= 16 for n in args.concurrency)
            and 1 <= args.repeats <= 50 and 0 <= args.warmup <= 5
            and 2000 <= args.tail_ms <= 10000 and 1 <= args.max_turns <= 1000
            and 10 <= args.max_run_seconds <= 7200 and 1 <= args.max_output_tokens <= 512
            and 1 <= args.max_output_seconds <= 120 and 5 <= args.timeout <= 120
            and .1 <= args.trace_grace <= 10):
        parser.error("invalid benchmark bounds")
    if args.run and (not args.confirm_test_target or not args.report_dir or args.report_dir.exists()):
        parser.error("--run requires --confirm-test-target and a new --report-dir")
    return args


def run(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    config = None
    if not argv:
        if __name__ == "__main__":
            from realtime_test_config import TestConfigError, load_config, safe_parse
        else:
            from scripts.realtime_test_config import TestConfigError, load_config, safe_parse
        try:
            config = load_config("performance")
            args = safe_parse(parse, config.argv)
        except TestConfigError as exc:
            print("benchmark blocked:", exc.code, file=sys.stderr)
            return 2
    else:
        args = parse(argv)
    try:
        fixture = load_audio(args.wav, args.speech_end_sample, args.tail_ms)
        configuration = plan(args, fixture)
        validate_url(args.url)
        if not args.run:
            print(json.dumps({"version": VERSION, "mode": "dry_run", "plan": configuration}, indent=2))
            return 0
        require(args.url != "wss://YOUR_TEST_GATEWAY/v1/realtime", "invalid_target")
        secret_source = config.keys if config is not None else os.environ
        key_names = {"local": LOCAL_KEY, "api": API_KEY}
        keys = {profile: secret_source.get(key_names[profile], "") for profile in selected_profiles(args)}
        require(all(KEY.fullmatch(k) for k in keys.values()) and len(set(keys.values())) == len(keys),
                "test_keys_required")
        if config is not None:
            # Every configured run gets a fresh directory; only the parent is
            # created here, and only after target / key preflight.
            args.report_dir.parent.mkdir(parents=True, exist_ok=True)
        rows = make_rows(args)
        started = time.monotonic()
        async def bounded():
            return await asyncio.wait_for(run_matrix(args, fixture, keys, rows), args.max_run_seconds)
        try:
            outcome = asyncio.run(bounded())
        except TimeoutError:
            outcome = "run_budget_exhausted"
        except KeyboardInterrupt:
            outcome = "interrupted"
        for row in rows:
            if row["reason"] in ("not_started", "in_progress") and outcome != "finished":
                row["reason"] = outcome
        summaries = summarize(rows)
        measured = [r for r in rows if not r["warmup"]]
        success = outcome == "finished" and all(r["outcome"] == "completed" for r in measured)
        complete_metrics = success and all(r["metrics_status"] == "complete" and
                                           r.get("pacing_status") == "ok" for r in measured)
        status = "complete" if complete_metrics else "partial" if success else "failed"
        report = {"version": VERSION, "mode": "live_test_gateway", "status": status,
                  "stop_reason": outcome, "plan": configuration, "elapsed_s": round(time.monotonic()-started, 3),
                  "rows": rows, "summary": summaries, "wire_traffic": aggregate_wire(rows),
                  "wire_traffic_groups": aggregate_wire_groups(rows)}
        write_report(report, args.report_dir)
        for s in summaries:
            latency = s["e2e_ttfa_estimate_ms"]
            print(f"{s['profile']} C={s['requested_concurrency']} admitted={s['admitted_concurrency']} "
                  f"completed={s['completed']}/{s['attempts']} E2E-TTFA n={latency['n']} "
                  f"P50={latency['p50_ms']}ms P95={latency['p95_ms']}ms")
            print("  outcomes:", json.dumps(s["outcomes"]), "reasons:", json.dumps(s["reasons"]))
            for metric in ("gateway_ttfa_ms", "gateway_ttft_ms", "gateway_endpoint_to_audio_ms"):
                value = s[metric]
                print(f"  {metric}: n={value['n']} P50={value['p50_ms']} P95={value['p95_ms']}")
            for stage in s["stages"]:
                f, t = stage["first_output_ms"], stage["total_ms"]
                print(f"  Stage {stage['stage_id']} {stage['stage']} "
                      f"first n={f['n']} P50={f['p50_ms']} P95={f['p95_ms']} | "
                      f"total n={t['n']} P50={t['p50_ms']} P95={t['p95_ms']}")
        print(f"status={status}; stop_reason={outcome}; JSON/CSV written")
        if config is not None:
            print("configured report run directory:", args.report_dir.name)
        return 0 if complete_metrics else 2 if success else 1
    except Check as exc:
        print("benchmark blocked:", exc.code, file=sys.stderr)
        return 2
    except (OSError, ValueError, ImportError):
        # Avoid reflecting file paths, endpoint and provider text.
        print("benchmark blocked: local_configuration_or_report_failure", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(run())
