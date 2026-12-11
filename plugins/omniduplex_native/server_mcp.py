"""Session-owned MCP execution at the native Realtime serving boundary.

Clients may register HTTP(S) endpoints and credentials per session. The model receives
ordinary native function definitions; the engine ledger still admits results.
"""
import asyncio
import base64
import json
import logging
import os
import re
import uuid
import time
from contextlib import asynccontextmanager
from omniduplex_native.telemetry import trace_mcp_rpc
from urllib.parse import urlsplit, urlencode

logger = logging.getLogger(__name__)
NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MAX_OUTPUT = 65536


def configured_servers():
    servers = json.loads(os.environ.get("OMNI_SERVER_MCP_SERVERS", "{}"))
    if not isinstance(servers, dict):
        raise ValueError("Invalid server MCP configuration")
    token = os.environ.get("OMNI_MCP_JUHE_TOKEN")
    if token and "juhe" not in servers:
        servers["juhe"] = {"url": "https://mcp.juhe.cn/mcp?" + urlencode({"token": token})}
    return servers


def sdk_http_module():
    """Use the HTTP client family declared by the installed MCP transport."""
    import inspect
    from importlib import import_module
    from mcp.client.streamable_http import streamable_http_client
    parameter = inspect.signature(streamable_http_client).parameters["http_client"]
    annotation = str(parameter.annotation)
    if "httpx2." in annotation:
        return import_module("httpx2")
    if "httpx." in annotation:
        return import_module("httpx")
    # Unknown annotations must not silently select an incompatible transport.
    raise RuntimeError("Unsupported MCP HTTP client annotation")


def safe_client(*, headers=None, timeout=None, auth=None):
    http = sdk_http_module()
    return http.AsyncClient(headers=headers, timeout=timeout, auth=auth,
                            follow_redirects=False, trust_env=False)


@asynccontextmanager
async def mcp_transport(cfg):
    from mcp.client.streamable_http import streamable_http_client
    # Match the SDK's own transport defaults for query-token endpoints.
    # Supplying a bare AsyncClient bypasses the SDK's HTTP configuration.
    if not cfg["headers"]:
        async with streamable_http_client(cfg["url"]) as streams:
            yield streams
        return
    http = sdk_http_module()
    async with safe_client(headers=cfg["headers"], timeout=http.Timeout(cfg["timeout"])) as client:
        async with streamable_http_client(cfg["url"], http_client=client) as streams:
            yield streams


def error_summary(exc):
    """Report exception classes and HTTP status, never raw URLs/headers."""
    from importlib import import_module
    status_errors = []
    for module in ("httpx", "httpx2"):
        try:
            status_errors.append(import_module(module).HTTPStatusError)
        except ImportError:
            pass
    seen = set()
    details = []
    def visit(error):
        if id(error) in seen or len(seen) >= 16:
            return
        seen.add(id(error))
        kind = type(error).__name__
        if kind in {"MCPError", "McpError"}:
            code = getattr(getattr(error, "error", None), "code", None)
            if type(code) is int:
                kind += " code=" + str(code)
        if isinstance(error, tuple(status_errors)):
            kind += " HTTP " + str(error.response.status_code)
        if kind not in details:
            details.append(kind)
        for child in getattr(error, "exceptions", ()):
            visit(child)
        cause = error.__cause__ or error.__context__
        if cause is not None:
            visit(cause)
    visit(exc)
    return " / ".join(details)


class McpRpcError(RuntimeError):
    pass


