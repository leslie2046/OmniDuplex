#!/usr/bin/env python3
"""Independent, bounded Gateway black-box acceptance (no judge model).

No arguments: load the repository-root .env.test (safe dry-run by default).
Explicit --list / --dry-run do not read the file. Live/staging runs require
explicit test-target confirmation; secrets aren't command-line arguments.
"""
from __future__ import annotations

import argparse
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
from urllib.parse import parse_qsl, urlsplit

VERSION = 1
KEY_ENV = "OD_REALTIME_TEST_API_KEY"
MAX_MESSAGE = 4 << 20
MAX_EVENTS = 4096
MAX_TEXT = 16384
KEY_PATTERN = re.compile(r"od_sk_[A-Za-z0-9_-]{4,512}\Z")
TEXT_DELTAS = {"response.output_text.delta", "response.text.delta"}
AUDIO_DELTAS = {"response.output_audio.delta", "response.audio.delta"}
AUDIO_DONE = {"response.output_audio.done", "response.audio.done"}
TRANSCRIPT_DELTAS = {"response.output_audio_transcript.delta", "response.audio_transcript.delta"}
TRANSCRIPT_DONE = {"response.output_audio_transcript.done", "response.audio_transcript.done"}
TEXT_DONE = {"response.output_text.done", "response.text.done"}
AUDIO_EVENTS = AUDIO_DELTAS | AUDIO_DONE | TRANSCRIPT_DELTAS | TRANSCRIPT_DONE
SAFE_TYPES = TEXT_DELTAS | AUDIO_EVENTS | {
    "session.created", "session.updated", "session.closed", "session.expired",
    "conversation.item.created", "conversation.item.added", "conversation.item.done",
    "response.created", "response.done", "response.listen",
    "response.text.done", "response.output_text.done", "response.output_item.added",
    "response.output_item.done", "response.content_part.added", "response.content_part.done",
    "response.function_call_arguments.delta", "response.function_call_arguments.done",
    "console.performance.response", "console.performance.first_packet",
    "console.performance.ignored", "console.mcp.started", "console.mcp.completed",
    "rate_limits.updated", "response.speak", "error", "output_audio_buffer.cleared",
}
SAFE_ERRORS = {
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
TERMINAL_STATUSES = {"completed", "cancelled", "failed", "incomplete"}
SESSION_CONFIG = {
    "model": "cascade", "modalities": ["text"], "turn_detection": None,
    "extra_body": {"auto_response": False}, "tools": [],
}
CASES = {
    "P01": ("auth_admission", 0, 3),
    "P02": ("unsupported_event_and_reconnect", 0, 2),
    "T01": ("arithmetic_and_history", 2, 1),
    "C01": ("concurrent_distinct_answers", 2, 2),
    "C02": ("single_slot_rejection_release", 0, 3),
}
SUITES = {
    "protocol": ("P01", "P02"),
    "smoke": ("P01", "T01", "C01", "P02"),
    "concurrency": ("C01",),
    "capacity": ("C02",),
}
PENDING = {
    "C03": "active generation cancellation and peer survival",
    "V01": "fixed voice fixture / ASR / PCM output",
    "V02": "streaming versus batch ASR",
    "V03": "live modality switching and semantic interruption",
    "F01": "client Function calling and continuation",
    "R01": "provider fault injection and recovery",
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


def no_tool(event):
    kind = event["type"]
    if kind.startswith("response.function_call_arguments.") or kind.startswith("console.mcp."):
        return False
    if obj(event.get("item")).get("type") in ("function_call", "function_call_output"):
        return False
    outputs = obj(event.get("response")).get("output", [])
    return not (isinstance(outputs, list) and any(obj(value).get("type") == "function_call" for value in outputs))


def part_text(part, *, transcript_allowed=False):
    require(isinstance(part, dict), "invalid_output_part")
    kind = part.get("type")
    if kind in ("output_audio", "audio"):
        # The pinned Native projector can place text-only output in an
        # output_audio transcript wrapper despite a confirmed text-only
        # response. Never accept a media payload or playback evidence.
        require(transcript_allowed, "unexpected_audio")
        require(set(part) <= {"type", "transcript", "audio_duration_ms", "audio_text_marks"}
                and part.get("audio_duration_ms") in (None, 0)
                and not part.get("audio_text_marks"), "unexpected_audio")
        value = part.get("transcript")
    elif kind in ("text", "output_text"):
        value = part.get("text")
    else:
        raise CheckError("unexpected_content_part")
    require(isinstance(value, str) and len(value) <= MAX_TEXT, "invalid_text")
    return value


def message_text(item, *, transcript_allowed=False):
    require(isinstance(item, dict), "invalid_output_item")
    if item.get("type") != "message":
        return None
    content = item.get("content", [])
    require(isinstance(content, list), "invalid_output_content")
    text = [part_text(part, transcript_allowed=transcript_allowed) for part in content]
    value = "".join(text) if text else None
    require(value is None or len(value) <= MAX_TEXT, "text_budget_exhausted")
    return value


def terminal_text(event, *, transcript_allowed=False):
    # Public response.done may carry a complete message as well as deltas.
    outputs = obj(event.get("response")).get("output")
    if outputs is None:
        return None
    require(isinstance(outputs, list), "invalid_response_output")
    parts = [value for item in outputs if (value := message_text(item, transcript_allowed=transcript_allowed)) is not None]
    value = "".join(parts) if parts else None
    require(value is None or len(value) <= MAX_TEXT, "text_budget_exhausted")
    return value


@dataclass
class Evidence:
    events: Counter = field(default_factory=Counter)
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
    def __init__(self, args, key):
        self.args = args
        self.key = key
        self.budget = Budget(args.max_turns, args.max_connections)
        self.salt = secrets.token_bytes(32)
        self.sessions = set()
        self.responses = set()

    def anonymous(self, value):
        return hashlib.sha256(self.salt + value.encode()).hexdigest()[:16]

    @asynccontextmanager
    async def open(self, key):
        from websockets.asyncio.client import connect

        class NoRedirect(connect):
            def process_redirect(self, exc):
                return exc

        self.budget.connection()
        headers = {"Authorization": "Bearer " + key} if key else {}
        async with NoRedirect(self.args.url, additional_headers=headers, proxy=None,
                              open_timeout=min(10, self.args.timeout), close_timeout=2,
                              max_size=MAX_MESSAGE, max_queue=16, compression=None) as ws:
            yield ws

    @asynccontextmanager
    async def session(self, ev):
        async with self.open(self.key) as ws:
            session = Session(self, ws, ev)
            try:
                await session.ready()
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
                        event = decode_event(await asyncio.wait_for(ws.recv(), 3))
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

    async def arithmetic_and_history(self, ev):
        marker = "OD" + secrets.token_hex(6).upper()
        async with self.session(ev) as s:
            await s.turn(
                f"请记住校验码 {marker}，本轮只回答 17+25 的十进制数值，不要添加任何其他字符。",
                "42",
            )
            await s.turn("请只输出我上一条消息中的完整校验码，不要添加其他字符。", marker)
            ev.checks["arithmetic"] = True
            ev.checks["same_session_history"] = True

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

    async def single_slot_rejection_release(self, ev):
        require(self.args.expect_capacity == 1, "single_slot_precondition_required", blocked=True)
        async with self.session(ev):
            async with self.open(self.key) as challenger:
                # Admission can reject immediately after upgrade. On an
                # incorrectly configured two-slot target, normal init will
                # yield session.created instead of stalling awaiting input.
                from websockets.exceptions import ConnectionClosed
                try:
                    await challenger.send(json.dumps({"type": "session.update", "session": SESSION_CONFIG}))
                except ConnectionClosed:
                    pass  # queued capacity error is still consumed below
                event = decode_event(await challenger.recv())
                require(event["type"] == "error" and error_code(event) == "capacity_exhausted",
                        "expected_capacity_rejection")
                await challenger.wait_closed()
                require(challenger.close_code == 1013, "unexpected_capacity_close")
                ev.checks["capacity_rejected"] = True
        await asyncio.sleep(self.args.release_wait)
        async with self.session(ev):
            ev.checks["slot_readmitted"] = True

    async def case(self, case_id):
        from websockets.exceptions import InvalidStatus, ConnectionClosed, WebSocketException
        ev = Evidence()
        before = (self.budget.connections, self.budget.turns, self.budget.response_creates)
        name = CASES[case_id][0]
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
        return {
            "id": case_id, "name": name, "status": status, "reason": reason,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 2),
            "events": dict(ev.events), "checks": ev.checks, "turns": ev.turns,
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
    def __init__(self, runner, ws, ev):
        self.runner, self.ws, self.ev = runner, ws, ev
        self.session_id = None
        self.finished = set()
        self.inputs = set()
        self.events = 0
        self.phase = "session_update"
        self.policy_closed = False

    async def send(self, kind, **fields):
        await self.ws.send(json.dumps({"type": kind, "event_id": secrets.token_hex(12), **fields},
                                      ensure_ascii=False, allow_nan=False))

    async def receive(self, *, allow_error=False, allow_session_closed=False):
        event = decode_event(await self.ws.recv())
        self.events += 1
        require(self.events <= MAX_EVENTS, "event_budget_exhausted")
        kind = event["type"]
        self.ev.events[kind if kind in SAFE_TYPES else "other"] += 1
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
                blocked = self.phase == "session_update" and code in ADMISSION_BLOCKERS
                raise CheckError("server_error", blocked=blocked)
        if kind == "session.expired" or (kind == "session.closed" and not allow_session_closed):
            raise CheckError("unexpected_session_end")
        return event

    async def ready(self):
        # Native's first update starts its session; it then projects created
        # AND updated. Do not wait for created before sending the initial
        # update, or treat created as the configuration acknowledgement.
        await self.send("session.update", session=SESSION_CONFIG)
        while True:
            event = await self.receive()
            kind = event["type"]
            require(no_tool(event), "unexpected_tool")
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
                require(session.get("modalities") == ["text"], "text_modality_unconfirmed", blocked=True)
                if "model" in session:
                    require(session["model"] == "cascade", "unexpected_model")
                if "turn_detection" in session:
                    require(session["turn_detection"] is None, "manual_turn_unconfirmed", blocked=True)
                if "auto_response" in obj(session.get("extra_body")):
                    require(session["extra_body"]["auto_response"] is False,
                            "manual_turn_unconfirmed", blocked=True)
                if "tools" in session:
                    require(session["tools"] == [], "unexpected_session_tools", blocked=True)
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
                    if not aborting:
                        require(event["type"] not in AUDIO_EVENTS and not event["type"].startswith("response.")
                                and no_tool(event), "late_response_event")
        except TimeoutError:
            raise CheckError("session_close_unconfirmed", blocked=True) from None

    async def observe_tail(self, duration=0.25):
        # Finite observation window, not proof of infinite absence of late data.
        try:
            async with asyncio.timeout(duration):
                while True:
                    event = await self.receive()
                    require(no_tool(event), "unexpected_tool")
                    require(event["type"] not in AUDIO_EVENTS
                            and not event["type"].startswith("response."), "late_response_event")
        except TimeoutError:
            return

    async def turn(self, prompt, expected):
        # Reserve before sending even the input item: an incorrectly configured
        # app might auto-respond to an input. No automatic retries.
        self.phase = "input_ack"
        self.runner.budget.generation()
        item_id = "item_" + secrets.token_hex(12)
        await self.send("conversation.item.create", item={
            "id": item_id, "type": "message", "role": "user",
            "content": [{"type": "input_text", "text": prompt}],
        })
        self.inputs.add(item_id)
        # The pinned Gateway/Native public contract acknowledges user items.
        # Wait for the explicit input ACK before requesting generation. This
        # prevents racing an unintended auto-response on a misconfigured App.
        while True:
            event = await self.receive()
            kind = event["type"]
            require(no_tool(event), "unexpected_tool")
            require(not kind.startswith("response.") and kind not in AUDIO_EVENTS,
                    "response_before_input_ack")
            item = obj(event.get("item"))
            if kind in ("conversation.item.added", "conversation.item.created", "conversation.item.done") and item.get("role") == "user":
                require(item.get("id") == item_id, "foreign_user_item")
                if kind == "conversation.item.created":
                    break
        self.phase = "response"
        self.runner.budget.response_create()
        sent = time.monotonic()
        await self.send("response.create")
        rid = None
        assistant_item_id = None
        started = None
        first = None
        refs = False
        chunks = []
        length = 0
        final = None
        final_snapshots = []
        channel = None
        response_text_confirmed = False
        audio_done = False
        while True:
            event = await self.receive()
            at = time.monotonic()
            kind = event["type"]
            require(no_tool(event), "unexpected_tool")
            require(kind not in AUDIO_DELTAS, "unexpected_audio")
            if not kind.startswith("response."):
                item = obj(event.get("item"))
                if kind in ("conversation.item.added", "conversation.item.created", "conversation.item.done") and item.get("role") == "user":
                    require(item.get("id") == item_id, "foreign_user_item")
                if kind in ("conversation.item.added", "conversation.item.created", "conversation.item.done") and item.get("role") == "assistant":
                    value = message_text(item, transcript_allowed=channel == "transcript")
                    if value is not None:
                        require(kind == "conversation.item.done" and value.strip() == expected,
                                "answer_mismatch")
                continue
            found = response_id(event)
            if found is not None:
                require(found not in self.finished, "late_response_event")
            if kind == "response.created":
                require(rid is None and found is not None, "invalid_response_created")
                require(found not in self.runner.responses, "duplicate_response_id")
                response = obj(event.get("response"))
                if "status" in response:
                    require(response["status"] == "in_progress", "invalid_response_created")
                if "modalities" in response:
                    require(response["modalities"] == ["text"], "unexpected_response_modalities")
                    response_text_confirmed = True
                rid = found
                self.runner.responses.add(rid)
                started = at
            else:
                require(rid is not None and found == rid, "response_out_of_order_or_foreign")
            refs |= check_input_ref(event, item_id)
            item = obj(event.get("item"))
            ids = [value for value in (event.get("item_id"), item.get("id")) if value is not None]
            require(all(ident(value) for value in ids) and len(set(ids)) <= 1, "invalid_output_item_id")
            if ids:
                require(assistant_item_id in (None, ids[0]) and ids[0] not in self.inputs,
                        "foreign_output_item_id")
                assistant_item_id = ids[0]
            if kind in ("response.content_part.added", "response.content_part.done"):
                part = obj(event.get("part"))
                value = part_text(part, transcript_allowed=channel == "transcript")
                if kind == "response.content_part.done":
                    final_snapshots.append(value)
            if kind in ("response.output_item.added", "response.output_item.done"):
                value = message_text(item, transcript_allowed=channel == "transcript")
                if value is not None and kind == "response.output_item.done":
                    final_snapshots.append(value)
            require(len(final_snapshots) <= 2, "duplicate_final_snapshot")
            if kind in TEXT_DELTAS | TRANSCRIPT_DELTAS:
                incoming = "transcript" if kind in TRANSCRIPT_DELTAS else "text"
                if incoming == "transcript":
                    require(response_text_confirmed, "unexpected_response_modalities")
                    require(not event.get("audio"), "unexpected_audio")
                require(channel in (None, incoming), "mixed_text_channels")
                channel = incoming
                require(final is None and not audio_done, "text_after_text_done")
                delta = event.get("delta")
                require(isinstance(delta, str), "invalid_text_delta")
                length += len(delta)
                require(length <= MAX_TEXT, "text_budget_exhausted")
                chunks.append(delta)
                if delta and first is None:
                    first = at
            elif kind in AUDIO_DONE:
                # A transcript-only Native projection emits the empty media
                # terminal marker even though no audio delta was emitted.
                require(channel == "transcript" and not audio_done
                        and not event.get("audio") and not event.get("delta"),
                        "unexpected_audio")
                audio_done = True
            elif kind in TEXT_DONE | TRANSCRIPT_DONE:
                incoming = "transcript" if kind in TRANSCRIPT_DONE else "text"
                require(channel == incoming, "mixed_text_channels")
                if incoming == "transcript":
                    require(not event.get("audio"), "unexpected_audio")
                value = event.get("transcript" if incoming == "transcript" else "text")
                require(isinstance(value, str) and len(value) <= MAX_TEXT, "invalid_text_done")
                require(final is None, "duplicate_text_done")
                final = value
            elif kind == "response.listen":
                raise CheckError("unexpected_listen")
            elif kind == "response.done":
                result = obj(event.get("response"))
                raw_status = result.get("status")
                status = raw_status if isinstance(raw_status, str) and raw_status in TERMINAL_STATUSES else "other"
                self.finished.add(rid)
                streamed = "".join(chunks)
                visible = terminal_text(event, transcript_allowed=channel == "transcript")
                for output in result.get("output") or []:
                    output_id = obj(output).get("id")
                    if output_id is not None:
                        require(ident(output_id) and output_id not in self.inputs
                                and assistant_item_id in (None, output_id), "foreign_output_item_id")
                candidates = [v for v in (streamed if chunks else None, final, visible) if v is not None]
                matched = bool(candidates) and all(v.strip() == expected for v in candidates + final_snapshots)
                self.ev.turns.append({
                    "session_ref": self.runner.anonymous(self.session_id),
                    "response_ref": self.runner.anonymous(rid),
                    "status": status, "expected_answer_matched": matched,
                    "user_item_ack_observed": True, "input_ref_observed": refs,
                    "first_text_client_ms": round((first - sent)*1000, 2) if first is not None else None,
                    "response_done_client_ms": round((at - sent)*1000, 2),
                })
                require(status == "completed", "response_not_completed")
                require(bool(chunks) and first is not None, "missing_streamed_text")
                if channel == "transcript":
                    require(audio_done and final is not None, "missing_transcript_terminal")
                require(matched, "answer_mismatch")
                self.phase = "response_tail"
                await self.observe_tail()
                self.phase = "ready"
                return started, at


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--url")
    p.add_argument("--mode", choices=("staging", "live"))
    p.add_argument("--confirm-test-target", action="store_true",
                   help="I authorize requests to this dedicated test Gateway")
    p.add_argument("--suite", choices=tuple(SUITES), default="smoke")
    p.add_argument("--case", action="append", choices=tuple(CASES))
    p.add_argument("--profile", choices=("cascade-text",), default="cascade-text")
    p.add_argument("--parallel", type=int, default=2)
    p.add_argument("--expect-capacity", type=int, choices=(1,))
    p.add_argument("--timeout", type=float, default=30, help="per-case seconds")
    p.add_argument("--global-timeout", type=float, default=150)
    p.add_argument("--release-wait", type=float, default=2)
    p.add_argument("--max-turns", type=int, default=4)
    p.add_argument("--max-connections", type=int, default=12)
    p.add_argument("--report-dir", type=Path, default=Path("acceptance-results"))
    p.add_argument("--list", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    return p


def prepare(args):
    import math
    require(type(args.parallel) is int and 2 <= args.parallel <= 8, "invalid_parallel", blocked=True)
    for value, lo, hi in ((args.timeout, 1, 180), (args.global_timeout, 1, 600),
                          (args.release_wait, 0, 10), (args.max_turns, 0, 32),
                          (args.max_connections, 1, 64)):
        require(math.isfinite(value) and lo <= value <= hi, "invalid_budget", blocked=True)
    cases = tuple(args.case) if args.case else SUITES[args.suite]
    require(len(set(cases)) == len(cases), "duplicate_case", blocked=True)
    require("C02" not in cases or args.expect_capacity == 1, "single_slot_precondition_required", blocked=True)
    planned_turns = sum(args.parallel if c == "C01" else CASES[c][1] for c in cases)
    planned_conn = sum(args.parallel if c == "C01" else CASES[c][2] for c in cases)
    if planned_turns > args.max_turns or planned_conn > args.max_connections:
        raise PlanOverBudget(args, cases, planned_turns, planned_conn)
    return cases, planned_turns, planned_conn


def report_base(args, cases, planned_turns, planned_conn):
    return {
        "schema_version": VERSION,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "runner_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "mode": args.mode, "profile": args.profile, "suite": args.suite,
        "selected_cases": list(cases), "planned_turns": planned_turns,
        "planned_connections": planned_conn, "actual_turn_send_attempts": 0,
        "actual_response_create_attempts": 0, "actual_connection_attempts": 0, "max_turns": args.max_turns,
        "max_connections": args.max_connections, "parallel": args.parallel,
        "not_implemented": PENDING, "cases": [],
        "measurement_scope": "client_observed_not_gateway_latency",
        "target_mode_asserted_by_operator": True,
    }


async def execute(args, key, report, cases):
    runner = Runner(args, key)
    reason = None
    try:
        async with asyncio.timeout(args.global_timeout):
            for case_id in cases:
                result = await runner.case(case_id)
                report["cases"].append(result)
                # Fail closed after any missing prerequisite or failure.
                # In particular never send generation after failed auth.
                if result["status"] != "PASS":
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
        report["cases"].extend({"id": case_id, "status": "BLOCKED", "reason": reason}
                               for case_id in cases if case_id not in completed)
    states = {r["status"] for r in report["cases"]}
    report["status"] = "FAIL" if "FAIL" in states else "BLOCKED" if "BLOCKED" in states else "PASS"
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
        print(json.dumps({"available_cases": CASES, "suites": SUITES, "not_implemented": PENDING},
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
    try:
        require(args.mode and args.confirm_test_target, "explicit_test_target_confirmation_required", blocked=True)
        require(args.url, "missing_target", blocked=True)
        validate_url(args.url)
        key = config.keys[KEY_ENV] if config is not None else os.environ.get(KEY_ENV, "")
        require(KEY_PATTERN.fullmatch(key), "missing_or_invalid_test_key", blocked=True)
        from websockets.asyncio.client import connect as _  # fail early without key disclosure
        from websockets import __version__
        require(__version__.split(".")[0] == "16", "unsupported_websockets_version", blocked=True)
        code = asyncio.run(execute(args, key, report, cases))
    except CheckError as exc:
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
    print(json.dumps({"status": report["status"], "report": str(path),
                      "reason": report.get("reason")}, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
