"""Shared MCP metadata and grants. Catalog discovery never executes tools."""
import asyncio
from contextlib import asynccontextmanager
import json
import re
import secrets
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import McpConnection
from .models import AppMcpGrant, Application, Audit, McpServer, McpTool, User

NAME = re.compile(r"^[A-Za-z0-9_-]+$")


class ServerMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    enabled: bool = True


class ServerInput(ServerMetadata):
    endpoint: str = Field(min_length=1, max_length=4096)
    authorization: str | None = Field(default=None, max_length=8192)


class ServerEdit(ServerMetadata):
    version: int = Field(ge=1)
    # Omission preserves the current value; an empty authorization clears it.
    endpoint: str | None = Field(default=None, min_length=1, max_length=4096)
    authorization: str | None = Field(default=None, max_length=8192)


class ToolView(BaseModel):
    id: str
    name: str
    enabled: bool


class ServerView(ServerMetadata):
    id: str
    version: int
    configured: bool
    endpoint_host: str
    has_authorization: bool
    tools: list[ToolView]
    app_count: int


class Catalog(BaseModel):
    executor_enabled: bool
    servers: list[ServerView]


class Selection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    tool_ids: list[str] = Field(max_length=32)


class Allowlist(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    tool_ids: list[str] = Field(max_length=500)


class AppTool(BaseModel):
    id: str
    name: str
    server: str
    available: bool
    selected: bool


class AppTools(BaseModel):
    executor_enabled: bool
    version: int
    tools: list[AppTool]


def validated_connection(endpoint, authorization):
    try:
        return McpConnection(endpoint=endpoint, authorization=authorization)
    except ValueError:
        raise HTTPException(422, "mcp_invalid_connection") from None


def stored_connection(row):
    return McpConnection(endpoint=row.endpoint, authorization=row.authorization)


@asynccontextmanager
async def mcp_session(connection):
    """One bounded Streamable HTTP session to an administrator-registered endpoint."""
    headers = {"Accept": "application/json, text/event-stream"}
    if auth := connection.authorization.get_secret_value():
        headers["Authorization"] = auth
    endpoint = connection.endpoint.get_secret_value()
    async with asyncio.timeout(12):
        async with httpx.AsyncClient(timeout=3, follow_redirects=False, trust_env=False) as client:
            async def rpc(method, params=None, rid=None):
                payload = {"jsonrpc": "2.0", "method": method}
                if params is not None:
                    payload["params"] = params
                if rid is not None:
                    payload["id"] = rid
                async with client.stream("POST", endpoint, headers=headers, json=payload) as response:
                    if response.status_code not in (200, 202, 204):
                        raise ValueError("HTTP failure")
                    if session := response.headers.get("Mcp-Session-Id"):
                        headers["Mcp-Session-Id"] = session
                    if rid is None:
                        return None
                    size = 0
                    if "text/event-stream" in response.headers.get("content-type", ""):
                        data = []
                        async for line in response.aiter_lines():
                            size += len(line)
                            if size > 1048576:
                                raise ValueError("response too large")
                            if line.startswith("data:"):
                                data.append(line[5:].lstrip())
                            elif not line and data:
                                event = json.loads("\n".join(data))
                                data = []
                                if isinstance(event, dict) and event.get("id") == rid:
                                    return event["result"]
                        raise ValueError("missing response")
                    body = bytearray()
                    async for chunk in response.aiter_bytes(chunk_size=8192):
                        body.extend(chunk)
                        if len(body) > 1048576:
                            raise ValueError("response too large")
                    event = json.loads(body)
                    if not isinstance(event, dict) or event.get("id") != rid:
                        raise ValueError("unexpected response")
                    return event["result"]

            try:
                init = await rpc("initialize", {"protocolVersion": "2025-06-18",
                    "capabilities": {}, "clientInfo": {"name": "OmniDuplex Console", "version": "1"}}, 1)
                version = init["protocolVersion"]
                if version not in ("2025-03-26", "2025-06-18", "2025-11-25"):
                    raise ValueError("unsupported protocol")
                headers["MCP-Protocol-Version"] = version
                await rpc("notifications/initialized")
                yield rpc
            finally:
                if "Mcp-Session-Id" in headers:
                    try:
                        async with client.stream("DELETE", endpoint, headers=headers):
                            pass
                    except httpx.HTTPError:
                        pass


async def list_remote_tools(rpc, label):
    tools = {}
    cursor = None
    for i in range(8):
        page = await rpc("tools/list", {"cursor": cursor} if cursor else {}, i + 2)
        if not isinstance(page, dict) or not isinstance(page.get("tools"), list):
            raise ValueError("invalid tool catalog")
        for item in page["tools"]:
            if not isinstance(item, dict):
                raise ValueError("invalid tool")
            name = item.get("name")
            if isinstance(name, str) and NAME.fullmatch(name) and len(label) + 2 + len(name) <= 64:
                if name in tools:
                    raise ValueError("duplicate tool name")
                tools[name] = item
            if len(tools) > 500:
                raise ValueError("too many tools")
        cursor = page.get("nextCursor")
        if not cursor:
            return tools
        if not isinstance(cursor, str) or len(cursor) > 4096:
            raise ValueError("invalid cursor")
    raise ValueError("too many pages")


async def discover_tools(connection, label):
    async with mcp_session(connection) as rpc:
        return sorted(await list_remote_tools(rpc, label))


def mcp_router(cfg, database, current, admin):
    api = APIRouter()

    def record(db, actor, action, target):
        db.add(Audit(actor_id=actor.id, user_id=actor.id, action=action,
                     after=target, request_id=secrets.token_hex(16)))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "mcp_conflict") from None

    def server(db, actor, sid):
        row = db.scalar(select(McpServer).where(McpServer.id == sid,
                        McpServer.issuer == actor.issuer).with_for_update())
        if not row:
            raise HTTPException(404, "mcp_missing")
        return row

    def check(row, version):
        if row.version != version:
            raise HTTPException(409, "mcp_stale")

    def view(db, row):
        tools = db.scalars(select(McpTool).where(McpTool.server_id == row.id).order_by(McpTool.name)).all()
        count = db.scalar(select(func.count(func.distinct(AppMcpGrant.app_id))).select_from(AppMcpGrant).join(
            McpTool, McpTool.id == AppMcpGrant.tool_id).where(McpTool.server_id == row.id))
        return ServerView(id=row.id, name=row.name, label=row.label,
            enabled=row.enabled, version=row.version, configured=bool(row.endpoint),
            endpoint_host=urlsplit(row.endpoint).netloc if row.endpoint else "",
            has_authorization=bool(row.authorization),
            tools=[ToolView(id=t.id, name=t.name, enabled=t.enabled) for t in tools], app_count=count)

    @api.get("/api/admin/mcp")
    def catalog(actor: User = Depends(admin), db: Session = Depends(database)) -> Catalog:
        rows = db.scalars(select(McpServer).where(McpServer.issuer == actor.issuer).order_by(McpServer.name)).all()
        return Catalog(executor_enabled=cfg.mcp_executor_enabled, servers=[view(db, r) for r in rows])

    @api.post("/api/admin/mcp", status_code=201)
    def create(value: ServerInput, actor: User = Depends(admin), db: Session = Depends(database)) -> ServerView:
        connection = validated_connection(value.endpoint, value.authorization or "")
        row = McpServer(id="mc_" + uuid4().hex, issuer=actor.issuer,
            name=value.name, label=value.label, enabled=value.enabled,
            endpoint=connection.endpoint.get_secret_value(),
            authorization=connection.authorization.get_secret_value())
        db.add(row)
        record(db, actor, "mcp.create", row.id)
        return view(db, row)

    @api.patch("/api/admin/mcp/{sid}")
    def edit(sid: str, value: ServerEdit, actor: User = Depends(admin), db: Session = Depends(database)) -> ServerView:
        row = server(db, actor, sid)
        check(row, value.version)
        endpoint = row.endpoint if value.endpoint is None else value.endpoint
        authorization = row.authorization if value.authorization is None else value.authorization
        if endpoint:
            validated_connection(endpoint, authorization)
        elif value.enabled or value.authorization is not None:
            raise HTTPException(422, "mcp_connection_missing")
        if (endpoint, authorization, value.label) != (row.endpoint, row.authorization, row.label):
            # A different endpoint or identity may expose different tools. Never carry over grants.
            db.execute(delete(McpTool).where(McpTool.server_id == row.id))
        row.name, row.label, row.enabled = value.name, value.label, value.enabled
        row.endpoint, row.authorization = endpoint, authorization
        row.version += 1
        record(db, actor, "mcp.update", row.id)
        return view(db, row)

    @api.delete("/api/admin/mcp/{sid}", status_code=204)
    def remove(sid: str, version: int = Query(ge=1), actor: User = Depends(admin), db: Session = Depends(database)):
        row = server(db, actor, sid)
        check(row, version)
        db.delete(row)
        record(db, actor, "mcp.delete", sid)

    @api.post("/api/admin/mcp/{sid}/discover")
    def discover(sid: str, actor: User = Depends(admin), db: Session = Depends(database)) -> ServerView:
        row = server(db, actor, sid)
        if not row.endpoint or not row.enabled:
            raise HTTPException(409, "mcp_connection_missing")
        connection = stored_connection(row)
        version, label = row.version, row.label
        db.rollback()
        try:
            names = asyncio.run(discover_tools(connection, label))
        except Exception:
            raise HTTPException(502, "mcp_discovery_failed") from None
        row = server(db, actor, sid)
        check(row, version)
        existing = {t.name: t for t in db.scalars(select(McpTool).where(McpTool.server_id == sid))}
        for name, tool in existing.items():
            if name not in names:
                db.delete(tool)
        for name in names:
            if name not in existing:
                db.add(McpTool(id="mt_" + uuid4().hex, server_id=sid, name=name, enabled=False))
        row.version += 1
        record(db, actor, "mcp.discover", sid)
        return view(db, row)

    @api.patch("/api/admin/mcp/{sid}/tools")
    def allow(sid: str, value: Allowlist, actor: User = Depends(admin), db: Session = Depends(database)) -> ServerView:
        row = server(db, actor, sid)
        check(row, value.version)
        tools = db.scalars(select(McpTool).where(McpTool.server_id == sid)).all()
        selected = set(value.tool_ids)
        if not selected <= {t.id for t in tools}:
            raise HTTPException(422, "mcp_invalid_tools")
        for t in tools:
            t.enabled = t.id in selected
            if not t.enabled:
                db.execute(delete(AppMcpGrant).where(AppMcpGrant.tool_id == t.id))
        row.version += 1
        record(db, actor, "mcp.allowlist", sid)
        return view(db, row)

    def app(db, actor, aid):
        if actor.status != "active":
            raise HTTPException(403, "approval_required")
        row = db.scalar(select(Application).where(Application.id == aid,
                        Application.owner_id == actor.id).with_for_update())
        if not row:
            raise HTTPException(404, "app_missing")
        return row

    def app_view(db, actor, row):
        granted = set(db.scalars(select(AppMcpGrant.tool_id).where(AppMcpGrant.app_id == row.id)))
        tools = db.execute(select(McpTool, McpServer).join(McpServer, McpServer.id == McpTool.server_id)
                           .where(McpServer.issuer == actor.issuer, McpTool.enabled)
                           .order_by(McpServer.name, McpTool.name))
        return AppTools(executor_enabled=cfg.mcp_executor_enabled and row.model in ('cascade-local', 'cascade-api', 'aura'), version=row.version, tools=[
            AppTool(id=t.id, name=s.label + "__" + t.name, server=s.name,
                    available=s.enabled and bool(s.endpoint),
                    selected=t.id in granted)
            for t, s in tools if t.id in granted or (s.enabled and bool(s.endpoint))])

    @api.get("/api/me/apps/{aid}/mcp")
    def application_tools(aid: str, actor: User = Depends(current), db: Session = Depends(database)) -> AppTools:
        return app_view(db, actor, app(db, actor, aid))

    @api.patch("/api/me/apps/{aid}/mcp")
    def select_tools(aid: str, value: Selection, actor: User = Depends(current), db: Session = Depends(database)) -> AppTools:
        row = app(db, actor, aid)
        check(row, value.version)
        if row.model == "minicpm-o":
            raise HTTPException(409, "mcp_unsupported")
        available = app_view(db, actor, row)
        selected = set(value.tool_ids)
        if not selected <= {t.id for t in available.tools if t.available or t.selected}:
            raise HTTPException(422, "mcp_invalid_tools")
        db.execute(delete(AppMcpGrant).where(AppMcpGrant.app_id == aid))
        for tid in selected:
            db.add(AppMcpGrant(app_id=aid, tool_id=tid))
        row.version += 1
        record(db, actor, "app.mcp.update", aid)
        return app_view(db, actor, row)

    return api
