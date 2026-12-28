"""Connection-local orchestration for gateway-owned cloud Function calls."""
import asyncio
import base64
import json
import math
import logging
from time import monotonic
from uuid import uuid4

from . import mcp_executor
from .protocol import parse_event, pending_semantic_commit
from .mcp_trace import CallObservation
from .mcp_sessions import SessionPool

log = logging.getLogger("uvicorn.error.omniduplex.mcp")

MAX_CALLS = 4096
MAX_ROUNDS = 4
RESET_INPUT = {"response.cancel", "output_audio_buffer.clear", "input_audio_buffer.commit",
               "session.close", "playback.interrupted"}
RESET_OUTPUT = {"input_audio_buffer.committed", "output_audio_buffer.cleared"}


class McpRelay:
    def __init__(self, engine, cfg, grant, upstream, socket, trace=None, content=None):
        self.engine, self.cfg, self.grant = engine, cfg, grant
        self.upstream, self.socket = upstream, socket
        self.trace, self.content = trace, content
        self.lock = asyncio.Lock()
        self.failed = asyncio.Event()
        self.initialized = False
        self.diagnostics = True
        self.routes = {}
        self.client_names = set()
        self.response = None
        self.calls = {}
        self.seen = set()
        self.tasks = set()
        self.generation = 0
        self.rounds = 0
        self.done = self.followed = False
        self.audio_ms = self.played_ms = 0
        self.semaphore = asyncio.Semaphore(4)
        self.sessions = SessionPool()

    def reset(self, new_turn=False):
        self.generation += 1
        for call in self.calls.values():
            if call.get('observation') is not None:
                call['observation'].finish('cancelled')
        for task in self.tasks:
            task.cancel()
        self.calls.clear()
        self.response = None
        self.done = self.followed = False
        self.audio_ms = self.played_ms = 0
        if new_turn:
            self.rounds = 0

    async def close(self):
        self.reset()
        try:
            await asyncio.gather(*list(self.tasks), return_exceptions=True)
        finally:
            await self.sessions.close()

    async def refresh_permissions(self):
        # Piggyback on existing lease renewal to retire idle credentials even
        # if the current user has not invoked another tool.
        if self.sessions.entries or self.sessions.pending:
            current = await asyncio.to_thread(mcp_executor.routes, self.engine, self.cfg, self.grant)
            self.sessions.prune(current)

    def cloud_turn(self):
        return any(c["name"] in self.routes for c in self.calls.values())

    async def send(self, event):
        hot=getattr(self,"hotpath",None)
        raw=(hot.call("mcp_json_encode",json.dumps,event,allow_nan=False,separators=(",", ":"))
             if hot is not None else json.dumps(event, allow_nan=False, separators=(",", ":")))
        await self.upstream.send(raw)

    async def input(self, event):
        """Return False only for redundant client continuation on a managed turn."""
        kind = event["type"]
        if kind == "session.update":
            session = event["session"]
            if not self.initialized:
                self.initialized = True
                specs, routes = await mcp_executor.definitions(self.engine, self.cfg, self.grant, self.sessions)
                if routes:
                    local = session.get("tools", [])
                    names = [t.get("name") for t in local]
                    if (any(not isinstance(n, str) or not mcp_executor.NAME.fullmatch(n) for n in names)
                            or len(set(names)) != len(names) or set(names) & routes.keys()
                            or len(names) + len(specs) > 32):
                        raise ValueError("tool_name_conflict_or_limit")
                    self.routes = routes
                    self.client_names = set(names)
                    session["tools"] = local + specs
            elif self.routes and "tools" in session:
                raise ValueError("reconnect_to_change_tools")
        if not self.routes:
            return True
        item = event.get("item")
        if kind == "conversation.item.create" and isinstance(item, dict):
            if item.get("type") == "function_call":
                raise ValueError("function_call_owned_by_upstream")
            if item.get("type") == "function_call_output":
                cid = item.get("call_id")
                call = self.calls.get(cid) if isinstance(cid, str) else None
                if (not call or call["name"] not in self.client_names
                        or not call["complete"] or call["submitted"]):
                    raise ValueError("invalid_client_function_output")
                call["submitted"] = True
            if item.get("role") == "user":
                self.reset(new_turn=True)
        if kind in RESET_INPUT:
            # A scoped clear can arrive after the next batch has already started.
            target = event.get("response_id")
            if kind not in {"response.cancel", "output_audio_buffer.clear", "playback.interrupted"} or not target or target == self.response:
                self.reset(new_turn=True)
        if kind == "playback.ack" and event.get("response_id") == self.response:
            played = event.get("committed_ms", event.get("played_ms"))
            if type(played) in (int, float) and math.isfinite(played):
                self.played_ms = max(self.played_ms, played)
        if kind == "response.create" and self.cloud_turn():
            return False
        return True

    def start_call(self, cid, call):
        if call["submitted"] or call["started"]:
            return
        call["started"] = True
        request_id = uuid4().hex
        observation = None
        if self.trace is not None:
            observation = CallObservation(self.trace, self.grant.id, request_id,
                                          self.routes[call["name"]], self.response, content=self.content)
            call["observation"] = observation
        task = asyncio.create_task(self.execute(cid, call, self.generation, request_id, observation))
        self.tasks.add(task)

        def finished(task):
            self.tasks.discard(task)
            if observation is not None:
                observation.finish("cancelled" if task.cancelled() else "tool_execution_failed")

        task.add_done_callback(finished)

    async def execute(self, cid, call, generation, request_id, observation):
        name = call["name"]
        browser = getattr(self.grant, "key_id", False) is None
        response_id = self.response
        try:
            if browser:
                async with self.lock:
                    if generation != self.generation or self.calls.get(cid) is not call:
                        return
                    if self.diagnostics:
                        await self.socket.send_json({"type": "console.mcp.started", "call_id": cid, "name": name,
                            "request_id": request_id, "status": "running", "response_id": response_id,
                            "arguments": call["arguments"]})
            queued = monotonic()
            async with self.semaphore:
                log.info("mcp_tool_queue elapsed_ms=%d", round((monotonic()-queued)*1000))
                if observation is not None:
                    observation.enter()
                result = await mcp_executor.execute(self.engine, self.cfg, self.grant,
                    name, call["arguments"], self.routes[name], request_id, self.sessions)
            if observation is not None:
                # Record the actual executor result, even if an interruption prevents forwarding.
                if result.request_id == request_id:
                    observation.arguments = getattr(result, "private_arguments", None)
                    observation.finish(result.status, getattr(result, "private_output", None))
                else:
                    observation.arguments = None
                    observation.finish("tool_execution_failed")
            async with self.lock:
                if generation != self.generation or self.calls.get(cid) is not call:
                    return
                call["submitted"] = True
                await self.send({"type": "conversation.item.create", "event_id": uuid4().hex,
                    "item": {"type": "function_call_output", "call_id": cid, "output": result.output}})
                event = {"type": "console.mcp.completed", "call_id": cid,
                    "name": name, "request_id": result.request_id, "status": result.status,
                    "elapsed_ms": result.elapsed_ms}
                if browser:
                    event.update(response_id=response_id, arguments=call["arguments"], output=result.output)
                if self.diagnostics:
                    await self.socket.send_json(event)
        except asyncio.CancelledError:
            if observation is not None:
                observation.finish("cancelled")
            raise
        except Exception:
            if observation is not None:
                observation.finish("tool_execution_failed")
            self.failed.set()

    async def maybe_follow(self):
        if (self.followed or not self.done or not self.cloud_turn()
                or not all(c["complete"] and c["accepted"] for c in self.calls.values())
                or self.played_ms + 1 < self.audio_ms):
            return
        self.followed = True
        if self.rounds >= MAX_ROUNDS:
            # Terminate rather than leave the client indefinitely waiting for a final answer.
            self.failed.set()
            return
        self.rounds += 1
        await self.send({"type": "response.create", "event_id": uuid4().hex})

    def observe_call(self, event, item):
        kind = event["type"]
        if kind.startswith("response.output_item") and item.get("type") != "function_call":
            return
        cid = event.get("call_id") or item.get("call_id")
        if not isinstance(cid, str) or not cid or len(cid) > 256:
            return
        if cid not in self.calls:
            if cid in self.seen or len(self.seen) >= MAX_CALLS or len(self.calls) >= 32:
                raise ValueError("invalid_function_call_id")
            self.seen.add(cid)
            self.calls[cid] = {"name": "", "arguments": "", "parts": "", "complete": False,
                               "started": False, "submitted": False, "accepted": False}
        call = self.calls[cid]
        name = event.get("name") or item.get("name")
        if isinstance(name, str):
            if call["name"] and call["name"] != name:
                raise ValueError("function_name_changed")
            call["name"] = name
        if call["complete"]:
            return
        args = event.get("arguments", item.get("arguments"))
        if isinstance(args, str) and args:
            call["arguments"] = args
        if kind.endswith(".delta") and isinstance(event.get("delta"), str):
            call["parts"] += event["delta"]
        if max(len(call["parts"]), len(call["arguments"])) > mcp_executor.MAX_ARGUMENTS:
            raise ValueError("tool_arguments_too_large")
        if kind in {"response.output_item.done", "response.function_call_arguments.done"}:
            if call["name"] not in self.routes and call["name"] not in self.client_names:
                raise ValueError("unknown_function")
            call["complete"] = True
            call["arguments"] = call["arguments"] or call["parts"] or "{}"
            if call["name"] in self.routes:
                if self.rounds >= MAX_ROUNDS:
                    raise ValueError("tool_round_limit")
                self.start_call(cid, call)

    async def observe(self, raw):
        """Return the public event payload; annotate intermediate managed responses."""
        hot=getattr(self,"hotpath",None)
        event = hot.call("mcp_json_parse",parse_event,raw) if hot is not None else parse_event(raw)
        if not self.routes:
            return event
        kind = event["type"]
        item = event.get("item")
        item = item if isinstance(item, dict) else {}
        response = event.get("response")
        response = response if isinstance(response, dict) else {}
        rid = event.get("response_id") or response.get("id")
        if kind == "response.created":
            self.reset()
            self.response = rid
        elif kind in RESET_OUTPUT and not pending_semantic_commit(event):
            if kind != "output_audio_buffer.cleared" or not rid or rid == self.response:
                self.reset(new_turn=True)
        elif kind == "response.output_audio.delta" and rid == self.response and rid:
            data = event.get("delta")
            rate = event.get("sample_rate_hz", 24000)
            if isinstance(data, str) and type(rate) is int and 8000 <= rate <= 96000:
                decoded=(hot.call("mcp_audio_decode",base64.b64decode,data,validate=True)
                         if hot is not None else base64.b64decode(data,validate=True))
                self.audio_ms += len(decoded) * 500 / rate
        elif kind in {"response.output_item.added", "response.output_item.done",
                      "response.function_call_arguments.done", "response.function_call_arguments.delta"} and rid == self.response and rid:
            self.observe_call(event, item)
        elif kind in {"conversation.item.added", "conversation.item.done"} and item.get("type") == "function_call_output":
            cid = item.get("call_id")
            call = self.calls.get(cid) if isinstance(cid, str) else None
            if call and call["submitted"]:
                call["accepted"] = True
        elif kind == "duplex.function_call.settled":
            status = event.get("event")
            if isinstance(status, dict):
                cid = status.get("call_id")
                call = self.calls.get(cid) if isinstance(cid, str) else None
                if call and status.get("state") in {"cancelled", "timed_out"}:
                    self.reset(new_turn=True)
                elif call and call["submitted"] and status.get("state") == "accepted":
                    call["accepted"] = True
        elif kind == "response.done" and rid == self.response and rid:
            if response.get("status") != "completed":
                self.reset(new_turn=True)
            else:
                self.done = True
                if self.cloud_turn():
                    event["console_mcp_pending"] = True
        await self.maybe_follow()
        return event
