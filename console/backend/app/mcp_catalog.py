"""Encrypted MCP connections, scoped grants and administrator diagnostics."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import re
import secrets
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .apps import shared_application
from .config import McpConnection
from .models import AppMcpGrant, Application, Audit, McpServer, McpTool, User
from .provider_credentials import CredentialError, decrypt, encrypt, existing_credentials
from .access import lock_access
from .credential_preview import authorization_preview, contains_mask, endpoint_preview
from .mcp_metadata import connection_redactor, discover_icon, tool_metadata

NAME = re.compile(r"^[A-Za-z0-9_-]+$")


class ServerMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9_-]+$")
    enabled: bool = True
    owner_id: int | None = Field(default=None, ge=1, le=2147483647, strict=True)


class ServerRename(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1, strict=True)


class ServerInput(ServerMetadata):
    label: str = Field(min_length=1, max_length=24, pattern=r"^[a-z0-9_-]+$")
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
    app_count: int | None = None
    description: str | None = None
    schema_json: str | None = None


class ServerView(ServerMetadata):
    id: str
    version: int
    configured: bool
    endpoint_host: str
    has_authorization: bool
    endpoint_preview: str | None = None
    authorization_preview: str | None = None
    icon_data: str | None = None
    discovered_at: datetime | None = None
    tools: list[ToolView]
    app_count: int


class Catalog(BaseModel):
    executor_enabled: bool
    servers: list[ServerView]


class McpInspectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    arguments_json: str | None = Field(default=None, max_length=16384)
    confirm: bool = False


class McpInspection(BaseModel):
    name: str
    description: str
    schema_json: str
    status: str
    elapsed_ms: int
    result_json: str | None = None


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
    icon_data: str | None = None


class AppTools(BaseModel):
    executor_enabled: bool
    version: int
    tools: list[AppTool]


def validated_connection(endpoint, authorization):
    try:
        if contains_mask(endpoint) or contains_mask(authorization or ""):
            raise ValueError("Masked preview is not a credential")
        return McpConnection(endpoint=endpoint, authorization=authorization)
    except ValueError:
        raise HTTPException(422, "mcp_invalid_connection") from None


def stored_connection(cfg, row):
    if not row.connection_ciphertext:
        raise CredentialError("MCP connection missing")
    try:
        raw = decrypt(cfg.provider_key_dir, row.issuer, "mcp:" + row.id, row.connection_ciphertext)
        return McpConnection.model_validate(json.loads(raw))
    except (ValueError, CredentialError):
        raise CredentialError("MCP credential unavailable") from None


def save_connection(db, cfg, row, connection):
    # Reuse the issuer key volume but bind ciphertext to a distinct MCP identity.
    existing = existing_credentials(db, row.issuer)
    endpoint = connection.endpoint.get_secret_value()
    authorization = connection.authorization.get_secret_value()
    host = urlsplit(endpoint).netloc
    if len(host) > 1024:
        raise HTTPException(422, "mcp_invalid_connection")
    try:
        row.connection_ciphertext = encrypt(cfg.provider_key_dir, row.issuer, "mcp:" + row.id,
            json.dumps({"endpoint": endpoint, "authorization": authorization}), create=not existing)
    except CredentialError:
        raise HTTPException(503, "mcp_credential_unavailable") from None
    row.endpoint_host, row.has_authorization = host, bool(authorization)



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
                rpc.server_info = init.get("serverInfo", {})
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
        remote = await list_remote_tools(rpc, label)
        info = getattr(rpc, "server_info", {})
    redact = connection_redactor(connection)
    tools = {name: tool_metadata(item, redact) for name, item in remote.items() if redact(name) == name}
    # Icon lookup is best-effort and must not invalidate a successful tool listing.
    icon = await discover_icon(connection, info)
    return tools, icon


def mcp_router(cfg, database, current, admin):
    api = APIRouter()

    def check_label(db, actor, label, previous=None):
        if label == previous:
            return  # Legacy labels remain valid until explicitly changed.
        if not re.fullmatch(r"[a-z0-9_-]{1,24}", label):
            raise HTTPException(422, "mcp_invalid_label")
        if db.scalar(select(McpServer.id).where(McpServer.issuer == actor.issuer, McpServer.label == label)):
            raise HTTPException(409, "mcp_duplicate_label")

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

    def view(db, row, *, credentials=True):
        tools = db.scalars(select(McpTool).where(McpTool.server_id == row.id).order_by(McpTool.name)).all()
        count = db.scalar(select(func.count(func.distinct(AppMcpGrant.app_id))).select_from(AppMcpGrant).join(
            McpTool, McpTool.id == AppMcpGrant.tool_id).where(McpTool.server_id == row.id))
        counts = dict(db.execute(select(AppMcpGrant.tool_id, func.count(AppMcpGrant.app_id))
            .join(McpTool, McpTool.id == AppMcpGrant.tool_id)
            .where(McpTool.server_id == row.id).group_by(AppMcpGrant.tool_id)).all())
        endpoint_mask, authorization_mask = None, None
        if credentials and row.connection_ciphertext:
            try:
                connection = stored_connection(cfg, row)
                endpoint_mask = endpoint_preview(connection.endpoint.get_secret_value())
                authorization_mask = authorization_preview(connection.authorization.get_secret_value())
            except CredentialError:
                # Catalog remains usable even when the issuer key volume is unavailable.
                endpoint_mask = (row.endpoint_host + "/******") if row.endpoint_host else None
                authorization_mask = "********" if row.has_authorization else None
        return ServerView(id=row.id, name=row.name, label=row.label, owner_id=None,
            enabled=row.enabled, version=row.version, configured=bool(row.connection_ciphertext),
            endpoint_host=row.endpoint_host if credentials else "", has_authorization=credentials and row.has_authorization,
            endpoint_preview=endpoint_mask, authorization_preview=authorization_mask,
            icon_data=row.icon_data, discovered_at=row.discovered_at,
            tools=[ToolView(id=t.id, name=t.name, enabled=t.enabled, app_count=counts.get(t.id, 0),
                description=t.description, schema_json=t.schema_json) for t in tools], app_count=count)

    def require_global(value):
        # Keep the optional wire field for old clients, but no private registrations.
        if value.owner_id is not None:
            raise HTTPException(422, "mcp_global_only")

    def load_connection(row):
        try:
            return stored_connection(cfg, row)
        except CredentialError:
            raise HTTPException(503, "mcp_credential_unavailable") from None

    def active(actor: User = Depends(current)):
        if actor.status != "active":
            raise HTTPException(403, "approval_required")
        return actor

    @api.get("/api/me/mcp")
    def shared_catalog(actor: User = Depends(active), db: Session = Depends(database)) -> Catalog:
        rows = db.scalars(select(McpServer).where(McpServer.issuer == actor.issuer).order_by(McpServer.name)).all()
        return Catalog(executor_enabled=cfg.mcp_executor_enabled, servers=[view(db, r, credentials=False) for r in rows])

    @api.patch("/api/me/mcp/{sid}")
    def rename(sid: str, value: ServerRename, actor: User = Depends(active), db: Session = Depends(database)) -> ServerView:
        row = server(db, actor, sid)
        check(row, value.version)
        row.name = value.name
        row.version += 1
        record(db, actor, "mcp.update", row.id)
        return view(db, row, credentials=False)

    @api.get("/api/admin/mcp")
    def catalog(actor: User = Depends(admin), db: Session = Depends(database)) -> Catalog:
        rows = db.scalars(select(McpServer).where(McpServer.issuer == actor.issuer).order_by(McpServer.name)).all()
        return Catalog(executor_enabled=cfg.mcp_executor_enabled, servers=[view(db, r) for r in rows])

    @api.post("/api/admin/mcp", status_code=201)
    def create(value: ServerInput, actor: User = Depends(admin), db: Session = Depends(database)) -> ServerView:
        lock_access(db)
        connection = validated_connection(value.endpoint, value.authorization or "")
        require_global(value)
        check_label(db, actor, value.label)
        row = McpServer(id="mc_" + uuid4().hex, issuer=actor.issuer,
            name=value.name, label=value.label, enabled=value.enabled, owner_id=None)
        save_connection(db, cfg, row, connection)
        db.add(row)
        record(db, actor, "mcp.create", row.id)
        return view(db, row)

    @api.patch("/api/admin/mcp/{sid}")
    def edit(sid: str, value: ServerEdit, actor: User = Depends(admin), db: Session = Depends(database)) -> ServerView:
        lock_access(db)
        row = server(db, actor, sid)
        check(row, value.version)
        require_global(value)
        check_label(db, actor, value.label, row.label)
        connection_changed = False
        if value.endpoint is not None or value.authorization is not None:
            old = load_connection(row) if row.connection_ciphertext else None
            old_endpoint = old.endpoint.get_secret_value() if old else ""
            old_auth = old.authorization.get_secret_value() if old else ""
            endpoint = old_endpoint if value.endpoint is None else value.endpoint
            authorization = old_auth if value.authorization is None else value.authorization
            if endpoint != old_endpoint and old_auth and value.authorization is None:
                raise HTTPException(422, "mcp_authorization_required_for_endpoint_change")
            connection = validated_connection(endpoint, authorization)
            connection_changed = (endpoint, authorization) != (old_endpoint, old_auth)
            if connection_changed:
                save_connection(db, cfg, row, connection)
        elif not row.connection_ciphertext and value.enabled:
            raise HTTPException(422, "mcp_connection_missing")
        if connection_changed or value.label != row.label:
            db.execute(delete(McpTool).where(McpTool.server_id == row.id))
            row.discovered_at = None
        if connection_changed:
            row.icon_data = None
        row.name, row.label, row.enabled, row.owner_id = value.name, value.label, value.enabled, None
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
        if not row.connection_ciphertext or not row.enabled:
            raise HTTPException(409, "mcp_connection_missing")
        connection = load_connection(row)
        version, label = row.version, row.label
        db.rollback()
        try:
            metadata, icon = asyncio.run(discover_tools(connection, label))
        except Exception:
            raise HTTPException(502, "mcp_discovery_failed") from None
        live_actor = db.scalar(select(User).where(User.id == actor.id, User.issuer == actor.issuer,
            User.status == 'active', User.role == 'admin'))
        if live_actor is None:
            raise HTTPException(403, 'admin_required')
        row = server(db, actor, sid)
        check(row, version)
        existing = {t.name: t for t in db.scalars(select(McpTool).where(McpTool.server_id == sid))}
        for name, tool in existing.items():
            if name not in metadata:
                db.delete(tool)
        for name, (description, schema_json) in metadata.items():
            tool = existing.get(name)
            if tool is None:
                tool = McpTool(id="mt_" + uuid4().hex, server_id=sid, name=name, enabled=True)
                db.add(tool)
            tool.description, tool.schema_json = description, schema_json
        row.discovered_at = datetime.now(timezone.utc)
        if icon is not None:
            row.icon_data = icon
        row.version += 1
        record(db, actor, "mcp.discover", sid)
        return view(db, row)

    @api.patch("/api/me/mcp/{sid}/tools")
    def shared_allow(sid: str, value: Allowlist, actor: User = Depends(active), db: Session = Depends(database)) -> ServerView:
        return update_allowlist(db, actor, sid, value, credentials=False)

    @api.patch("/api/admin/mcp/{sid}/tools")
    def allow(sid: str, value: Allowlist, actor: User = Depends(admin), db: Session = Depends(database)) -> ServerView:
        return update_allowlist(db, actor, sid, value, credentials=True)

    def update_allowlist(db, actor, sid, value, *, credentials):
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
        return view(db, row, credentials=credentials)

    @api.post("/api/admin/mcp/{sid}/tools/{tid}/inspect")
    def inspect(sid: str, tid: str, value: McpInspectInput, actor: User = Depends(admin),
                db: Session = Depends(database)) -> McpInspection:
        row = server(db, actor, sid)
        check(row, value.version)
        if not row.connection_ciphertext or not row.enabled:
            raise HTTPException(409, "mcp_connection_missing")
        tool = db.scalar(select(McpTool).where(McpTool.id == tid, McpTool.server_id == sid))
        if not tool:
            raise HTTPException(404, "mcp_tool_missing")
        args = None
        if value.arguments_json is not None:
            if not value.confirm:
                raise HTTPException(422, "mcp_test_confirmation_required")
            try:
                args = json.loads(value.arguments_json)
                if not isinstance(args, dict) or len(json.dumps(args, allow_nan=False).encode()) > 16384:
                    raise ValueError
            except (ValueError, RecursionError, UnicodeError):
                raise HTTPException(422, "mcp_invalid_arguments") from None
        connection = load_connection(row)
        label, name, version = row.label, tool.name, row.version
        redact = connection_redactor(connection)

        def recheck():
            # Verify both role and route again after network IO.
            live_actor = db.scalar(select(User).where(User.id == actor.id, User.issuer == actor.issuer,
                User.status == "active", User.role == "admin"))
            current_row = server(db, actor, sid)
            check(current_row, version)
            if live_actor is None or not current_row.enabled or not db.scalar(select(McpTool.id).where(
                    McpTool.id == tid, McpTool.server_id == sid, McpTool.name == name)):
                raise HTTPException(409, "mcp_stale")
            db.rollback()

        db.rollback()
        started = monotonic()

        async def run():
            async with mcp_session(connection) as rpc:
                remote = (await list_remote_tools(rpc, label)).get(name)
                if not remote:
                    raise HTTPException(409, "mcp_tool_missing")
                schema = remote.get("inputSchema")
                if not isinstance(schema, dict) or schema.get("type") != "object":
                    raise ValueError("invalid schema")
                schema_json = json.dumps(schema, ensure_ascii=True, allow_nan=False, indent=2)
                if len(schema_json.encode()) > 16384:
                    raise ValueError("schema too large")
                description = remote.get("description")
                description = description[:4000] if isinstance(description, str) else ""
                result = None
                status = "schema"
                if args is not None:
                    recheck()
                    # Intent is committed before dispatch; never retry a side-effecting test.
                    record(db, actor, "mcp.test.request", sid + "/" + tid)
                    recheck()
                    response = await rpc("tools/call", {"name": name, "arguments": args}, 100)
                    if not isinstance(response, dict):
                        raise ValueError("invalid tool result")
                    result = json.dumps(response, ensure_ascii=True, allow_nan=False, indent=2)
                    if len(result.encode()) > 65536:
                        raise ValueError("result too large")
                    status = "tool_error" if response.get("isError") else "completed"
                return McpInspection(name=name, description=redact(description),
                    schema_json=redact(schema_json), result_json=redact(result) if result is not None else None,
                    status=status, elapsed_ms=round((monotonic() - started) * 1000))

        try:
            output = asyncio.run(run())
            recheck()
        except HTTPException:
            db.rollback()
            if args is not None:
                record(db, actor, "mcp.test.failed", sid + "/" + tid)
            raise
        except Exception:
            db.rollback()
            if args is not None:
                record(db, actor, "mcp.test.failed", sid + "/" + tid)
            raise HTTPException(502, "mcp_inspection_failed") from None
        if args is not None:
            record(db, actor, "mcp.test." + output.status, sid + "/" + tid)
        return output

    def app_view(db, actor, row, lock_servers=False):
        granted = set(db.scalars(select(AppMcpGrant.tool_id).where(AppMcpGrant.app_id == row.id)))
        query = (select(McpTool, McpServer).join(McpServer, McpServer.id == McpTool.server_id)
                 .where(McpServer.issuer == actor.issuer, McpTool.enabled)
                 .order_by(McpServer.name, McpTool.name))
        if lock_servers:
            query = query.with_for_update(of=McpServer)
        tools = db.execute(query)
        return AppTools(executor_enabled=cfg.mcp_executor_enabled and row.model in ("cascade", 'aura'), version=row.version, tools=[
            AppTool(id=t.id, name=s.label + "__" + t.name, server=s.name,
                    available=s.enabled and bool(s.connection_ciphertext),
                    selected=t.id in granted, icon_data=s.icon_data if t.id in granted else None)
            for t, s in tools if t.id in granted or (s.enabled and bool(s.connection_ciphertext))])

    @api.get("/api/me/apps/{aid}/mcp")
    def application_tools(aid: str, actor: User = Depends(active), db: Session = Depends(database)) -> AppTools:
        return app_view(db, actor, shared_application(db, actor, aid, lock=True))

    @api.patch("/api/me/apps/{aid}/mcp")
    def select_tools(aid: str, value: Selection, actor: User = Depends(active), db: Session = Depends(database)) -> AppTools:
        row = shared_application(db, actor, aid, lock=True)
        check(row, value.version)
        if row.model == "minicpm-o":
            raise HTTPException(409, "mcp_unsupported")
        available = app_view(db, actor, row, lock_servers=True)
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
