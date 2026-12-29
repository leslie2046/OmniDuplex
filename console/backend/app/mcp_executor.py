"""Internal MCP execution primitives; not a public HTTP endpoint.

Only gateway-authenticated grants may be passed here. Callers must bind a tool
call to an upstream function-call event, never directly to a client frame.
"""
import asyncio
import json
import logging
from contextlib import asynccontextmanager
import re
from dataclasses import dataclass, field
from time import monotonic
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, aliased

from .access import now
from .api_binding import resolve
from .mcp_catalog import mcp_session, list_remote_tools, stored_connection
from .mcp_metadata import connection_redactor
from .models import ApiKey, AppMcpGrant, Application, LoginSession, McpServer, McpTool, User

log = logging.getLogger("uvicorn.error.omniduplex.mcp")

MAX_ARGUMENTS = 16384
MAX_RESULT = 65536
NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class ToolRoute:
    name: str
    remote_name: str
    label: str
    tool_id: str
    server_id: str
    server_version: int


@dataclass(frozen=True)
class Execution:
    request_id: str
    status: str
    elapsed_ms: int
    output: str
    private_arguments: str | None = field(default=None, repr=False)
    private_output: str | None = field(default=None, repr=False)


def routes(engine, cfg, grant):
    """Resolve only currently authorized tools, including the live caller credential."""
    query = (select(McpTool, McpServer)
             .join(McpServer, McpServer.id == McpTool.server_id)
             .join(AppMcpGrant, AppMcpGrant.tool_id == McpTool.id)
             .join(Application, Application.id == AppMcpGrant.app_id)
             .join(User, User.id == Application.owner_id)
             .where(Application.id == grant.app_id, Application.version == grant.version,
                    Application.model == grant.model, Application.enabled,
                    User.id == grant.user_id, User.issuer == cfg.oidc_issuer,
                    McpServer.issuer == User.issuer,
                    McpServer.enabled, McpTool.enabled))
    if grant.key_id:
        query = query.join(ApiKey, ApiKey.app_id == Application.id).where(
            ApiKey.id == grant.key_id, ApiKey.enabled, ApiKey.revoked_at.is_(None),
            ApiKey.generation == grant.key_generation,
            or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now()))
    elif grant.session_digest:
        actor = aliased(User)
        query = query.join(LoginSession, LoginSession.digest == grant.session_digest).join(
            actor, LoginSession.user_id == actor.id).where(
            LoginSession.expires > now(), actor.id == (getattr(grant, "browser_user_id", None) or grant.user_id),
            actor.issuer == cfg.oidc_issuer, actor.status == "active")
    else:
        return {}
    result = {}
    collisions = set()
    with Session(engine) as db:
        if grant.model == 'cascade' and getattr(grant, 'binding', None) is not None:
            app = db.get(Application, grant.app_id)
            if app is None or (app.provider_model_id is not None and grant.binding is None) or resolve(db, cfg, app) != grant.binding:
                return {}
        for tool, server in db.execute(query):
            name = server.label + "__" + tool.name
            if (not server.connection_ciphertext or not NAME.fullmatch(name)
                    or name in collisions):
                continue
            if name in result:
                result.pop(name)
                collisions.add(name)
                continue
            result[name] = ToolRoute(name, tool.name, server.label,
                                     tool.id, server.id, server.version)
    # A corrupt catalog must not bypass the session tool limit.
    return result if len(result) <= 32 else {}


def connection_for_route(engine, cfg, route):
    # No credential is stored on ToolRoute or returned to a client.
    # Version matching also invalidates a route after a credential rotation.
    with Session(engine) as db:
        server = db.scalar(select(McpServer).where(McpServer.id == route.server_id,
            McpServer.version == route.server_version, McpServer.enabled))
        if not server or not server.connection_ciphertext:
            raise ValueError("MCP route changed")
        return stored_connection(cfg, server)


@asynccontextmanager
async def session_scope(connection, route, sessions):
    if sessions is None:
        async with mcp_session(connection) as rpc:
            yield rpc, False
    else:
        async with asyncio.timeout(12):
            async with sessions.session(route, connection, mcp_session) as pair:
                yield pair