@trace_mcp_rpc
async def rpc(cfg, operation, *args):
    started = time.monotonic()
    phase = "sdk_import"
    label = cfg.get("label", "unknown")
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from importlib.metadata import version
        http = sdk_http_module()
        logger.info("MCP transport sdk=%s http_client=%s version=%s mode=%s",
                    version("mcp"), http.__name__, version(http.__name__),
                    "custom_headers" if cfg["headers"] else "sdk_default")
        async with asyncio.timeout(cfg["timeout"]):
            phase = "transport"
            async with mcp_transport(cfg) as streams:
                # MCP v1 yields (reader, writer, get_session_id); v2
                # removes the callback and yields only two streams.
                reader, writer, *legacy_session_id = streams
                if len(legacy_session_id) > 1:
                    raise RuntimeError("Unexpected MCP transport stream count")
                async with ClientSession(reader, writer) as session:
                    phase = "initialize"
                    await session.initialize()
                    logger.info("MCP %s initialized elapsed_ms=%d", label, (time.monotonic()-started)*1000)
                    if operation == "list":
                        phase = "tools/list"
                        result = []
                        cursor = None
                        for _ in range(8):
                            page = await session.list_tools(cursor=cursor) if cursor else await session.list_tools()
                            result.extend(page.tools)
                            cursor = getattr(page, "next_cursor", getattr(page, "nextCursor", None))
                            if not cursor:
                                break
                        else:
                            raise ValueError("Too many MCP tool pages")
                        logger.info("MCP %s discovered tools=%d elapsed_ms=%d", label, len(result), (time.monotonic()-started)*1000)
                    else:
                        phase = "tools/call"
                        result = await session.call_tool(args[0], arguments=args[1])
                    phase = "cleanup"
        logger.info("MCP %s operation=%s completed elapsed_ms=%d", label, operation, (time.monotonic()-started)*1000)
        return result
    except Exception as exc:
        detail = error_summary(exc)
        elapsed = round((time.monotonic()-started)*1000)
        logger.warning("MCP %s operation=%s phase=%s failed elapsed_ms=%d error=%s",
                       label, operation, phase, elapsed, detail)
        raise McpRpcError(f"{phase}: {detail} ({elapsed} ms)") from None


def tool_input_schema(tool):
    """Normalize MCP v1/v2 Python attributes without changing JSON Schema."""
    schema = getattr(tool, "input_schema", None)
    if schema is None:
        schema = getattr(tool, "inputSchema", None)
    if not isinstance(schema, dict):
        raise ValueError("MCP tool has missing or invalid input schema")
    return schema


async def register(payload):
    tools = payload.get("tools")
    if not isinstance(tools, list) or not any(isinstance(t, dict) and t.get("type") == "mcp" for t in tools):
        return payload, None
    servers = None
    definitions, routes = [], {}
    labels = set()
    for tool in tools:
        if not isinstance(tool, dict):
            raise ValueError("Invalid tool definition")
        if tool.get("type") != "mcp":
            definitions.append(tool)
            continue
        label = tool.get("server_label")
        if not isinstance(label, str) or not NAME.fullmatch(label) or label in labels:
            raise ValueError("Invalid or duplicate MCP server label")
        labels.add(label)
        if len(labels) > 4:
            raise ValueError("Maximum four MCP servers per session")
        # Explicit client endpoint takes precedence over legacy server aliases.
        if "server_url" in tool:
            url = tool["server_url"]
            admin = {}
        else:
            if servers is None:
                servers = configured_servers()
            admin = servers.get(label)
            if not isinstance(admin, dict):
                raise ValueError("Specify MCP server_url or a configured alias")
            url = admin.get("url", "")
        if not isinstance(url, str):
            raise ValueError("Invalid MCP server_url")
        try:
            parsed = urlsplit(url)
            valid = parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.fragment and not parsed.username and not parsed.password
            parsed.port
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("MCP requires a valid HTTP(S) endpoint")
        headers = tool.get("headers", admin.get("headers", {}))
        if not isinstance(headers, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in headers.items()):
            raise ValueError("MCP headers must be a string mapping")
        headers = dict(headers)
        token = tool.get("authorization", tool.get("token"))
        if token is not None:
            if not isinstance(token, str) or not token.strip():
                raise ValueError("Invalid MCP authorization")
            if any(k.lower() == "authorization" for k in headers):
                raise ValueError("Specify only one MCP Authorization value")
            headers["Authorization"] = token if token.lower().startswith("bearer ") else "Bearer " + token
        if tool.get("require_approval", "never") != "never":
            raise ValueError("MCP approval workflow is not supported")
        if tool.get("transport", "streamable-http") != "streamable-http":
            raise ValueError("Server MCP currently supports Streamable HTTP only")
        allow = tool.get("allowed_tools", [])
        disabled = tool.get("disabled_tools", [])
        admin_allow = admin.get("allowed_tools", [])
        if any(not isinstance(v, list) or not all(isinstance(x, str) for x in v)
               for v in (allow, disabled, admin_allow)):
            raise ValueError("MCP tool filters must be string arrays")
        timeout = tool.get("timeout_ms", 3000)
        if type(timeout) is not int or not 1000 <= timeout <= 30000:
            raise ValueError("Invalid MCP timeout_ms")
        cfg = {"url": url, "headers": headers, "timeout": timeout / 1000, "label": label}
        try:
            discovered = await rpc(cfg, "list")
        except McpRpcError as exc:
            raise ValueError("MCP discovery failed for " + label + ": " + str(exc)) from None
        for remote in discovered:
            if (allow and remote.name not in allow) or remote.name in disabled or (admin_allow and remote.name not in admin_allow):
                continue
            name = label + "__" + remote.name
            if not NAME.fullmatch(name) or name in routes:
                raise ValueError("Invalid or duplicate MCP function name")
            routes[name] = (cfg, remote.name)
            definitions.append({"type": "function", "name": name,
                "description": remote.description or "", "parameters": tool_input_schema(remote)})
    names = [t.get("name") for t in definitions]
    if len(names) != len(set(names)) or len(names) > 32:
        raise ValueError("Duplicate tools or maximum 32 tools exceeded")
    if not routes:
        raise ValueError("No MCP tools discovered")
    return {**payload, "tools": definitions}, Coordinator(routes)


