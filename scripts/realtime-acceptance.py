#!/usr/bin/env python3
"""Independent, bounded Gateway black-box acceptance (no judge model).

No arguments: load the repository-root .env.test (safe dry-run by default).
Explicit --list / --dry-run do not read the file. Live/staging runs require
explicit test-target confirmation; secrets aren't command-line arguments.
"""
from __future__ import annotations

import argparse
import base64
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sys
import tempfile
import time
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

VERSION = 2
KEY_ENV = "OD_REALTIME_TEST_API_KEY"
MAX_MESSAGE = 4 << 20
MAX_EVENTS = 4096
MAX_TEXT = 16384
KEY_PATTERN = re.compile(r"od_sk_[A-Za-z0-9_-]{4,512}\Z")
TEXT_DELTAS = {"response.output_text.delta"}
AUDIO_DELTAS = {"response.output_audio.delta"}
AUDIO_DONE = {"response.output_audio.done"}
TRANSCRIPT_DELTAS = {"response.output_audio_transcript.delta"}
TRANSCRIPT_DONE = {"response.output_audio_transcript.done"}
TEXT_DONE = {"response.output_text.done"}
AUDIO_EVENTS = AUDIO_DELTAS | AUDIO_DONE | TRANSCRIPT_DELTAS | TRANSCRIPT_DONE
RETIRED_TYPES = {"conversation.item.created", "response.text.delta", "response.text.done",
                 "response.audio.delta", "response.audio.done", "response.audio_transcript.delta",
                 "response.audio_transcript.done", "conversation.item.input_audio_transcription.done",
                 "input_audio_transcript.done", "asr.transcript"}
SAFE_TYPES = TEXT_DELTAS | AUDIO_EVENTS | TEXT_DONE | {
    "speech_text_buffer.updated", "session.created", "session.updated", "session.closed", "session.expired",
    "conversation.item.added", "conversation.item.done", "conversation.item.deleted",
    "conversation.item.truncated", "conversation.item.input_audio_transcription.completed",
    "conversation.item.input_audio_transcription.partial", "conversation.item.input_audio_transcription.failed",
    "input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped",
    "input_audio_buffer.committed", "input_audio_buffer.cleared", "input_audio_buffer.processed",
    "response.created", "response.done", "response.listen", "response.speak",
    "response.output_item.added", "response.output_item.done",
    "response.content_part.added", "response.content_part.done",
    "response.function_call_arguments.delta", "response.function_call_arguments.done",
    "console.performance.response", "console.performance.first_packet",
    "console.performance.ignored", "console.mcp.started", "console.mcp.completed",
    "rate_limits.updated", "error", "output_audio_buffer.cleared",
    "playback.acknowledged", "overlap.decision", "session.heartbeat_ack", "session.stats", "turn.event",
    "duplex.input.processing",
}
SAFE_UPSTREAM = {"speech_text_buffer.append", "speech_text_buffer.commit", "speech_text_buffer.clear",
                 "session.update", "session.close", "session.heartbeat", "conversation.item.create",
                 "conversation.item.delete", "conversation.item.truncate", "response.create",
                 "response.cancel", "input_audio_buffer.append", "input_audio_buffer.commit",
                 "input_audio_buffer.clear", "output_audio_buffer.clear", "playback.ack",
                 "playback.interrupted", "acceptance.unsupported_event"}
SAFE_ERRORS = {
    "speech_invalid", "speech_busy", "speech_unavailable", "speech_conflict", "speech_limit", "speech_timeout",
    "capacity_exhausted", "service_maintenance", "no_healthy_instance",
    "authorization_error", "invalid_frame", "upstream_error", "server_error",
    "invalid_request_error", "provider_error", "semantic_interrupt_unavailable",
    "llm_route_unconfirmed", "asr_route_unconfirmed", "tts_route_unconfirmed",
    # Fixed native manager/runner and OmniDuplex provider failure codes.
    "resource_exhausted", "replica_unavailable", "session_exists", "session_closed",
    "internal_error", "runtime_append_failed", "runtime_data_plane_stream_failed",
    "response_already_active", "response_create_without_input",
    "text_only_turn_unsupported", "request_context_budget_exceeded",
    "context_length_exceeded", "api_asr_turn_failed", "api_llm_turn_failed",
    "api_tts_turn_failed", "native_tts_input_stream_closed",
}
ADMISSION_BLOCKERS = {"capacity_exhausted", "resource_exhausted", "replica_unavailable",
                      "service_maintenance", "no_healthy_instance"}
LOCAL_ROUTE_BLOCKERS = {"llm_route_unconfirmed", "asr_route_unconfirmed", "tts_route_unconfirmed"}
SPECIALIZED_CASES = {"P04", "V01", "V02", "V03", "V04", "V05", "F01", "J04"}
LOCAL_READBACK_BLOCKERS = {"vad_unconfirmed", "audio_format_unconfirmed", "manual_turn_unconfirmed",
                           "audio_modality_unconfirmed", "text_modality_unconfirmed", "voice_modality_unconfirmed",
                           "voice_pcm_unconfirmed", "tool_permission_unconfirmed", "unexpected_session_tools",
                           "sdk_output_switch_rejected", "playback_policy_unconfirmed", "semantic_interrupt_unconfirmed"}
TERMINAL_STATUSES = {"completed", "cancelled", "failed", "incomplete"}
SESSION_CONFIG = {
    "model": "cascade", "type": "realtime", "output_modalities": ["text"], "turn_detection": None,
    "extra_body": {"auto_response": False}, "tools": [],
}
CASES = {
    "S01": ("direct_speech", 2, 1),
    "J04": ("text_final_judge", 6, 4),
    "P01": ("auth_admission", 0, 3),
    "P02": ("unsupported_event_and_reconnect", 0, 2),
    "P03": ("session_parameter_contract", 0, 5),
    "P04": ("silent_audio_contract", 0, 1),
    "V01": ("voice_roundtrip", 1, 1),
    "V02": ("streaming_batch_asr", 2, 2),
    "V03": ("live_modality_switch", 2, 1),
    "F01": ("function_continuation", 2, 1),
    "T01": ("arithmetic_and_history", 2, 1),
    "T02": ("fresh_session_history", 3, 2),
    "C01": ("concurrent_distinct_answers", 2, 2),
    "C02": ("single_slot_rejection_release", 0, 3),
    "C03": ("concurrent_cancel_peer_survival", 3, 2),
    "R02": ("detached_slot_recovery", 0, 4),
    "R01": ("staging_fault_recovery", 4, 2),
    "V04": ("streaming_semantic_interruption", 4, 2),
    "V05": ("voice_playback_continuation", 2, 1),
}
SUITES = {
    "protocol": ("P01", "P03", "P04", "P02"),
    "smoke": ("P01", "T01", "C01", "P02"),
    "concurrency": ("C01",),
    "cancel": ("C03",),
    "capacity": ("C02",),
    "voice": ("V01", "V02", "V03"),
    "tools": ("F01",),
    "history": ("T02",),
    "recovery": ("R02",),
    "fault": ("R01",),
    "interrupt": ("V04",),
    "judge": ("J04", "V04"),
    "judge-text": ("J04",),
    "judge-offline": (),
    "playback": ("V05",),
    # Keep the historic ten-case Full stable; All adds the independently
    # available cases, then explicit pending live coverage rows. P02 stays
    # the last actual network case because it deliberately disconnects.
    "full": ("P01", "P03", "P04", "T01", "C01", "V01", "V02", "V03", "F01", "P02"),
    "all": ("P01", "P03", "C02", "R02", "P04", "T01", "T02", "C01", "C03",
            "V01", "V02", "V03", "V05", "F01", "R01", "J04", "V04", "P02"),
}
PENDING_LIVE_NAMES = {}
PENDING = {
    "M01": "quantitative multi-sample performance gates",
}


class CheckError(Exception):
    """Only fixed classifications may leave the engine."""
    def __init__(self, code, *, blocked=False):
        super().__init__(code)
        self.code = code
        self.blocked = blocked


class PlanOverBudget(CheckError):
    """Only already-validated, nonsecret planner fields are exposed."""

    def __init__(self, args, cases, planned_turns, planned_conn):
        super().__init__("plan_over_budget", blocked=True)
        self.summary = {
            "suite": args.suite,
            "selected_cases": list(cases),
            "parallel": args.parallel,
            "planned_turns": planned_turns,
            "max_turns": args.max_turns,
            "planned_connections": planned_conn,
            "max_connections": args.max_connections,
            "over_budget": [
                field for field, planned, maximum in (
                    ("max_turns", planned_turns, args.max_turns),
                    ("max_connections", planned_conn, args.max_connections),
                ) if planned > maximum
            ],
        }


def obj(value):
    return value if isinstance(value, dict) else {}


def ident(value):
    return value if isinstance(value, str) and 0 < len(value) <= 256 else None


def require(condition, code, *, blocked=False):
    if not condition:
        raise CheckError(code, blocked=blocked)


def validate_url(url):
    try:
        p = urlsplit(url)
        port = p.port  # validate invalid / overflow ports eagerly
    except ValueError:
        raise CheckError("invalid_target", blocked=True) from None
    require(
        p.scheme in ("ws", "wss") and p.hostname and not p.username
        and p.password is None and p.path == "/v1/realtime" and not p.fragment
        and (not p.query or parse_qsl(p.query, keep_blank_values=True) == [("model", "cascade")])
        and not any(c.isspace() or ord(c) < 32 for c in url)
        and (port is None or 0 < port <= 65535),
        "invalid_target", blocked=True,
    )
    require(p.scheme == "wss" or p.hostname in ("127.0.0.1", "::1"),
            "insecure_remote_target", blocked=True)
    return url