async def definitions(engine, cfg, grant, sessions=None):
    """Discover live schemas only for the granted names, with no secrets in output."""
    allowed = await asyncio.to_thread(routes, engine, cfg, grant)
    if sessions is not None:
        sessions.prune(allowed)
    groups = {}
    for route in allowed.values():
        groups.setdefault((route.server_id, route.label), []).append(route)
    result = []
    # Bound discovery concurrency across servers for one gateway connection.
    semaphore = asyncio.Semaphore(4)

    async def group(label, items):
        async with semaphore:
            connection = await asyncio.to_thread(connection_for_route, engine, cfg, items[0])
            async with session_scope(connection, items[0], sessions) as (rpc, _):
                remote = await list_remote_tools(rpc, label)
            definitions = []
            for route in items:
                tool = remote.get(route.remote_name, {})
                schema = tool.get("inputSchema")
                description = tool.get("description") or ""
                if not isinstance(schema, dict) or schema.get("type") != "object":
                    continue
                if not isinstance(description, str):
                    continue
                spec = {"type": "function", "name": route.name,
                        "description": description[:4000], "parameters": schema}
                if len(json.dumps(spec, allow_nan=False).encode()) <= MAX_ARGUMENTS:
                    definitions.append(spec)
            return definitions

    async with asyncio.timeout(15):
        pages = await asyncio.gather(*(group(label, items)
                                      for (_, label), items in groups.items()),
                                     return_exceptions=True)
    for page in pages:
        if isinstance(page, list):
            result.extend(page)
    # Recheck the entire grant after IO; never advertise a changed mapping.
    current = await asyncio.to_thread(routes, engine, cfg, grant)
    specs = sorted([d for d in result if current.get(d["name"]) == allowed[d["name"]]],
                   key=lambda d: d["name"])
    advertised = {d["name"]: allowed[d["name"]] for d in specs}
    if sessions is not None:
        sessions.restrict(advertised)
    return specs, advertised


def error_output(code):
    return json.dumps({"isError": True, "content": [{"type": "text", "text": code}]},
                      separators=(",", ":"))


async def execute(engine, cfg, grant, name, arguments, expected_route, request_id=None, sessions=None):
    """Execute an upstream-owned call against a previously advertised tool route.

    Recheck authorization immediately before dispatch and before releasing the result.
    An already dispatched external side effect cannot be undone by revocation.
    """
    request_id = request_id or uuid4().hex
    started = monotonic()

    auth_ms = 0
    acquire_ms = 0
    call_ms = 0
    warm = False
    redact = None

    async def authorized():
        nonlocal auth_ms
        stamp = monotonic()
        try:
            current = await asyncio.to_thread(routes, engine, cfg, grant)
            if sessions is not None:
                sessions.prune(current)
            return current
        finally:
            auth_ms += round((monotonic()-stamp)*1000)

    def result(status, output=None):
        elapsed = round((monotonic() - started) * 1000)
        log.info("mcp_tool outcome=%s warm=%s auth_ms=%d acquire_ms=%d tools_call_ms=%d elapsed_ms=%d",
                 status, warm, auth_ms, acquire_ms, call_ms, elapsed)
        private_arguments = private_output = None
        if redact is not None and status != "tool_not_authorized":
            try:
                private_arguments = redact(arguments)
                if status in {"completed", "tool_error"} and output is not None:
                    private_output = redact(output)
            except Exception:
                private_arguments = private_output = None
        return Execution(request_id, status, elapsed,
                         output if output is not None else error_output(status),
                         private_arguments, private_output)

    try:
        if not isinstance(name, str) or not isinstance(arguments, str) or not expected_route:
            return result("invalid_tool_call")
        if len(arguments.encode()) > MAX_ARGUMENTS:
            return result("invalid_tool_arguments")
        args = json.loads(arguments)
        if not isinstance(args, dict):
            return result("invalid_tool_arguments")
        json.dumps(args, allow_nan=False)
    except (ValueError, RecursionError, UnicodeError):
        return result("invalid_tool_arguments")
    try:
        allowed = await authorized()
        route = allowed.get(name)
        if not route or route != expected_route:
            return result("tool_not_authorized")
        stamp = monotonic()
        try:
            connection = await asyncio.to_thread(connection_for_route, engine, cfg, route)
            try:
                redact = connection_redactor(connection)
            except Exception:
                redact = None
        finally:
            auth_ms += round((monotonic()-stamp)*1000)
        stamp = monotonic()
        async with session_scope(connection, route, sessions) as (rpc, warm):
            acquire_ms = round((monotonic()-stamp)*1000)
            current = await authorized()
            if current.get(name) != route:
                return result("tool_not_authorized")
            stamp = monotonic()
            try:
                remote = await rpc("tools/call", {"name": route.remote_name, "arguments": args}, 2)
            finally:
                call_ms = round((monotonic()-stamp)*1000)
        current = await authorized()
        if current.get(name) != route:
            return result("tool_not_authorized")
        if not isinstance(remote, dict):
            return result("tool_invalid_result")
        output = json.dumps(remote, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        if len(output.encode()) > MAX_RESULT:
            return result("tool_result_too_large")
        return result("tool_error" if remote.get("isError") else "completed", output)
    except asyncio.CancelledError:
        raise
    except Exception:
        # Never forward exception messages, request URLs, credentials or arguments.
        return result("tool_execution_failed")