class Coordinator:
    def __init__(self, routes):
        self.routes = routes
        self.calls = {}
        self.tasks = {}
        self.response = None
        self.done = False
        self.audio_bytes = 0
        self.played_ms = 0
        self.closed = False
        self.follow = None
        self.owned_ids = set()
        self.semaphore = asyncio.Semaphore(4)

    def reset(self):
        for task in self.tasks.values():
            task.cancel()
        self.tasks.clear()
        if self.follow:
            self.follow.cancel()
        self.follow = None
        self.calls.clear()
        self.response = None
        self.done = False
        self.audio_bytes = 0
        self.played_ms = 0

    async def close(self):
        tasks = list(self.tasks.values()) + ([self.follow] if self.follow else [])
        self.closed = True
        self.reset()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def execute(self, handle, envelope, call_id, name, arguments):
        cfg, remote = self.routes[name]
        try:
            args = json.loads(arguments)
            if not isinstance(args, dict):
                raise ValueError("Invalid tool arguments")
            async with self.semaphore:
                result = await rpc(cfg, "call", remote, args)
            output = result.model_dump_json(by_alias=True, exclude_none=True)
            if len(output.encode()) > MAX_OUTPUT:
                output = json.dumps({"isError": True, "content": [{"type": "text", "text": "MCP result exceeded size limit"}]})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Server MCP execution failed tool=%s error=%s", name, error_summary(exc))
            output = json.dumps({"isError": True, "content": [{"type": "text", "text": "MCP execution failed or timed out"}]})
        if self.closed or handle.closed or call_id not in self.calls:
            return
        try:
            await handle.submit(envelope.translate({"type": "conversation.item.create",
                "event_id": uuid.uuid4().hex, "item": {"type": "function_call_output",
                "call_id": call_id, "output": output}}))
        except Exception:
            logger.warning("Server MCP result submission failed")
            self.reset()

    def maybe_follow(self, handle, envelope):
        if (self.closed or handle.closed or self.follow or not self.done or not self.calls
                or any(v.get("state") != "accepted" or not v.get("complete") for v in self.calls.values())
                or self.played_ms + 1 < self.audio_bytes / 48):
            return
        async def submit():
            try:
                await handle.submit(envelope.translate({"type": "response.create", "event_id": uuid.uuid4().hex}))
            except Exception:
                logger.warning("Server MCP continuation submission failed")
        self.follow = asyncio.create_task(submit())

    def input(self, payload, handle, envelope):
        kind = payload.get("type")
        if kind in {"response.cancel", "output_audio_buffer.clear", "session.close", "input_audio_buffer.commit"}:
            self.reset()
        item = payload.get("item") or {}
        if kind == "conversation.item.create" and isinstance(item, dict):
            if item.get("type") == "function_call_output" and item.get("call_id") in self.owned_ids:
                raise ValueError("MCP tool outputs are owned by the server")
            if item.get("role") == "user":
                self.reset()
        if kind == "function_call.cancel":
            cid = payload.get("call_id")
            if cid in self.calls:
                self.reset()
        if kind == "session.update" and isinstance(payload.get("session"), dict) and "tools" in payload["session"]:
            raise ValueError("Reconnect to change MCP tools")
        if kind in {"playback.ack", "audio.playback_ack"} and payload.get("response_id") == self.response:
            played = payload.get("committed_ms", payload.get("played_ms"))
            if isinstance(played, (int, float)):
                self.played_ms = max(self.played_ms, played)
        # Do not allow a client to race the server's continuation.
        if kind == "response.create" and self.calls:
            raise ValueError("Server owns tool continuation")

    def observe(self, payload, handle, envelope):
        kind = payload.get("type")
        item = payload.get("item") or {}
        response = payload.get("response") or {}
        rid = payload.get("response_id") or response.get("id")
        if kind == "response.created":
            self.reset()
            self.response = rid
        elif kind in {"input_audio_buffer.committed", "output_audio_buffer.cleared"}:
            self.reset()
        elif kind in {"response.output_audio.delta", "response.audio.delta"} and rid == self.response:
            data = payload.get("delta") or payload.get("audio")
            if isinstance(data, str):
                try:
                    self.audio_bytes += len(base64.b64decode(data, validate=True))
                except ValueError:
                    pass
        elif kind in {"response.output_item.added", "response.output_item.done",
                      "response.function_call_arguments.done", "response.function_call_arguments.delta"} and rid == self.response:
            if kind.startswith("response.output_item") and item.get("type") != "function_call":
                return
            cid = payload.get("call_id") or item.get("call_id")
            if not isinstance(cid, str):
                return
            call = self.calls.setdefault(cid, {"state": "pending", "parts": ""})
            call["name"] = payload.get("name") or item.get("name") or call.get("name")
            args = payload.get("arguments", item.get("arguments"))
            if isinstance(args, str) and args:
                call["arguments"] = args
            if kind.endswith(".delta") and isinstance(payload.get("delta"), str):
                call["parts"] += payload["delta"]
            if kind in {"response.output_item.done", "response.function_call_arguments.done"}:
                call["complete"] = True
            name = call.get("name")
            if call.get("complete") and name in self.routes and cid not in self.owned_ids:
                if len(self.owned_ids) >= 4096:
                    self.reset()
                    return
                self.owned_ids.add(cid)
                self.tasks[cid] = asyncio.create_task(self.execute(handle, envelope, cid, name,
                    call.get("arguments", call["parts"] or "{}")))
        elif kind in {"conversation.item.created", "conversation.item.added", "conversation.item.done"} and item.get("type") == "function_call_output":
            cid = item.get("call_id")
            if cid in self.calls:
                self.calls[cid]["state"] = "accepted"
        elif kind == "duplex.function_call.settled":
            event = payload.get("event") or {}
            if event.get("call_id") in self.calls:
                if event.get("state") in {"cancelled", "timed_out"}:
                    self.reset()
                elif event.get("state") == "accepted":
                    self.calls[event["call_id"]]["state"] = "accepted"
        elif kind == "response.done" and rid == self.response:
            if response.get("status") != "completed":
                self.reset()
            else:
                self.done = True
        self.maybe_follow(handle, envelope)