def decode_event(raw):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate")
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError("nonfinite")

    require(isinstance(raw, str), "binary_server_frame")
    try:
        event = json.loads(raw, object_pairs_hook=unique, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise CheckError("malformed_server_json") from None
    require(isinstance(event, dict) and ident(event.get("type")), "missing_event_type")
    return event


def error_code(event):
    code = obj(event.get("error")).get("code")
    return code if isinstance(code, str) and code in SAFE_ERRORS else "other"


def response_id(event):
    refs = [value for value in (
        event.get("response_id"), obj(event.get("response")).get("id"),
    ) if value is not None]
    require(all(ident(value) for value in refs), "invalid_response_id")
    require(len(set(refs)) <= 1, "conflicting_response_id")
    return refs[0] if refs else None


def check_input_ref(event, expected):
    metadata = obj(obj(event.get("response")).get("metadata"))
    duplex = obj(metadata.get("duplex_event"))
    refs = [event.get("input_item_id"), duplex.get("input_item_id"), duplex.get("realtime_item_id")]
    refs.extend(obj(item.get("vllm_omni")).get("omniduplex_input_item_id")
                for item in (event, obj(event.get("metadata")), metadata, duplex))
    refs = [value for value in refs if value is not None]
    require(all(value == expected for value in refs), "foreign_input_reference")
    return bool(refs)


def kind_is_assistant_item(event):
    return event["type"].startswith("conversation.item.") and obj(event.get("item")).get("role")=="assistant"


def no_tool(event):
    kind = event["type"]
    if kind.startswith("response.function_call_arguments.") or kind.startswith("console.mcp."):
        return False
    if obj(event.get("item")).get("type") in ("function_call", "function_call_output"):
        return False
    outputs = obj(event.get("response")).get("output", [])
    return not (isinstance(outputs, list) and any(obj(value).get("type") == "function_call" for value in outputs))


def validate_vad_readback(session, expected, checks):
    """Verify actual ACK, regardless of the canonical downstream location.

    Gateway normalizes the GA request to the Native top-level turn_detection;
    Native publishes that adopted session value. Some projection paths also
    include the nested GA field. Neither a missing field nor a contradictory
    value proves that VAD was configured, so fail closed before audio input.
    """
    audio_input = obj(obj(session.get("audio")).get("input"))
    candidates = [(name, source["turn_detection"]) for name, source in
                  (("top_level", session), ("audio_input", audio_input))
                  if "turn_detection" in source]
    checks["vad_readback_location"] = ("both" if len(candidates) == 2 else
                                      candidates[0][0] if candidates else "missing")
    reason = "manual_turn_unconfirmed" if expected is None else "vad_unconfirmed"
    def fail(outcome):
        checks["vad_readback_result"] = outcome
        raise CheckError(reason, blocked=True)
    def same(a, b):
        # In Python False == 0 and True == 1. Protocol booleans must be actual
        # booleans; equivalent JSON number encodings can compare numerically.
        if isinstance(a, bool) or isinstance(b, bool):
            return type(a) is type(b) and a == b
        if isinstance(a, dict) and isinstance(b, dict):
            return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
        if isinstance(a, list) and isinstance(b, list):
            return len(a) == len(b) and all(same(x,y) for x,y in zip(a,b))
        return a == b
    if not candidates:
        fail("missing")
    if len(candidates) == 2:
        a, b = candidates[0][1], candidates[1][1]
        if isinstance(a, dict) and isinstance(b, dict):
            if any(not same(a[k], b[k]) for k in a.keys() & b.keys()):
                fail("conflict")
        elif not same(a, b):
            fail("conflict")
    if expected is None:
        if any(value is not None for _, value in candidates):
            fail("mismatch")
    else:
        if any(not isinstance(value, dict) for _, value in candidates):
            fail("mismatch")
        fields = {k: ("missing" if any(k not in value for _, value in candidates) else
                      "mismatch" if any(not same(value[k], v) for _, value in candidates) else
                      "confirmed") for k,v in expected.items()}
        checks["vad_readback_fields"] = fields  # request-defined names only; never echo actual values
        if any(status != "confirmed" for status in fields.values()):
            fail("mismatch")
    checks["vad_readback_result"] = "confirmed"


def part_text(part, *, lifecycle=False):
    require(isinstance(part, dict), "invalid_output_part")
    kind = part.get("type")
    require(kind not in ("output_audio", "audio"), "unexpected_audio")
    # GA content-part events use text; assistant item snapshots use output_text.
    # These are distinct schema locations, not legacy aliases.
    require(kind == ("text" if lifecycle else "output_text"), "unexpected_content_part")
    value = part.get("text")
    require(isinstance(value, str) and len(value) <= MAX_TEXT, "invalid_text")
    return value


def message_text(item):
    require(isinstance(item, dict), "invalid_output_item")
    if item.get("type") != "message":
        return None
    content = item.get("content", [])
    require(isinstance(content, list), "invalid_output_content")
    text = [part_text(part) for part in content]
    value = "".join(text) if text else None
    require(value is None or len(value) <= MAX_TEXT, "text_budget_exhausted")
    return value


def terminal_text(event):
    outputs = obj(event.get("response")).get("output")
    if outputs is None:
        return None
    require(isinstance(outputs, list), "invalid_response_output")
    parts = [value for item in outputs if (value := message_text(item)) is not None]
    value = "".join(parts) if parts else None
    require(value is None or len(value) <= MAX_TEXT, "text_budget_exhausted")
    return value


def empty_wire_traffic():
    return {"upstream": {}, "downstream": {}}


def record_wire(traffic, direction, raw, kind):
    # Never retain payloads, unknown provider-generated event names or raw IDs.
    allowed = SAFE_UPSTREAM if direction == "upstream" else SAFE_TYPES | RETIRED_TYPES
    name = kind if isinstance(kind,str) and kind in allowed else "other"
    row = traffic[direction].setdefault(name, {"count":0,"utf8_bytes":0})
    row["count"] += 1
    row["utf8_bytes"] += len(raw.encode("utf-8")) if isinstance(raw,str) else 0


def receive_recorded(ev, raw):
    try:
        event = decode_event(raw)
    except CheckError:
        record_wire(ev.wire_traffic,"downstream",raw,None)
        raise
    record_wire(ev.wire_traffic,"downstream",raw,event["type"])
    # Gateway public media deltas carry association/playback information, not
    # the heavy native trace snapshots. Terminal/diagnostic events keep them.
    if event["type"] in ("response.output_audio.delta", "response.output_audio_transcript.delta"):
        metadata = obj(obj(event.get("response")).get("metadata"))
        for container in (event, obj(event.get("metadata")), metadata, obj(metadata.get("duplex_event"))):
            require(not {"stage_metrics", "omniduplex_request_trace"}.intersection(
                obj(container.get("vllm_omni"))), "redundant_media_trace_snapshot")
    return event


def merge_wire(target, source):
    for direction, events in source.items():
        for name,row in events.items():
            dst=target[direction].setdefault(name,{"count":0,"utf8_bytes":0})
            for field in ("count","utf8_bytes"):
                dst[field]+=row[field]


@dataclass
class Evidence:
    events: Counter = field(default_factory=Counter)
    wire_traffic: dict = field(default_factory=empty_wire_traffic)
    turns: list = field(default_factory=list)
    checks: dict = field(default_factory=dict)
    server_error: str | None = None
    server_errors: list = field(default_factory=list)
    ready_connections: int = 0
    graceful_close_attempts: int = 0
    graceful_close_acks: int = 0


@dataclass
class Budget:
    max_turns: int
    max_connections: int
    turns: int = 0
    response_creates: int = 0
    connections: int = 0

    def generation(self):
        require(self.turns < self.max_turns, "turn_budget_exhausted", blocked=True)
        # Count send attempts, never refund an uncertain request.
        self.turns += 1

    def response_create(self):
        require(self.response_creates < self.turns, "turn_budget_exhausted", blocked=True)
        self.response_creates += 1

    def connection(self):
        require(self.connections < self.max_connections, "connection_budget_exhausted", blocked=True)
        self.connections += 1


class Runner:
    def __init__(self, args, key, *, voice_keys=None, tool_key=None):
        self.args = args
        self.key = key
        self.voice_keys = voice_keys or {}
        self.tool_key = tool_key
        self.voice_fixture = None
        self.active_case = None
        self.independent_preconditions = False
        self.last_open_role = None
        self.budget = Budget(args.max_turns, args.max_connections)
        self.salt = secrets.token_bytes(32)
        self.sessions = set()
        self.responses = set()

    def anonymous(self, value):
        return hashlib.sha256(self.salt + value.encode()).hexdigest()[:16]

    def key_role(self, case, key):
        if key == self.key:
            return "base"
        if case in ("P04", "V01", "V03", "V05") and key == self.voice_keys.get("voice"):
            return "voice"
        if case == "V04" and key == self.voice_keys.get("interrupt"):
            return "interrupt"
        if case in ("V02", "V04", "J04"):
            for role in ("streaming", "batch"):
                if key == self.voice_keys.get(role):
                    return role
        if case == "F01" and key == self.tool_key:
            return "tool"
        return "base"  # unknown/missing credentials are never treated as independent

    @asynccontextmanager
    async def open(self, key, *, diagnostics=False, protocol="od-v2"):
        from websockets.asyncio.client import connect

        class NoRedirect(connect):
            def process_redirect(self, exc):
                return exc

        self.budget.connection()
        # Only record a fixed route label, never the credential itself.
        self.last_open_role = self.key_role(self.active_case, key)
        headers = {"Authorization": "Bearer " + key} if key else {}
        parsed = urlsplit(validate_url(self.args.url))
        query = parse_qsl(parsed.query) + [("protocol",protocol)]
        if diagnostics:
            query.append(("diagnostics","performance"))
        target = urlunsplit(parsed._replace(query=urlencode(query)))
        async with NoRedirect(target, additional_headers=headers, proxy=None,
                              open_timeout=min(10, self.args.timeout), close_timeout=2,
                              max_size=MAX_MESSAGE, max_queue=16, compression=None) as ws:
            yield ws

    @asynccontextmanager
    async def session(self, ev, *, diagnostics=False, key=None, session_config=None, expected_modalities=None,
                      allow_tools=False, expected_tools=None):
        async with self.open(self.key if key is None else key, diagnostics=diagnostics) as ws:
            session = Session(self, ws, ev, diagnostics=diagnostics)
            try:
                await session.ready(session_config=session_config, expected_modalities=expected_modalities,
                                    allow_tools=allow_tools, expected_tools=expected_tools)
                yield session
            except BaseException:
                # Preserve the original test failure/cancellation. If admission
                # already happened, try a bounded explicit close of this session
                # rather than keeping its detached/resumable lease alive.
                if session.session_id is not None and ws.close_code is None:
                    try:
                        await session.graceful_close(aborting=True)
                    except Exception:
                        pass
                raise
            else:
                if not session.policy_closed:
                    await session.graceful_close()

    async def auth_admission(self, ev):
        from websockets.exceptions import InvalidStatus, ConnectionClosed
        for key, name in ((None, "missing_key"), ("od_sk_" + secrets.token_hex(32), "invalid_key")):
            try:
                async with self.open(key) as ws:
                    # Current Gateway refuses unauthenticated clients before
                    # upgrading; tolerate explicit WS policy rejection too.
                    try:
                        event = receive_recorded(ev,await asyncio.wait_for(ws.recv(), 3))
                    except ConnectionClosed as exc:
                        require(exc.rcvd is not None and exc.rcvd.code == 1008, "auth_not_rejected")
                    else:
                        require(event["type"] == "error", "unauthenticated_event")
                        # An error alone isn't sufficient; no usable socket.
                        await ws.wait_closed()
                        require(ws.close_code == 1008, "auth_not_rejected")
            except InvalidStatus as exc:
                require(exc.response.status_code in (401, 403), "auth_not_rejected")
            ev.checks[name] = True
        async with self.session(ev):
            ev.checks["valid_key_and_session_ack"] = True
            ev.checks["diagnostics_disabled"] = True

    async def unsupported_event_and_reconnect(self, ev):
        from websockets.exceptions import ConnectionClosed
        async with self.session(ev) as s:
            await s.send("acceptance.unsupported_event")
            while True:
                try:
                    event = await s.receive(allow_error=True)
                except ConnectionClosed as exc:
                    require(exc.rcvd is not None and exc.rcvd.code == 1008, "invalid_event_not_rejected")
                    s.policy_closed = True
                    break
                require(event["type"] not in {"response.created", "response.done"} | TEXT_DELTAS,
                        "invalid_event_generated_response")
            ev.checks["invalid_event_policy_close"] = True
        await asyncio.sleep(self.args.release_wait)
        async with self.session(ev):
            ev.checks["reconnected_after_policy_close"] = True

    async def session_parameter_contract(self, ev):
        from websockets.exceptions import ConnectionClosed, InvalidStatus
        async with self.session(ev):
            ev.checks["valid_session_readback"] = True
        # Explicitly obsolete protocol must be rejected during admission.
        try:
            async with self.open(self.key, protocol="legacy") as ws:
                try:
                    event = receive_recorded(ev, await ws.recv())
                    require(event["type"] == "error", "legacy_protocol_accepted")
                    await ws.wait_closed()
                    require(ws.close_code == 1008, "legacy_protocol_accepted")
                except ConnectionClosed as exc:
                    require(exc.rcvd is not None and exc.rcvd.code == 1008, "legacy_protocol_accepted")
        except InvalidStatus as exc:
            require(exc.response.status_code in (401, 403), "legacy_protocol_accepted")
        ev.checks["legacy_protocol_rejected"] = True
        # These fields are rejected before routing/generation by the Gateway.
        # One fresh connection per malformed request avoids reliance on recovery
        # after a 1008 policy close and never sends any model input.
        invalid = (
            ("invalid_session_type", {"type": "transcription"}),
            ("unsupported_input_rate", {"audio": {"input": {"format": {"type": "audio/pcm", "rate": 24000}}}}),
            ("unknown_server_parameter", {"extra_body": {"acceptance_unknown_option": True}}),
        )
        for check, overrides in invalid:
            async with self.open(self.key) as ws:
                probe = Session(self, ws, ev)
                try:
                    await probe.send("session.update", session={**SESSION_CONFIG, **overrides})
                    while True:
                        event = await probe.receive(allow_error=True)
                        require(event["type"] not in ("session.updated", "session.created")
                                and not event["type"].startswith("response."), "invalid_session_accepted")
                except ConnectionClosed as exc:
                    require(exc.rcvd is not None and exc.rcvd.code == 1008, "invalid_session_not_rejected")
            ev.checks[check] = True

    async def silent_audio_contract(self, ev):
        # Natural VAD, with create_response disabled: no explicit generation
        # opportunity, no microphone/private fixture, 50 fixed zero PCM frames.
        # An app may default to semantic interruption, which forces automatic
        # replies unless an override-enabled client explicitly selects
        # listen_only. Never rely on app defaults for a zero-generation probe.
        config = {**SESSION_CONFIG, "output_modalities": ["audio"],
                  "overlap_policy": "listen_only",
                  "audio": {"input": {"format": {"type": "audio/pcm", "rate": 16000},
                           "turn_detection": {"type": "server_vad", "create_response": False,
                                              "interrupt_response": False}},
                            "output": {"format": {"type": "audio/pcm", "rate": 24000}}}}
        config.pop("turn_detection")
        key = self.voice_keys.get("voice") or self.key
        async with self.session(ev, key=key, session_config=config, expected_modalities=["audio"]) as session:
            def check(event):
                kind = event["type"]
                require(not kind.startswith("response.") and kind not in AUDIO_EVENTS
                        and kind not in ("input_audio_buffer.speech_started", "input_audio_buffer.speech_stopped",
                                         "input_audio_buffer.committed", "conversation.item.input_audio_transcription.completed",
                                         "conversation.item.input_audio_transcription.partial", "conversation.item.input_audio_transcription.failed"),
                        "silence_generated_event")
                require(no_tool(event), "unexpected_tool")
            async def feed():
                frame = base64.b64encode(bytes(640)).decode("ascii")
                for _ in range(50):
                    await session.send("input_audio_buffer.append", audio=frame)
                    await asyncio.sleep(.02)
            async def consume():
                # All events are counted; only legitimate input flow-control and
                # non-generation session events are permitted during silence.
                while True:
                    check(await session.receive())
            reader = asyncio.create_task(consume())
            sender = asyncio.create_task(feed())
            try:
                done, _ = await asyncio.wait({reader, sender}, return_when=asyncio.FIRST_COMPLETED)
                if reader in done:
                    reader.result()  # propagate fixed policy failure, not an ExceptionGroup
                sender.result()
                await asyncio.sleep(.5)
                if reader.done():
                    reader.result()
            finally:
                for task in (reader, sender):
                    task.cancel()
                await asyncio.gather(reader, sender, return_exceptions=True)
            ev.checks["silent_frames_sent"] = 50
            ev.checks["silence_no_response_or_vad"] = True
            await session.send("input_audio_buffer.clear")
            while True:
                event = await session.receive()
                check(event)
                if event["type"] == "input_audio_buffer.cleared":
                    break
            ev.checks["input_buffer_clear_ack"] = True

    async def voice_roundtrip(self, ev):
        await extension("realtime_acceptance_voice").voice_roundtrip(self, ev, require)

    async def streaming_batch_asr(self, ev):
        await extension("realtime_acceptance_voice").streaming_batch_asr(self, ev, require)

    async def live_modality_switch(self, ev):
        await extension("realtime_acceptance_voice").live_modality_switch(self, ev, require)

    async def fresh_session_history(self, ev):
        await extension("realtime_acceptance_recovery").history_isolation(self, ev, sys.modules[__name__])

    async def detached_slot_recovery(self, ev):
        await extension("realtime_acceptance_recovery").detached_slot_recovery(self, ev, sys.modules[__name__])

    async def text_final_judge(self, ev):
        await extension("realtime_acceptance_judges").run_case(self, ev, require)

    async def streaming_semantic_interruption(self, ev):
        module = extension("realtime_acceptance_interrupt")
        controlled = getattr(self,"fixture_config",None)
        if controlled is None:
            await module.semantic_interruption(self, ev, require)
            return
        proof = extension("realtime_acceptance_fixture").FixtureProof(
            controlled, require, ttl=min(self.args.global_timeout,600))
        try:
            async with proof:
                self.interrupt_proof = proof
                await module.semantic_interruption(self, ev, require)
            proof.assert_complete()
        finally:
            self.interrupt_proof = None
            ev.checks["fixture_proof"] = proof.summary()

    async def direct_speech(self, ev):
        # Explicit --case only. Reuse the bounded PCM verifier and the
        # synthetic post-terminal drain from V05 without sending user input.
        playback = extension("realtime_acceptance_playback")
        voice = playback.voice
        config = voice.session_config(voice=False)
        config["audio"]["input"].pop("turn_detection")
        config["turn_detection"] = None
        async with self.session(ev, session_config=config, expected_modalities=["audio"]) as session:
            voice.validate_ready(session.session_readback, require)
            mode = session.session_readback.get("omniduplex_speech")
            require(mode in ("buffered", "incremental") and
                    session.session_readback.get("playback_commit_policy") == "ack_only",
                    "speech_unavailable", blocked=True)
            ev.checks.update(speech_mode=mode, synthetic_playback=True)
            prior = None
            for parts in (["欢迎来电。"], ["您好。", "请在提示音后留言。"]):
                sink = playback.DeferredSink(session, require, prior)
                output = voice.AudioOutput(sink, require, None)
                key = secrets.token_hex(12)
                self.budget.generation()
                start = time.monotonic()
                first = commit = None
                sent = 1
                await sink.send("speech_text_buffer.append", request_id=key, seq=0, text=parts[0])
                while not output.done:
                    event = await sink.receive()
                    kind = event["type"]
                    require(no_tool(event) and not kind.startswith(("input_audio_buffer.", "conversation.item.input_"))
                            and obj(event.get("item")).get("role") != "user", "unexpected_speech_input")
                    if kind == "speech_text_buffer.updated":
                        require(event.get("request_id") == key, "foreign_speech_request")
                        if commit is None and event.get("next_seq") == sent:
                            if sent < len(parts):
                                await sink.send("speech_text_buffer.append", request_id=key, seq=sent, text=parts[sent])
                                sent += 1
                            else:
                                commit = time.monotonic()
                                await sink.send("speech_text_buffer.commit", request_id=key, seq=sent)
                        continue
                    if kind in ("response.created", "response.done"):
                        metadata = obj(obj(event.get("response")).get("metadata"))
                        require(metadata.get("source") == "speech" and metadata.get("request_id") == key,
                                "foreign_speech_response")
                        require(commit is not None or mode == "incremental", "early_buffered_response")
                    if kind in AUDIO_DELTAS and first is None:
                        first = time.monotonic()
                    await output.event(event)
                require(commit is not None and first is not None and "".join(output.transcript) == "".join(parts),
                        "speech_transcript_mismatch")
                cursor = await sink.drain({"output_pcm_bytes": output.audio_bytes})
                prior = sink.pending
                ev.turns.append({"parts":len(parts), "first_pcm_ms":round(1000*(first-start)),
                                 "commit_ms":round(1000*(commit-start)), "pcm_before_commit":first < commit,
                                 "confirmed_ms":cursor, "output_pcm_bytes":output.audio_bytes})

    async def voice_playback_continuation(self, ev):
        await extension("realtime_acceptance_playback").voice_playback_continuation(self, ev, require)

    async def function_continuation(self, ev):
        await extension("realtime_acceptance_tools").run_function_call(self, ev, sys.modules[__name__])

    async def arithmetic_and_history(self, ev):
        marker = "OD" + secrets.token_hex(6).upper()
        async with self.session(ev, diagnostics=True) as s:
            await s.turn(
                f"请记住校验码 {marker}，本轮只回答 17+25 的十进制数值，不要添加任何其他字符。",
                "42",
            )
            await s.turn("请只输出我上一条消息中的完整校验码，不要添加其他字符。", marker)
            ev.checks["arithmetic"] = True
            ev.checks["same_session_history"] = True
            ev.checks["performance_diagnostics_observed"] = True

    async def concurrent_distinct_answers(self, ev):
        # All handshakes must complete before any member creates a response.
        # TaskGroup cancels sibling sessions on a failure; no hung barrier.
        count = self.args.parallel
        barrier = asyncio.Barrier(count)
        async def member():
            marker = "OD" + secrets.token_hex(8).upper()
            async with self.session(ev) as s:
                await barrier.wait()
                return await s.turn(f"只输出下面的完整校验码，不要解释或添加字符：{marker}", marker)
        tasks = []
        try:
            async with asyncio.TaskGroup() as group:
                for _ in range(count):
                    tasks.append(group.create_task(member()))
        except* CheckError as exc:
            # Every suberror has a fixed reason. Prefer a real failure over a
            # missing precondition when both occur.
            def flatten(error):
                if isinstance(error, BaseExceptionGroup):
                    for child in error.exceptions:
                        yield from flatten(child)
                elif isinstance(error, CheckError):
                    yield error
            failures = list(flatten(exc))
            raise next((e for e in failures if not e.blocked), failures[0]) from None
        intervals = [task.result() for task in tasks]
        ev.checks["matching_distinct_answers"] = count
        # A barrier proves simultaneous client submissions, not active model
        # overlap. Require observed overlapping response lifecycles separately.
        overlapped = max(start for start, _ in intervals) < min(end for _, end in intervals)
        ev.checks["observed_response_overlap"] = overlapped
        require(overlapped, "response_overlap_not_observed", blocked=True)

    async def concurrent_cancel_peer_survival(self, ev):
        await extension("realtime_acceptance_cancel").run_case(self, ev, sys.modules[__name__])

    async def staging_fault_recovery(self, ev):
        await extension("realtime_acceptance_r01").run_case(self, ev, sys.modules[__name__])

    async def single_slot_rejection_release(self, ev):
        await extension("realtime_acceptance_recovery").capacity_rejection_release(self, ev, sys.modules[__name__])

    async def case(self, case_id):
        from websockets.exceptions import InvalidStatus, ConnectionClosed, WebSocketException
        ev = Evidence()
        before = (self.budget.connections, self.budget.turns, self.budget.response_creates)
        name = CASES[case_id][0]
        self.active_case = case_id
        self.last_open_role = None
        started = time.monotonic()
        status, reason = "PASS", "all_assertions_passed"
        try:
            async with asyncio.timeout(self.args.timeout):
                await getattr(self, name)(ev)
        except CheckError as exc:
            status, reason = ("BLOCKED" if exc.blocked else "FAIL"), exc.code
        except TimeoutError:
            status, reason = "FAIL", "case_timeout"
        except InvalidStatus as exc:
            status, reason = "BLOCKED", "handshake_rejected"
            ev.checks["http_status"] = int(exc.response.status_code)
            if self.last_open_role is not None:
                ev.checks["admission_key_role"] = self.last_open_role
        except ConnectionClosed as exc:
            status, reason = "FAIL", "unexpected_socket_close"
            if exc.rcvd is not None:
                ev.checks["close_code"] = int(exc.rcvd.code)
        except (OSError, WebSocketException):
            status, reason = "BLOCKED", "transport_unavailable"
        except ExceptionGroup:
            # Do not expose arbitrary exception repr, nested messages or URLs.
            status, reason = "FAIL", "parallel_execution_error"
        except Exception:
            status, reason = "FAIL", "runner_error"
        # A later independent J04 control can be blocked by transport or
        # missing evidence after an earlier confirmed verdict mismatch.
        # Preserve that earlier failure without suppressing the stop reason.
        if case_id == "J04" and status == "BLOCKED" and any(
            row["status"] == "FAIL" for row in ev.checks.get("judge_controls", {}).values()
        ):
            status = "FAIL"
        return {
            "id": case_id, "name": name, "status": status, "reason": reason,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
            "events": dict(ev.events), "wire_traffic": ev.wire_traffic,
            "checks": ev.checks, "turns": ev.turns,
            "server_error": ev.server_error, "server_errors": ev.server_errors,
            "attempts": {
                "connections": self.budget.connections - before[0],
                "input_turns": self.budget.turns - before[1],
                "response_creates": self.budget.response_creates - before[2],
                "ready_connections": ev.ready_connections,
                "graceful_close_attempts": ev.graceful_close_attempts,
                "graceful_close_acks": ev.graceful_close_acks,
            },
        }


class Session:
    def __init__(self, runner, ws, ev, *, diagnostics=False):
        self.runner, self.ws, self.ev = runner, ws, ev
        self.diagnostics = diagnostics
        self.session_id = None
        self.session_readback = None
        self.finished = set()
        self.inputs = set()
        self.events = 0
        self.phase = "session_update"
        self.policy_closed = False
        self.strict_cancel_tail = False
        self.judge_observation = None

    async def send(self, kind, **fields):
        raw=json.dumps({"type":kind,"event_id":secrets.token_hex(12),**fields},
                       ensure_ascii=False,allow_nan=False)
        record_wire(self.ev.wire_traffic,"upstream",raw,kind)
        await self.ws.send(raw)

    async def receive(self, *, allow_error=False, allow_session_closed=False):
        event = receive_recorded(self.ev,await self.ws.recv())
        self.events += 1
        require(self.events <= MAX_EVENTS, "event_budget_exhausted")
        kind = event["type"]
        self.ev.events[kind if kind in SAFE_TYPES else "other"] += 1
        if self.judge_observation is not None:
            self.judge_observation(event, self.phase)
        require(kind not in RETIRED_TYPES, "retired_protocol_event")
        require(kind != "rate_limits.updated" or event.get("rate_limits") != [], "empty_rate_limit_event")
        if kind.startswith("console.performance."):
            require(self.diagnostics, "unsolicited_diagnostics")
        if kind.startswith("console.mcp."):
            raise CheckError("unexpected_tool")
        if kind == "error":
            code = error_code(event)
            if self.ev.server_error is None:
                self.ev.server_error = code
            entry = {"code": code, "phase": self.phase}
            if code == "resource_exhausted":
                message = obj(event.get("error")).get("message")
                match = re.fullmatch(r"duplex_session_capacity_exhausted: limit=([1-9][0-9]{0,5})", message) if isinstance(message, str) and len(message) < 100 else None
                if match:
                    entry.update(capacity_scope="head", capacity_limit=int(match.group(1)))
                elif message == "replica_capacity_exhausted: no replica group has capacity on every stage":
                    entry["capacity_scope"] = "native_replica"
            if len(self.ev.server_errors) < 16:
                self.ev.server_errors.append(entry)
            if not allow_error:
                blocked = self.phase == "session_update" and (code in ADMISSION_BLOCKERS
                    or (getattr(self.runner, "independent_preconditions", False)
                        and getattr(self.runner, "active_case", None) in SPECIALIZED_CASES and code in LOCAL_ROUTE_BLOCKERS))
                raise CheckError("server_error", blocked=blocked)
        if kind == "session.expired" or (kind == "session.closed" and not allow_session_closed):
            raise CheckError("unexpected_session_end")
        return event

    async def ready(self, *, session_config=None, expected_modalities=None, allow_tools=False, expected_tools=None):
        # Native's first update starts its session; it then projects created
        # AND updated. Do not wait for created before sending the initial
        # update, or treat created as the configuration acknowledgement.
        config = SESSION_CONFIG if session_config is None else session_config
        modes = ["text"] if expected_modalities is None else expected_modalities
        await self.send("session.update", session=config)
        while True:
            event = await self.receive()
            kind = event["type"]
            require(allow_tools or no_tool(event), "unexpected_tool")
            require(kind not in AUDIO_EVENTS and not kind.startswith("response."),
                    "response_before_ready")
            if kind not in ("session.created", "session.updated"):
                continue
            session = obj(event.get("session"))
            sid = ident(session.get("id"))
            require(sid is not None, "missing_session_id")
            if kind == "session.created":
                require(self.session_id is None, "duplicate_session_created")
                require(sid not in self.runner.sessions, "duplicate_session_id")
                self.session_id = sid
                self.runner.sessions.add(sid)
            else:
                require(self.session_id is not None and sid == self.session_id, "invalid_session_update_ack")
                require(session.get("type") == "realtime" and session.get("output_modalities") == modes,
                        "text_modality_unconfirmed" if modes == ["text"] else "audio_modality_unconfirmed", blocked=True)
                if "model" in session:
                    require(session["model"] == "cascade", "unexpected_model")
                if config.get("turn_detection") is None and "audio" not in config and "turn_detection" in session:
                    require(session["turn_detection"] is None, "manual_turn_unconfirmed", blocked=True)
                if "audio" in config:
                    audio = obj(session.get("audio"))
                    for direction, requested in config["audio"].items():
                        actual = obj(audio.get(direction))
                        if "format" in requested:
                            require(actual.get("format") == requested["format"], "audio_format_unconfirmed", blocked=True)
                        if "turn_detection" in requested:
                            validate_vad_readback(session, requested["turn_detection"], self.ev.checks)
                if "auto_response" in obj(session.get("extra_body")):
                    require(session["extra_body"]["auto_response"] is False,
                            "manual_turn_unconfirmed", blocked=True)
                if expected_tools is not None:
                    require(session.get("tools") == expected_tools, "tool_permission_unconfirmed", blocked=True)
                elif "tools" in session:
                    require(session["tools"] == [], "unexpected_session_tools", blocked=True)
                self.session_readback = session
                self.ev.ready_connections += 1
                self.phase = "ready"
                return

    async def graceful_close(self, *, aborting=False):
        # Native Cascade supports session resume: closing the WS alone may
        # keep a detached lease. The explicit close ACK is emitted after
        # cleanup has been attempted. It is not proof of successful teardown
        # if the server's cleanup failed, so don't retry admission blindly.
        self.phase = "session_close"
        self.ev.graceful_close_attempts += 1
        try:
            async with asyncio.timeout(min(5, self.runner.args.timeout)):
                await self.send("session.close")
                while True:
                    event = await self.receive(allow_error=aborting, allow_session_closed=True)
                    if event["type"] == "session.closed":
                        require(event.get("reason") == "client_close", "unexpected_session_end")
                        require(event.get("session_id", self.session_id) == self.session_id,
                                "foreign_session_close")
                        self.ev.graceful_close_acks += 1
                        return
                    safe = (event["type"] not in AUDIO_EVENTS and not event["type"].startswith("response.")
                            and no_tool(event))
                    if self.strict_cancel_tail and kind_is_assistant_item(event):
                        safe=False
                    if aborting and not safe:
                        # Preserve the original failure but record any late
                        # generation during cleanup, even with a close ACK.
                        self.ev.checks["cleanup_late_response_observed"] = True
                    elif not aborting:
                        require(safe, "late_response_event")
        except TimeoutError:
            raise CheckError("session_close_unconfirmed", blocked=True) from None

    async def observe_tail(self, duration=0.25, *, response=None, strict_items=False):
        # Finite observation window, not proof of infinite absence of late data.
        diagnostic_rows = 0
        try:
            async with asyncio.timeout(duration):
                while True:
                    event = await self.receive()
                    kind = event["type"]
                    require(no_tool(event), "unexpected_tool")
                    require(kind not in AUDIO_EVENTS and not kind.startswith("response."), "late_response_event")
                    if strict_items:
                        require(not kind_is_assistant_item(event), "late_response_event")
                    if kind == "console.performance.response":
                        diagnostic_rows += 1
                        trace = obj(event.get("trace"))
                        require(trace.get("status") == "completed" and ident(trace.get("id")), "invalid_diagnostic_trace")
                        # SDK rows need not expose browser-only raw response references;
                        # when present, they must agree with the serially observed reply.
                        rid = event.get("console_response_id")
                        require(rid is None or rid == response,"foreign_diagnostic_response")
        except TimeoutError:
            pass
        if self.diagnostics:
            require(diagnostic_rows == 1,"diagnostic_response_missing_or_duplicate")

    async def turn(self, prompt, expected, *, probe=None):
        # Reserve before sending even the input item: an incorrectly configured
        # app might auto-respond. No retries and no generation without Item ACK.
        self.phase = "input_ack"
        if probe is not None:
            self.strict_cancel_tail=True
        self.runner.budget.generation()
        item_id = "item_" + secrets.token_hex(12)
        await self.send("conversation.item.create",item={"id":item_id,"type":"message","role":"user",
                        "content":[{"type":"input_text","text":prompt}]})
        self.inputs.add(item_id)
        while True:
            event = await self.receive()
            kind = event["type"]
            require(no_tool(event),"unexpected_tool")
            require(not kind.startswith("response.") and kind not in AUDIO_EVENTS,"response_before_input_ack")
            if probe is not None:
                require(not kind_is_assistant_item(event),"late_response_event")
            item = obj(event.get("item"))
            if kind in ("conversation.item.added","conversation.item.done") and item.get("role") == "user":
                require(item.get("id") == item_id,"foreign_user_item")
                require(kind == "conversation.item.added","input_ack_out_of_order")
                break
        self.phase="response"
        self.runner.budget.response_create()
        sent=time.monotonic()
        await self.send("response.create")
        rid=assistant_item_id=started=first=final=None
        refs=False
        chunks=[]
        length=0
        final_snapshots=[]
        terminal_item_statuses=[]
        user_done=False
        assistant_added=output_added=part_added=part_done=output_done=assistant_done=False
        guarded_cancel_terminal=False
        while True:
            event=await self.receive()
            at=time.monotonic()
            kind=event["type"]
            require(no_tool(event),"unexpected_tool")
            require(kind not in AUDIO_EVENTS,"unexpected_audio")
            item=obj(event.get("item"))
            if not kind.startswith("response."):
                if kind in ("conversation.item.added","conversation.item.done") and item.get("role")=="user":
                    require(item.get("id")==item_id,"foreign_user_item")
                    require(kind=="conversation.item.done" and not user_done,"duplicate_user_item")
                    user_done=True
                if kind in ("conversation.item.added","conversation.item.done") and item.get("role")=="assistant":
                    require(rid is not None and ident(item.get("id")) and item["id"] not in self.inputs
                            and assistant_item_id in (None,item["id"]),"foreign_output_item_id")
                    assistant_item_id=item["id"]
                    value=message_text(item)
                    if kind=="conversation.item.added":
                        require(not assistant_added and not output_added and value is None,"assistant_item_out_of_order")
                        assistant_added=True
                    else:
                        # The actual Gateway SharedSession guard stops forwarding
                        # all response.output_* / response.content_part.* events
                        # once an explicitly targeted cancel is uploaded. It
                        # still forwards the correlated conversation.item.done
                        # and response.done snapshots. Only the cancelled test
                        # socket with a validated active text stream may use this
                        # projection; normal replies keep the full lifecycle.
                        guarded_cancel_terminal=(probe is not None and probe.cancel_requested
                            and not output_done and assistant_added and output_added and part_added
                            and first is not None)
                        require(assistant_added and (output_done or guarded_cancel_terminal)
                                and not assistant_done,"assistant_item_out_of_order")
                        if guarded_cancel_terminal:
                            require(item.get("role")=="assistant" and item.get("type")=="message"
                                    and item.get("status") in ("cancelled","completed"),
                                    "c03_invalid_guarded_terminal_item")
                        assistant_done=True
                        if probe is None:
                            require(value is not None and value.strip()==expected,"answer_mismatch")
                        else:
                            require(value is not None,"missing_output_content")
                            final_snapshots.append(value)
                            terminal_item_statuses.append(item.get("status"))
                continue
            found=response_id(event)
            if found is not None:
                require(found not in self.finished,"late_response_event")
            if kind=="response.created":
                require(rid is None and found is not None,"invalid_response_created")
                require(found not in self.runner.responses,"duplicate_response_id")
                response=obj(event.get("response"))
                require(response.get("status")=="in_progress","invalid_response_created")
                require(response.get("output_modalities")==["text"],"unexpected_response_modalities")
                rid=found
                self.runner.responses.add(rid)
                started=at
            else:
                require(rid is not None and found==rid,"response_out_of_order_or_foreign")
            if guarded_cancel_terminal:
                require(kind=="response.done","late_response_event")
            refs |= check_input_ref(event,item_id)
            ids=[value for value in (event.get("item_id"),item.get("id")) if value is not None]
            require(all(ident(value) for value in ids) and len(set(ids))<=1,"invalid_output_item_id")
            if ids:
                require(assistant_item_id in (None,ids[0]) and ids[0] not in self.inputs,"foreign_output_item_id")
                assistant_item_id=ids[0]
            if kind in ("response.output_item.added","response.output_item.done",
                        "response.content_part.added","response.content_part.done") or kind in TEXT_DELTAS|TEXT_DONE:
                require(assistant_item_id is not None and bool(ids),"missing_output_item_id")
                require(event.get("output_index",0)==0 and event.get("content_index",0)==0,"invalid_content_index")
            if kind=="response.output_item.added":
                require(assistant_added and not output_added,"output_item_out_of_order")
                require(item.get("type")=="message" and item.get("role")=="assistant","invalid_output_item")
                require(message_text(item) is None,"unexpected_output_content")
                output_added=True
            elif kind=="response.content_part.added":
                require(output_added and not part_added,"content_part_out_of_order")
                require(not part_text(obj(event.get("part")), lifecycle=True),"unexpected_output_content")
                part_added=True
            elif kind in TEXT_DELTAS:
                require(part_added and not part_done and final is None,"text_after_text_done" if final is not None else "content_part_out_of_order")
                delta=event.get("delta")
                require(isinstance(delta,str),"invalid_text_delta")
                length+=len(delta)
                require(length<=MAX_TEXT,"text_budget_exhausted")
                chunks.append(delta)
                if delta and first is None:
                    first=at
                if probe is not None and delta.strip():
                    probe.delta(rid,at)
                    observer = getattr(probe, "observe_text", None)
                    if observer is not None:
                        observer("".join(chunks))
            elif kind in TEXT_DONE:
                require(part_added and bool(chunks) and final is None and not part_done,"duplicate_text_done")
                value=event.get("text")
                require(isinstance(value,str) and len(value)<=MAX_TEXT,"invalid_text_done")
                final=value
            elif kind=="response.content_part.done":
                require(part_added and final is not None and not part_done,"content_part_out_of_order")
                value=part_text(obj(event.get("part")), lifecycle=True)
                final_snapshots.append(value)
                part_done=True
            elif kind=="response.output_item.done":
                require(output_added and part_done and not output_done,"output_item_out_of_order")
                value=message_text(item)
                require(value is not None,"missing_output_content")
                final_snapshots.append(value)
                if probe is not None:
                    terminal_item_statuses.append(item.get("status"))
                output_done=True
            elif kind=="response.listen":
                raise CheckError("unexpected_listen")
            elif kind=="response.done":
                result=obj(event.get("response"))
                raw_status=result.get("status")
                status=raw_status if isinstance(raw_status,str) and raw_status in TERMINAL_STATUSES else "other"
                self.finished.add(rid)
                visible=terminal_text(event)
                for output in result.get("output") or []:
                    output_id=obj(output).get("id")
                    if probe is not None:
                        terminal_item_statuses.append(obj(output).get("status"))
                    if output_id is not None:
                        require(ident(output_id) and output_id not in self.inputs
                                and assistant_item_id==output_id,"foreign_output_item_id")
                candidates=[v for v in ("".join(chunks) if chunks else None,final,visible) if v is not None]
                cancelled = status=="cancelled" and probe is not None and probe.cancel_requested
                streamed="".join(chunks)
                if cancelled:
                    details=obj(result.get("status_details"))
                    require(details.get("type")=="cancelled" and details.get("reason")=="client_cancelled",
                            "c03_wrong_cancel_reason")
                    require(terminal_item_statuses and all(v=="cancelled" for v in terminal_item_statuses),
                            "c03_conflicting_cancel_item_status")
                if guarded_cancel_terminal:
                    outputs=result.get("output")
                    # Item and response terminal snapshots are both mandatory.
                    # They can include text formed before cancellation but not
                    # forwarded after the Gateway guard closed. Require an
                    # extension of the observed stream, never a changed prefix,
                    # exact agreement among every received terminal snapshot
                    # and an expected prefix (or a full completed answer on a
                    # cancellation race). No normal/peer response can use this.
                    require(isinstance(outputs,list) and len(outputs)==1
                            and obj(outputs[0]).get("id")==assistant_item_id
                            and obj(outputs[0]).get("role")=="assistant"
                            and obj(outputs[0]).get("type")=="message"
                            and terminal_item_statuses and all(v==status for v in terminal_item_statuses)
                            and status in ("cancelled","completed"),
                            "c03_invalid_guarded_response_terminal")
                    matched=(isinstance(visible,str) and bool(streamed.strip()) and visible.startswith(streamed)
                             and bool(final_snapshots) and all(v==visible for v in final_snapshots)
                             and (final is None or final==streamed==visible)
                             and (expected.startswith(visible.lstrip()) if cancelled
                                  else visible.strip()==expected))
                elif cancelled:
                    # A full Native terminal chain must agree exactly.
                    matched=(bool(streamed.strip()) and expected.startswith(streamed.lstrip())
                             and all(v==streamed for v in candidates+final_snapshots))
                else:
                    matched=bool(candidates) and all(v.strip()==expected for v in candidates+final_snapshots)
                if probe is not None:
                    probe.terminal(status,at)
                self.ev.turns.append({"session_ref":self.runner.anonymous(self.session_id),
                    "response_ref":self.runner.anonymous(rid),"status":status,"expected_answer_matched":matched,
                    "user_item_ack_observed":True,"input_ref_observed":refs,
                    **({"gateway_guarded_cancel_terminal":guarded_cancel_terminal} if probe is not None else {}),
                    "first_text_client_ms":round((first-sent)*1000,2) if first is not None else None,
                    "response_done_client_ms":round((at-sent)*1000,2)})
                require(status=="completed" or cancelled,"response_not_completed")
                require(bool(chunks) and first is not None,"missing_streamed_text")
                require(assistant_added and output_added and part_added and assistant_done and visible is not None
                        and (guarded_cancel_terminal or (final is not None and part_done and output_done)),
                        "incomplete_response_lifecycle")
                require(matched,"answer_mismatch")
                self.phase="response_tail"
                await self.observe_tail(response=rid, strict_items=probe is not None)
                self.phase="ready"
                return started,at


def extension(name):
    import importlib
    return importlib.import_module(name if __name__ == "__main__" else "scripts." + name)


MAX_DECLARED_CAPACITY = 16


def budget_arg(value):
    return "auto" if value == "auto" else int(value)


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url")
    p.add_argument("--mode", choices=("staging", "live"))
    p.add_argument("--confirm-test-target", action="store_true",
                   help="I authorize requests to this dedicated test Gateway")
    p.add_argument("--suite", choices=tuple(SUITES), default="smoke")
    p.add_argument("--case", action="append", choices=tuple(CASES))
    p.add_argument("--profile", choices=("cascade-text",), default="cascade-text")
    p.add_argument("--voice-wav", type=Path)
    p.add_argument("--voice-expected-asr")
    p.add_argument("--interrupt-positive-wav", type=Path)
    p.add_argument("--interrupt-positive-expected-asr")
    p.add_argument("--interrupt-negative-wav", type=Path)
    p.add_argument("--interrupt-negative-expected-asr")
    p.add_argument("--parallel", type=int, default=2)
    p.add_argument("--expect-capacity", type=int, choices=range(1,MAX_DECLARED_CAPACITY+1))
    p.add_argument("--v04-fixture-confirmed", type=int, choices=(0,1), default=0)
    p.add_argument("--v04-fixture-port", type=int, default=18199)
    p.add_argument("--r01-fixture-confirmed", type=int, choices=(0,1), default=0)
    p.add_argument("--r01-fixture-port", type=int, default=18198)
    p.add_argument("--r01-fixture-host", default="127.0.0.1")
    p.add_argument("--timeout", type=float, default=30, help="per-case seconds")
    p.add_argument("--global-timeout", type=float, default=150)
    p.add_argument("--release-wait", type=float, default=2)
    p.add_argument("--max-turns", type=budget_arg, default=4)
    p.add_argument("--max-connections", type=budget_arg, default=12)
    p.add_argument("--report-dir", type=Path, default=Path("acceptance-results"))
    p.add_argument("--list", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    return p


def unified_all(args, cases):
    return args.suite == "all" and not args.case and tuple(cases) == SUITES["all"]


def prepare(args):
    import math
    require(type(args.parallel) is int and 2 <= args.parallel <= 8, "invalid_parallel", blocked=True)
    cases = tuple(args.case) if args.case else SUITES[args.suite]
    require(len(set(cases)) == len(cases), "duplicate_case", blocked=True)
    all_cases = unified_all(args, cases)
    require(args.suite not in ("judge", "judge-text", "judge-offline") or not args.case, "judge_suite_no_case_override", blocked=True)
    require(args.suite != "all" or all_cases, "unified_suite_no_case_override", blocked=True)
    if all_cases:
        require(args.mode == "staging" or (args.dry_run and not args.mode),
                "unified_staging_required", blocked=True)
    if "J04" in cases:
        require(args.mode=="staging" or (args.dry_run and not args.mode), "judge_staging_required",blocked=True)
    if "C03" in cases:
        require(args.mode=="staging" or (args.dry_run and not args.mode), "c03_staging_required",blocked=True)
    if "R01" in cases:
        require(args.mode=="staging" or (args.dry_run and not args.mode), "r01_staging_required",blocked=True)
    capacity_range=range(1,MAX_DECLARED_CAPACITY+1)
    require(args.expect_capacity is None or args.expect_capacity in capacity_range,
            "declared_capacity_out_of_range",blocked=True)
    if not all_cases:
        require("C02" not in cases or args.expect_capacity in capacity_range,
                "single_slot_precondition_required", blocked=True)
        if "C02" in cases:
            require(args.mode == "staging", "declared_capacity_staging_required", blocked=True)
        if "R02" in cases:
            require(cases == ("R02",) and args.expect_capacity in capacity_range and args.mode == "staging",
                    "single_slot_staging_required", blocked=True)
    if not all_cases and "R02" in cases:
        require(args.timeout >= extension("realtime_acceptance_recovery").MIN_RECOVERY_TIMEOUT
                and args.global_timeout >= args.timeout, "recovery_timeout_required", blocked=True)
    capacity = args.expect_capacity
    def case_connections(c):
        if c == "C01":
            return args.parallel
        if c in ("C02", "R02"):
            return (capacity + (2 if c == "C02" else 3)) if capacity is not None else 0
        return CASES[c][2] if c in CASES else 0
    planned_turns = sum(args.parallel if c == "C01" else CASES[c][1] if c in CASES else 0 for c in cases)
    planned_conn = sum(case_connections(c) for c in cases)
    for attr, planned in (("max_turns", planned_turns), ("max_connections", planned_conn)):
        if getattr(args, attr) == "auto":
            require(all_cases or cases == ("R01",) or args.suite in ("judge","judge-text"), "auto_budget_only_unified", blocked=True)
            setattr(args, attr, planned)
    for value, lo, hi in ((args.timeout, 1, 180), (args.global_timeout, 1, 600),
                          (args.release_wait, 0, 10), (args.max_turns, 0, 39 if all_cases else 32),
                          # All at N=16 and parallel8 needs 75 finite connections with R01 and J04.
                          (args.max_connections, 1, 75 if all_cases else 64)):
        require(isinstance(value,(int,float)) and math.isfinite(value) and lo <= value <= hi,
                "invalid_budget", blocked=True)
    if planned_turns > args.max_turns or planned_conn > args.max_connections:
        raise PlanOverBudget(args, cases, planned_turns, planned_conn)
    return cases, planned_turns, planned_conn


def independent_full(args, cases):
    # An explicitly selected aggregate (not an arbitrary --case list) has
    # mandatory auth and protocol checkpoints and safe independent blockers.
    return unified_all(args,cases) or (args.suite == "full" and not args.case and tuple(cases) == SUITES["full"])


def key_valid(key):
    return isinstance(key, str) and bool(KEY_PATTERN.fullmatch(key))


def full_case_preflight(runner, args, cases):
    """Resolve independent prerequisites before any network calls.

    Keep total planned budgets unchanged; no refund, automatic retries, or
    switching credentials in an attempt to turn a blocked case into a PASS.
    """
    blocked = {}
    voice = runner.voice_keys.get("voice")
    if voice is not None and not key_valid(voice):
        blocked.update({case: "invalid_voice_test_key" for case in ("P04", "V01", "V03", "V05")})
    streaming, batch = (runner.voice_keys.get(name) for name in ("streaming", "batch"))
    if not streaming or not batch or streaming == batch:
        blocked["V02"] = "voice_route_keys_required"
    elif not all(key_valid(key) for key in (streaming, batch)):
        blocked["V02"] = "invalid_voice_route_test_key"
    if runner.tool_key is not None and not key_valid(runner.tool_key):
        blocked["F01"] = "invalid_tool_test_key"
    if "J04" in cases and not key_valid(streaming):
        blocked["J04"] = "invalid_voice_route_test_key"
    fixture_cases = [case for case in ("V01", "V02", "V05") if case in cases and case not in blocked]
    if fixture_cases:
        try:
            # Fixture validation is shared by V01/V02, but V02 route keys
            # are checked separately above so a missing batch key cannot
            # suppress a valid V01. Cache the validated bounded file once.
            runner.voice_fixture = extension("realtime_acceptance_voice").preflight(
                args, runner.voice_keys, ("V01",), require)
        except CheckError as exc:
            if not exc.blocked:
                raise
            for case in fixture_cases:
                blocked[case] = exc.code
    return blocked


def local_precondition_block(result):
    """Only explicitly known independent BLOCKED cases may continue Full.

    All acquired sessions must have acknowledged close, except an explicit
    HTTP 401/403 on a distinct specialized credential (no WebSocket session
    was acquired). Never continue a real FAIL, capacity loss, timeout, or
    an uncertain cleanup. A P04 failure must have sent no audio or generation.
    """
    case, reason = result["id"], result["reason"]
    if result["status"] != "BLOCKED" or case not in SPECIALIZED_CASES:
        return False
    attempts = result["attempts"]
    opened = attempts["connections"]
    closed = attempts["graceful_close_acks"]
    if (attempts["graceful_close_attempts"] != closed or attempts["ready_connections"] > closed
            or result["checks"].get("cleanup_late_response_observed")):
        return False
    # A known readiness error does not excuse unsolicited/unfinished model
    # work observed while aborting. Every earlier input must have finished a
    # recorded response; never continue on late generation or cancellation.
    events = result["events"]
    completed = len(result["turns"])
    if (attempts["input_turns"] != completed or events.get("response.created",0) != completed
            or events.get("response.done",0) != completed
            or events.get("response.listen",0)):
        return False
    if completed == 0 and any(n for k,n in events.items() if k.startswith("response.")):
        return False
    errors = result.get("server_errors", [])
    if reason == "server_error":
        if any(e.get("code") not in LOCAL_ROUTE_BLOCKERS or e.get("phase") != "session_update" for e in errors):
            return False
    elif reason == "sdk_output_switch_rejected":
        if any(e.get("phase") not in ("voice_output_update",) for e in errors):
            return False
    elif errors:
        return False
    if case == "P04" and (attempts["input_turns"] or attempts["response_creates"] or
            result["wire_traffic"]["upstream"].get("input_audio_buffer.append", {}).get("count", 0)):
        return False
    if reason == "handshake_rejected":
        checks = result["checks"]
        return (checks.get("http_status") in (401, 403)
                and checks.get("admission_key_role") in ("voice", "streaming", "batch", "interrupt", "tool")
                and opened == closed + 1)
    if opened != closed or opened < 1:
        return False  # even an identified reason cannot excuse a possibly retained lease
    if reason == "server_error":
        return result.get("server_error") in LOCAL_ROUTE_BLOCKERS
    return reason in LOCAL_READBACK_BLOCKERS


def block_denied_route(runner, result, blocked):
    """Do not repeat authorization attempts using a confirmed rejected key."""
    if result["reason"] != "handshake_rejected":
        return
    role = result["checks"].get("admission_key_role")
    key = runner.tool_key if role == "tool" else runner.voice_keys.get(role)
    if not key or key == runner.key:
        return
    if key == runner.voice_keys.get("voice"):
        for case in ("P04", "V01", "V03", "V05"):
            blocked.setdefault(case, "specialized_key_rejected")
    if key in (runner.voice_keys.get("streaming"), runner.voice_keys.get("batch")):
        blocked.setdefault("V02", "specialized_key_rejected")
        if key == runner.voice_keys.get("streaming"):
            blocked.setdefault("J04", "specialized_key_rejected")
    if key == runner.voice_keys.get("interrupt"):
        blocked.setdefault("V04", "specialized_key_rejected")
    if key == runner.tool_key:
        blocked.setdefault("F01", "specialized_key_rejected")


def preflight_row(case, reason):
    return {"id": case, "name": CASES[case][0] if case in CASES else PENDING_LIVE_NAMES[case], "status": "BLOCKED", "reason": reason,
            "blocked_scope": "case", "wire_traffic": empty_wire_traffic(), "checks": {}, "turns": [],
            "attempts": {"connections":0,"input_turns":0,"response_creates":0,"ready_connections":0,
                         "graceful_close_attempts":0,"graceful_close_acks":0}}


def report_base(args, cases, planned_turns, planned_conn):
    return {
        "schema_version": VERSION,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "mode": args.mode, "profile": ("cascade-unified" if unified_all(args,cases) else
                   "cascade-semantic-interrupt" if "V04" in cases else
                   "cascade-speech" if cases == ("S01",) else
                   "cascade-mixed" if "V03" in cases or
                   (any(c in ("P04", "V01", "V02", "V05") for c in cases) and any(c in ("T01", "C01", "F01") for c in cases))
                   else "cascade-voice" if any(c in ("V01", "V02", "V05") for c in cases)
                   else "cascade-audio-control" if "P04" in cases else args.profile), "suite": args.suite,
        "selected_cases": list(cases), "planned_turns": planned_turns,
        "selected_offline_cases": list(extension("realtime_acceptance_judge_offline").GROUPS) if args.suite in ("all", "judge", "judge-offline") else [],
        "execution_policy": "unified_independent_preconditions" if unified_all(args,cases) else
                            "full_independent_preconditions" if independent_full(args,cases) else "fail_fast",
        "planned_audio_input_seconds_upper_bound": sum({"P04":1,"V01":13.5,"V02":27,"V04":27,"V05":27}.get(c,0) for c in cases),
        "planned_connections": planned_conn, "actual_turn_send_attempts": 0,
        "actual_response_create_attempts": 0, "actual_connection_attempts": 0, "max_turns": args.max_turns,
        "max_connections": args.max_connections, "parallel": args.parallel,
        "not_implemented": PENDING, "cases": [], "wire_protocol": "od-v2",
        "wire_traffic": empty_wire_traffic(),
        "wire_traffic_scope":"client_JSON_UTF8_payload_bytes_not_WS_TLS; upstream_send_attempts",
        "measurement_scope": "client_observed_not_gateway_latency",
        "target_mode_asserted_by_operator": True,
    }


async def execute(args, key, report, cases, *, voice_keys=None, tool_key=None):
    runner = Runner(args, key, voice_keys=voice_keys, tool_key=tool_key)
    independent = independent_full(args, cases)
    runner.independent_preconditions = independent
    blocked = {}
    try:
        if independent:
            blocked = full_case_preflight(runner, args, cases)
        elif any(case in ("V01", "V02", "V03", "V05") for case in cases):
            runner.voice_fixture = extension("realtime_acceptance_voice").preflight(args, runner.voice_keys, cases, require)
        all_cases = unified_all(args,cases)
        if all_cases:
            n=args.expect_capacity
            if n is None:
                blocked.update(C02="declared_capacity_required",R02="declared_capacity_required")
            elif n < args.parallel:
                blocked["C01"]="declared_capacity_below_parallel"
            if n is not None and n < 2:
                blocked["C03"]="declared_capacity_below_two"
            if (args.timeout < extension("realtime_acceptance_recovery").MIN_RECOVERY_TIMEOUT
                    or args.global_timeout < args.timeout):
                blocked["R02"]="recovery_timeout_required"
        if "R01" in cases:
            try:
                runner.r01_config = extension("realtime_acceptance_r01").preflight(
                    mode=args.mode, confirmed=args.r01_fixture_confirmed,
                    api_key=runner.voice_keys.get("fault"),
                    reserved_keys=tuple(runner.voice_keys.get(k) for k in ("voice","streaming","interrupt")) + (runner.key, runner.voice_keys.get("_base_reserved")),
                    token=runner.voice_keys.get("_r01_token"), port=args.r01_fixture_port, host=args.r01_fixture_host, require=require)
                if all_cases and args.expect_capacity is not None and args.expect_capacity < 2:
                    blocked["R01"]="declared_capacity_below_two"
            except CheckError as exc:
                if not all_cases or not exc.blocked:
                    raise
                blocked["R01"]=exc.code
        if "V04" in cases:
            try:
                if all_cases:
                    runner.fixture_config = extension("realtime_acceptance_fixture").preflight(
                        mode=args.mode, confirmed=args.v04_fixture_confirmed,
                        api_key=runner.voice_keys.get("interrupt"),
                        reserved_keys=(runner.key,runner.voice_keys.get("voice"),runner.voice_keys.get("streaming")),
                        token=runner.voice_keys.get("_fixture_token"),port=args.v04_fixture_port,require=require)
                selected = ({"streaming":runner.voice_keys.get("interrupt")} if all_cases else runner.voice_keys)
                runner.interrupt_fixtures = extension("realtime_acceptance_interrupt").preflight(
                    args, selected, require)
                report["interrupt_fixtures"] = {
                    role: {"pcm_sha256": hashlib.sha256(fixture.pcm).hexdigest(),
                           "samples": len(fixture.pcm)//2, "sample_rate_hz":16000}
                    for role, fixture in (("positive", runner.interrupt_fixtures.positive),
                                          ("negative", runner.interrupt_fixtures.negative))}
            except CheckError as exc:
                if not all_cases or not exc.blocked:
                    raise
                blocked["V04"]=exc.code
        if runner.voice_fixture is not None:
            report["voice_fixture"] = {"pcm_sha256": hashlib.sha256(runner.voice_fixture.pcm).hexdigest(),
                                       "samples": len(runner.voice_fixture.pcm)//2, "sample_rate_hz":16000}
    except CheckError as exc:
        report.update(status="BLOCKED", reason=exc.code)
        report["cases"] = [{"id": case, "status":"BLOCKED", "reason":exc.code} for case in cases]
        return 2
    reason = None
    try:
        async with asyncio.timeout(args.global_timeout):
            if unified_all(args,cases):
                report["offline_cases"] = [await extension("realtime_acceptance_aggregate").run_r01_offline()]
            if args.suite in ("all", "judge"):
                report.setdefault("offline_cases", []).extend(await extension("realtime_acceptance_judge_offline").run_judges())
            for case_id in cases:
                if case_id in blocked:
                    report["cases"].append(preflight_row(case_id, blocked[case_id]))
                    continue
                result = await runner.case(case_id)
                report["cases"].append(result)
                merge_wire(report["wire_traffic"],result["wire_traffic"])
                if result["status"] == "PASS":
                    continue
                if independent and (local_precondition_block(result) or
                        (unified_all(args,cases) and case_id == "C03"
                         and extension("realtime_acceptance_cancel").safe_independent_block(result)) or
                        (unified_all(args,cases) and case_id in ("V04","R01") and result["status"] == "BLOCKED"
                         and result["attempts"]["connections"] == 0
                         and result["attempts"]["input_turns"] == 0)):
                    result["blocked_scope"] = "case"
                    block_denied_route(runner,result,blocked)
                    continue
                # Any genuine failure, auth/transport/global budget error or
                # unsafe/uncertain lease closure still stops the entire run.
                # In particular P01 and P03 are mandatory global checkpoints.
                if independent:
                    result["blocked_scope"] = "global"
                reason = "prior_case_not_passed"
                break
    except TimeoutError:
        reason = "global_timeout"
    finally:
        report["actual_turn_send_attempts"] = runner.budget.turns
        report["actual_response_create_attempts"] = runner.budget.response_creates
        report["actual_connection_attempts"] = runner.budget.connections
    if reason:
        completed = {r["id"] for r in report["cases"]}
        report["cases"].extend(preflight_row(case_id,blocked[case_id]) if unified_all(args,cases) and case_id in blocked
                               else {"id": case_id, "status": "BLOCKED", "reason": reason,
                                     **({"blocked_scope":"global"} if independent else {})}
                               for case_id in cases if case_id not in completed)
    states = {r["status"] for r in report["cases"]}
    if unified_all(args,cases):
        online=[r for r in report["cases"] if r["id"] in CASES]
        online_states={r["status"] for r in online}
        report["implemented_online_status"] = ("FAIL" if "FAIL" in online_states else
                                                "BLOCKED" if "BLOCKED" in online_states else "PASS")
        report["implemented_online_passed"] = sum(r["status"]=="PASS" for r in online)
        report["implemented_online_total"] = sum(c in CASES for c in cases)
        report["unverified_live_cases"] = list(PENDING_LIVE_NAMES)
        report["real_supplier_fault_verified"] = False
    states.update(r["status"] for r in report.get("offline_cases",[]))
    report["status"] = "FAIL" if "FAIL" in states else "BLOCKED" if "BLOCKED" in states else "PASS"
    if independent:
        report["execution_stop_reason"] = reason
        if report["status"] != "PASS":
            report["reason"] = reason or "independent_cases_blocked"
    return 1 if report["status"] == "FAIL" else 2 if report["status"] == "BLOCKED" else 0


def write_report(directory, report):
    # Unique report subdirectory: never overwrite an existing report or
    # follow a report.json symlink. mkdtemp creates a mode-0700 directory.
    directory.mkdir(parents=True, exist_ok=True)
    out = Path(tempfile.mkdtemp(prefix="run-", dir=directory)) / "report.json"
    with out.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    return out


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    config = None
    cfg = extension("realtime_test_config")
    if not argv:
        if __name__ == "__main__":
            from realtime_test_config import TestConfigError, load_config, safe_parse
        else:
            from scripts.realtime_test_config import TestConfigError, load_config, safe_parse
        try:
            config = load_config("acceptance")
            args = safe_parse(parser().parse_args, config.argv)
            validate_url(args.url)
        except (TestConfigError, CheckError) as exc:
            print(json.dumps({"schema_version": VERSION, "status": "BLOCKED", "reason": exc.code}))
            return 2
    else:
        args = parser().parse_args(argv)
    if args.list:
        print(json.dumps({"available_cases": CASES, "suites": SUITES, "not_implemented": PENDING,
                          "offline_judges": list(extension("realtime_acceptance_judge_offline").GROUPS)},
                         ensure_ascii=False, indent=2))
        return 0
    try:
        cases, turns, connections = prepare(args)
        report = report_base(args, cases, turns, connections)
    except CheckError as exc:
        report = {"schema_version": VERSION, "status": "BLOCKED", "reason": exc.code,
                  "actual_turn_send_attempts": 0, "actual_response_create_attempts": 0,
                  "actual_connection_attempts": 0, "cases": []}
        if isinstance(exc, PlanOverBudget):
            report.update(exc.summary)
        if not args.dry_run:
            try:
                path = write_report(args.report_dir, report)
            except OSError:
                path = None
            print(json.dumps({**report, "report": str(path) if path else None}))
        else:
            print(json.dumps(report))
        return 2
    if args.dry_run:
        report.update(status="PLANNED", actual_turn_send_attempts=0, actual_connection_attempts=0)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    if args.suite == "judge-offline":
        report["offline_cases"] = asyncio.run(extension("realtime_acceptance_judge_offline").run_judges())
        states = {r["status"] for r in report["offline_cases"]}
        report["status"] = "FAIL" if "FAIL" in states else "BLOCKED" if "BLOCKED" in states else "PASS"
        for row in report["offline_cases"]:
            print(f'{row["id"]}(offline) {row["status"]} {row["reason"]}')
        try:
            path = write_report(args.report_dir, report)
        except OSError:
            print(json.dumps({"schema_version":VERSION,"status":"BLOCKED","reason":"report_write_failed"}))
            return 2
        print(json.dumps({"status":report["status"], "report":str(path)}))
        return 1 if report["status"]=="FAIL" else 2 if report["status"]=="BLOCKED" else 0
    try:
        require(args.mode and args.confirm_test_target, "explicit_test_target_confirmation_required", blocked=True)
        require(args.url, "missing_target", blocked=True)
        validate_url(args.url)
        source = config.keys if config is not None else os.environ
        names = cfg.acceptance_key_names(cases)
        cfg.check_legacy_keys(source, names)
        key = source.get(KEY_ENV, "")
        if KEY_ENV in names:
            require(key_valid(key), "missing_or_invalid_test_key", blocked=True)
        else:
            key = ""  # Voice-only suites never use the base App.
        from websockets.asyncio.client import connect as _  # fail early without key disclosure
        from websockets import __version__
        require(__version__.split(".")[0] == "16", "unsupported_websockets_version", blocked=True)
        local = source.get("OD_PERF_LOCAL_KEY", "")
        api = source.get("OD_PERF_API_KEY", "")
        voice_keys = {}
        if cfg.KEYS[1] in names:
            voice_keys.update(voice=local, batch=local)
        if cfg.KEYS[2] in names:
            voice_keys["streaming"] = api
        if unified_all(args,cases):
            voice_keys["interrupt"] = source.get(cfg.INTERRUPT_KEY,"")
            voice_keys["_fixture_token"] = source.get(cfg.V04_FIXTURE_TOKEN,"")
        if "R01" in cases:
            voice_keys["fault"] = source.get(cfg.FAULT_KEY,"")
            voice_keys["_r01_token"] = source.get(cfg.R01_FIXTURE_TOKEN,"")
            # Include all known reserved roles even in the dedicated suite.
            voice_keys.setdefault("voice",source.get(cfg.KEYS[1],""))
            voice_keys.setdefault("streaming",source.get(cfg.KEYS[2],""))
            voice_keys.setdefault("interrupt",source.get(cfg.INTERRUPT_KEY,""))
            voice_keys["_base_reserved"] = source.get(cfg.KEYS[0],"")
        # No fallback to the base App when a selected voice App is missing.
        # Full's independent preflight treats blank credentials as blocked.
        if not independent_full(args,cases):
            if cfg.KEYS[1] in names:
                require(key_valid(local), "missing_or_invalid_local_test_key", blocked=True)
            if cfg.KEYS[2] in names:
                require(key_valid(api) and ("V02" not in cases or local != api),
                        "voice_route_keys_required", blocked=True)
        tool_key = None  # Client Function Calling uses the base App.
        code = asyncio.run(execute(args, key, report, cases, voice_keys=voice_keys, tool_key=tool_key))
    except CheckError as exc:
        report.update(status="BLOCKED", reason=exc.code)
        code = 2
    except cfg.TestConfigError as exc:
        report.update(status="BLOCKED", reason=exc.code)
        code = 2
    except ImportError:
        report.update(status="BLOCKED", reason="missing_websockets")
        code = 2
    except KeyboardInterrupt:
        report.update(status="BLOCKED", reason="interrupted")
        code = 2
    except Exception:
        report.update(status="FAIL", reason="runner_error")
        code = 1
    try:
        path = write_report(args.report_dir, report)
    except OSError:
        print(json.dumps({"schema_version": VERSION, "status": "BLOCKED", "reason": "report_write_failed"}))
        return 2 if code == 0 else code
    # Not even user-supplied target/credentials/transcripts are logged.
    for row in report["cases"]:
        print(row["id"], row["status"], row["reason"])
    for row in report.get("offline_cases",[]):
        print(row["id"]+"(offline)",row["status"],row["reason"])
    print(json.dumps({"status": report["status"], "report": str(path),
                      "reason": report.get("reason")}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
