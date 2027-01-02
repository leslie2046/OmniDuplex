import asyncio
from time import monotonic
import json
import logging
from contextlib import suppress
from dataclasses import dataclass, field, replace
from urllib.parse import urlencode
from uuid import uuid4

from anyio import CancelScope
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import Engine, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosedOK, WebSocketException

from .access import digest, lock_access, now
from .api_binding import MANAGED_REF, Binding, RouteValidation, is_local, resolve
from .api_route_proof import attach, ASR_ROUTE_FIELD, ASR_ACK_FIELD
from .asr_binding import resolve_asr, recheck_asr
from .asr_parameters import is_stream_model, local_asr_model, validated_parameters, validated_local_asr
from .api_route_proof import LOCAL_ASR_PROOF, LOCAL_ASR_ACK
from types import SimpleNamespace
from .api_route_proof import attach_tts, TTS_ACK_FIELD
from .tts_catalog import TTSChoice, adapter_for, choice, resolve_tts, recheck_tts, validate_choice
from .config import Settings
from . import cluster_gateway as cluster
from .mcp_relay import McpRelay
from .lifecycle import reserve, renew, RENEW_SECONDS
from .models import ApiKey, Application, LoginSession, ModelProvider, ProviderModel, RealtimeSession, User
from .protocol import (
    LLM_ACK_FIELD, LOCAL_MODELS_FIELD, NATIVE_MODELS, SEMANTIC_INTERRUPT, native_event, parse_event, to_public,
)
from .playground_modes import ERROR as PLAYGROUND_OUTPUT_ERROR, UPDATE as PLAYGROUND_OUTPUT_UPDATE, PlaygroundModes
from .session_history import confirm_local_models, confirm_local_parameters, snapshot
from .session_activity import SDK_DEFAULT_USER, SDK_USER_HEADER, SDK_USER_PATTERN
from .performance import ASR_OBSERVATION_EVENT, PLAYBACK_EVENT, SEMANTIC_PREFLIGHT_EVENT, TraceWriter
from .realtime import consume_ticket
from .service_defaults import configured_defaults
from .model_schema import ModelProfile, model_profile, validate_sampling_values
from .session_defaults import SEMANTIC_APP_POLICY, SessionPolicy, semantic_route_supported
from .service_maintenance import paused
from .route_identity import route_ref, route_leases
from .shared_session import SharedSession
from .direct_speech import PREFIX as SPEECH_PREFIX, SpeechLane
from .tool_io import ToolIOWriter
from .stage_io import PROOF_FIELD, Writer as StageIOWriter, extract_private, has_private, proof as stage_io_proof
from .gateway_routing import choose
from .wire_profile import WireProfile, RETIRED_EVENTS, REASONING_PREFIX, ReasoningLane
from .gateway_hotpath import GatewayHotPath
from .e2e_session import MODEL as E2E_MODEL, VoiceSession, validate_defaults as validate_e2e_defaults

CHECK_INTERVAL = 1.0
AUTH_TIMEOUT = 5.0
logger = logging.getLogger("uvicorn.error")
# Expose only stable Gateway-owned categories to authenticated Playground
# connections. Never surface exceptions, provider text or addressing details.
BROWSER_CLOSE_REASONS = frozenset({
    "asr_route_unconfirmed", "authorization_error", "invalid_frame", "unsupported_local_tts_instructions", "lease_expired",
    "llm_route_unconfirmed", "revoked", "semantic_interrupt_unavailable",
    "tts_route_unconfirmed", "upstream_closed", "upstream_error",
    "playground_turn_unconfirmed", "playground_turn_unavailable",
})


class ServiceUnderMaintenance(Exception):
    pass


class NoHealthyInstance(Exception):
    pass


class CapacityExhausted(Exception):
    pass


class FixedUpstream(connect):
    def process_redirect(self, exc):
        # Never follow a redirect away from the configured inference service.
        return exc


@dataclass(frozen=True)
class Grant:
    id: str
    user_id: int
    app_id: str
    version: int
    model: str
    upstream: str = field(repr=False)
    key_id: str | None
    session_digest: str | None = field(repr=False)
    defaults: dict = field(default_factory=dict, repr=False)
    binding: Binding | None = field(default=None, repr=False)
    asr_binding: Binding | None = field(default=None, repr=False)
    tts_binding: Binding | None = field(default=None, repr=False)
    tts_parameters: dict = field(default_factory=dict, repr=False)
    tts_profile: tuple[TTSChoice, str] | None = field(default=None, repr=False)
    key_generation: int = 0
    browser_user_id: int | None = None
    llm_profile: ModelProfile | None = field(default=None, repr=False)
    asr_validation: RouteValidation | None = field(default=None, repr=False)
    tts_validation: RouteValidation | None = field(default=None, repr=False)
    cluster_channel: cluster.Channel | None = field(default=None, repr=False)
    native_allocation: dict | None = field(default=None, repr=False)


def active_apps(cfg):
    return select(Application).join(User, Application.owner_id == User.id).where(
        Application.enabled, Application.model.in_(NATIVE_MODELS),
        User.issuer == cfg.oidc_issuer)


def with_key(query):
    return query.join(ApiKey, ApiKey.app_id == Application.id).where(
        ApiKey.enabled, ApiKey.revoked_at.is_(None), or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now()))


def authorize(engine, cfg, socket, *, channel=None):
    params = socket.query_params
    models = params.getlist("model")
    try:
        WireProfile.from_query(params)
    except ValueError:
        return None
    if set(params) - {"model", "protocol", "diagnostics"} or len(models) > 1 or (models and models[0] not in NATIVE_MODELS):
        return None
    headers = socket.headers.getlist("authorization")
    identities = socket.headers.getlist(SDK_USER_HEADER)
    if identities and (not headers or len(identities) != 1 or not SDK_USER_PATTERN.fullmatch(identities[0])):
        return None
    sdk_user_id = identities[0] if identities else SDK_DEFAULT_USER
    sid = key_id = browser_user_id = None
    key_generation = 0
    with Session(engine) as db, db.begin():
        if headers:
            if len(headers) != 1 or "origin" in socket.headers:
                return None
            scheme, _, secret = headers[0].partition(" ")
            if scheme.lower() != "bearer" or not secret.startswith("od_sk_"):
                return None
            lock_access(db)
            row = db.execute(with_key(active_apps(cfg)).add_columns(ApiKey.id, ApiKey.generation)
                             .where(ApiKey.digest == digest(secret))).one_or_none()
            if not row:
                return None
            app, key_id, key_generation = row
        else:
            ticket = consume_ticket(db, cfg, socket)
            if not ticket:
                return None
            app, browser_user_id = ticket.app, ticket.actor_id
            sid = digest(socket.cookies[cfg.cookie("session")])
        binding = resolve(db, cfg, app) if app.model == 'cascade' else None
        if app.model == E2E_MODEL and (app.provider_model_id or app.asr_model_id or app.tts_model_id or app.tts_parameters):
            db.rollback()
            return None
        if (models and models[0] != app.model) or (app.provider_model_id is not None and binding is None):
            db.rollback()
            return None
        asr_validation, tts_validation = [], []
        asr = resolve_asr(db, cfg, app, binding, observe_validation=asr_validation.append) if app.asr_model_id else None
        if app.asr_model_id and asr is None:
            db.rollback()
            return None
        tts = resolve_tts(db, cfg, app, binding, observe_validation=tts_validation.append)
        if app.tts_model_id and tts is None:
            db.rollback()
            return None
        tts_profile = None
        if tts:
            m, p = db.get(ProviderModel, tts.id), db.get(ModelProvider, tts.provider_id)
            tts_profile = (choice(db, m, p), adapter_for(p.preset_id, m.model_id))
        if paused(db,cfg,app.model):
            raise ServiceUnderMaintenance()
        upstream,error=choose(db,cfg,app.model,binding)
        if error=="service_maintenance":
            raise ServiceUnderMaintenance()
        if error=="no_healthy_instance":
            raise NoHealthyInstance()
        if not upstream:
            db.rollback()
            return None
        # Both authentication paths already hold lock_access until the
        # session insert commits. Reserve the shared slot in that transaction.
        if (cfg.shared_cascade and app.model == "cascade"
                and route_leases(db, cfg, upstream) >= cfg.shared_cascade_max_sessions):
            raise CapacityExhausted()
        if app.model == E2E_MODEL and route_leases(db, cfg, upstream) >= cfg.e2e_max_sessions:
            raise CapacityExhausted()
        if cluster.key(cfg, app.model):
            if channel is None:
                raise cluster.OfferRequired(app.model)
            if channel.pipeline != app.model or upstream != cfg.upstream_for(app.model):
                raise cluster.Rejected()
        elif channel is not None or cluster.PROBE_HEADER in socket.headers:
            raise cluster.Rejected()
        deadline = reserve(db, cfg)
        if deadline is None:
            raise CapacityExhausted()  # Roll back ticket consumption; no upstream connected.
        llm_profile = None
        p = m = None
        if binding is not None and not is_local(binding):
            p = db.get(ModelProvider, binding.provider_id)
            m = db.get(ProviderModel, binding.id)
            if (p is None or m is None or p.issuer != cfg.oidc_issuer or not p.enabled
                    or not m.enabled or m.provider_id != p.id or m.kind != "llm"
                    or p.version != binding.provider_version or m.version != binding.model_version
                    or m.model_id != binding.model_id):
                db.rollback()
                return None
            llm_profile = model_profile(p.preset_id, m.model_id, thinking=m.enable_thinking)
        app_thinking = app.session_defaults.get("llm_thinking_parameters")
        thinking_override = app_thinking.get("enable_thinking") if isinstance(app_thinking, dict) else None
        # Preserve the legacy default resolution path for applications with
        # no explicit toggle. False is a real override, not absence.
        if type(thinking_override) is bool:
            defaults = configured_defaults(cfg, db, app.model, binding, thinking_override=thinking_override)
        else:
            defaults = configured_defaults(cfg, db, app.model, binding)
        defaults.update(app.session_defaults)
        if app.model == E2E_MODEL:
            try:
                validate_e2e_defaults(defaults)
            except ValueError:
                db.rollback()
                return None
        # Reject stale/unsupported parameter snapshots before opening the route.
        asr_values = defaults.get("asr_parameters") or {}
        try:
            from omniduplex_native.llm_thinking_profiles import profile_for, validate_overrides
            thinking_values = validate_overrides(
                profile_for(p.preset_id, m.model_id) if p and m else None,
                defaults.get("llm_thinking_parameters"), m.enable_thinking if m else None)
            if llm_profile is not None:
                if thinking_values:
                    llm_profile = model_profile(p.preset_id, m.model_id,
                                                thinking=thinking_values.get("enable_thinking", m.enable_thinking))
                validate_sampling_values(llm_profile, defaults)
            if asr and is_stream_model(asr.model_id):
                validated_parameters(asr.model_id, asr_values)
            elif not asr and asr_values:
                if app.model != "cascade" or len(cfg.cascade_route_secret.get_secret_value().encode()) < 32:
                    raise ValueError("local ASR options unavailable")
                validated_local_asr(asr_values)
            elif asr_values:
                raise ValueError("ASR options unavailable")
        except ValueError:
            db.rollback()
            return None
        if defaults.get("output_audio") is False and defaults.get("output_text") is False:
            # Legacy app disabling one modality takes precedence over an inherited off switch.
            defaults["output_audio" if "output_text" in app.session_defaults else "output_text"] = True
        grant = Grant("ses_" + uuid4().hex, app.owner_id, app.id, app.version, app.model, upstream, key_id, sid,
                      defaults, binding, asr, tts, app.tts_parameters, tts_profile, key_generation=key_generation,
                      browser_user_id=browser_user_id, llm_profile=llm_profile,
                      asr_validation=asr_validation[0] if asr_validation else None,
                      tts_validation=tts_validation[0] if tts_validation else None)
        if channel is not None:
            grant = replace(grant, cluster_channel=channel, native_allocation=channel.allocate(db, cfg, grant))
        sdk_user_ref = (digest(f"realtime-sdk-user:{app.id}:{sdk_user_id}")
                        if key_id and sdk_user_id != SDK_DEFAULT_USER else None)
        db.add(RealtimeSession(id=grant.id, user_id=app.owner_id, app_id=app.id,
                               native_allocation=cluster.audit(grant),
                               browser_user_id=browser_user_id, sdk_user_ref=sdk_user_ref,
                               app_version=app.version, source="sdk" if key_id else "browser",
                               key_id=key_id, model=app.model, llm_model=binding.model_id if binding and not is_local(binding) else None,
                               provider_id=binding.provider_id if binding and not is_local(binding) else None,
                               provider_model_id=binding.id if binding and not is_local(binding) else None,
                               asr_provider_id=asr.provider_id if asr else None,
                               asr_provider_model_id=asr.id if asr else None,
                               asr_upstream_model=asr.model_id if asr else None, trace_enabled=True, mcp_trace_enabled=cfg.mcp_executor_enabled and app.model != E2E_MODEL, lease_until=deadline, route_ref=route_ref(upstream)))
        return grant


def still_authorized(engine, cfg, grant, *, check_session=False):
    query = active_apps(cfg).where(Application.id == grant.app_id,
                                   Application.version == grant.version, Application.model == grant.model,
                                   User.id == grant.user_id)
    if check_session:
        query = query.where(select(RealtimeSession.id).where(
            RealtimeSession.id == grant.id, RealtimeSession.user_id == grant.user_id,
            RealtimeSession.app_id == grant.app_id, RealtimeSession.app_version == grant.version,
            RealtimeSession.key_id == grant.key_id, RealtimeSession.browser_user_id == grant.browser_user_id,
            RealtimeSession.route_ref == route_ref(grant.upstream), RealtimeSession.ended_at.is_(None),
            RealtimeSession.lease_until > func.clock_timestamp()).exists())
    if grant.key_id:
        query = with_key(query).where(ApiKey.id == grant.key_id, ApiKey.generation == grant.key_generation)
    else:
        actor = aliased(User)
        query = query.join(LoginSession, LoginSession.digest == grant.session_digest).join(
            actor, LoginSession.user_id == actor.id).where(
            LoginSession.expires > now(), actor.id == (grant.browser_user_id or grant.user_id),
            actor.issuer == cfg.oidc_issuer, actor.status == "active")
    with Session(engine) as db:
        if not db.scalar(query.exists().select()):
            return False
        if grant.model == 'cascade':
            app = db.get(Application, grant.app_id)
            return (app is not None and (app.provider_model_id is None or grant.binding is not None)
                    and resolve(db, cfg, app) == grant.binding
                    and (not app.asr_model_id or grant.asr_binding is not None)
                    and recheck_asr(db, cfg, app, grant.binding, grant.asr_binding, grant.asr_validation)
                    and recheck_tts(db, cfg, app, grant.binding, grant.tts_binding, grant.tts_validation))
        return True


def finish(engine, grant, reason):
    values = {"ended_at": now(), "end_reason": reason, "lease_until": None}
    if getattr(grant, "cluster_channel", None):
        values["native_allocation"] = cluster.audit(grant)
    with engine.begin() as conn:
        conn.execute(update(RealtimeSession).where(RealtimeSession.id == grant.id, RealtimeSession.ended_at.is_(None))
                     .values(**values))


async def renew_lease(engine, grant):
    if not await asyncio.wait_for(asyncio.to_thread(renew, engine, grant), AUTH_TIMEOUT):
        return False
    channel = getattr(grant, "cluster_channel", None)
    return channel is None or await channel.renew()


async def relay_e2e(socket, upstream, engine, cfg, grant, wire):
    """Isolated Native continuous voice route; no cascade policy/tool execution.

    The common admission and lease lifecycle owns authentication and capacity.
    Only confirmed model-native sessions can receive audio. No public resume
    credential or private stage snapshot crosses this route.
    """
    session = VoiceSession(grant.defaults)
    confirmed = asyncio.Event()
    close_acknowledged = False
    handshake_deadline = asyncio.get_running_loop().time() + 15
    trace = TraceWriter(engine, grant.id, browser=grant.key_id is None)

    async def upload():
        while True:
            message = await socket.receive()
            if message["type"] == "websocket.disconnect":
                return "client_closed", 1000
            raw = message.get("text")
            if raw is None or len(raw) > 2**22:
                return "invalid_frame", 1008
            try:
                event = parse_event(raw)
                if has_private(event):
                    raise ValueError("private_frame")
                if event["type"] == PLAYBACK_EVENT:
                    if grant.key_id is not None:
                        raise ValueError("browser_telemetry_only")
                    trace.report_playback(event)
                    continue
                if event["type"] not in {"session.update", "session.close", "session.heartbeat"} and session.requested:
                    await asyncio.wait_for(confirmed.wait(), AUTH_TIMEOUT)
                wire.normalize_upload(event)
                payload = session.upload(event)
                if payload is not None:
                    await upstream.send(json.dumps(payload, allow_nan=False, separators=(",",":")))
            except (ValueError, RecursionError):
                return "invalid_frame", 1008
            except TimeoutError:
                return "upstream_error", 1011

    async def download():
        nonlocal close_acknowledged
        async for raw in upstream:
            if not isinstance(raw, str):
                return "upstream_error", 1011
            event = parse_event(raw)
            kind = event["type"]
            if (kind in RETIRED_EVENTS or kind.startswith(("console.performance.", REASONING_PREFIX, "omniduplex.", "response.function_call", "speech_text_buffer."))):
                continue
            item = event.get("item")
            if (isinstance(item, dict) and item.get("type") in {"function_call","function_call_output"}) or kind.startswith("mcp."):
                continue
            if kind in ("session.resumed", "session.replaced", "session.resync_required"):
                return "upstream_error", 1011
            # Native resume tokens are not Gateway credentials and must not leak.
            event.pop("resume_token", None)
            event.pop("attachment_generation", None)
            if isinstance(event.get("session"), dict):
                event["session"].pop("resume_token", None)
                event["session"].pop("_omniduplex_speech_v1", None)
                event["session"].pop("omniduplex_speech", None)
                event["session"].pop("tools", None)
            if has_private(event):
                extract_private(event)
            # Native MiniCPM stages have different meanings from Cascade
            # Stage 0/1/2. Do not publish or persist them as ASR/Judge/LLM.
            for container in (event, event.get("metadata"),
                              (event.get("response") or {}).get("metadata") if isinstance(event.get("response"), dict) else None):
                if isinstance(container, dict) and isinstance(container.get("vllm_omni"), dict):
                    container["vllm_omni"].pop("stage_metrics", None)
                    container["vllm_omni"].pop("omniduplex_request_trace", None)
            if not session.observe(event):
                continue
            if kind == "error":
                # Internal provider/runtime text may include private data.
                detail = event.get("error")
                code = detail.get("code") if isinstance(detail,dict) else None
                safe = code if code in {"capacity_exhausted","resource_exhausted","audio_idle_timeout","invalid_session"} else "native_e2e_error"
                event["error"] = {"type":"server_error","code":safe,"message":"Native voice session error"}
            raw = json.dumps(event, allow_nan=False, separators=(",",":"))
            # No ASR final clock is established on this native route. Keep
            # response lifecycle and actual output, without inventing TTFA.
            observer = trace.observe if kind.startswith(("session.", "response.")) or kind == "error" else None
            public = wire.project(to_public(raw, grant.model, observer, parsed_audio=event if kind == "response.output_audio.delta" else None), kind)
            if kind == "session.updated" and session.ready:
                confirmed.set()
            if public is not None:
                await socket.send_text(public)
            for metric in trace.drain_latency():
                if wire.wants("performance"):
                    await socket.send_json(metric)
            for row in trace.drain():
                diagnostic = trace.live_event(row)
                if wire.wants("performance"):
                    await socket.send_json(diagnostic)
            if kind == "session.closed":
                close_acknowledged = True
                return "upstream_closed", 1000
        return "upstream_closed", 1000

    async def monitor():
        loop = asyncio.get_running_loop()
        next_renewal = loop.time() + RENEW_SECONDS
        while True:
            await asyncio.sleep(CHECK_INTERVAL)
            if not confirmed.is_set() and loop.time() >= handshake_deadline:
                return "upstream_error", 1011
            try:
                if not await asyncio.wait_for(asyncio.to_thread(still_authorized, engine, cfg, grant, check_session=True), AUTH_TIMEOUT):
                    return "revoked", 1008
                if loop.time() >= next_renewal:
                    if not await renew_lease(engine, grant):
                        return "lease_expired", 1013
                    next_renewal = loop.time() + RENEW_SECONDS
            except (TimeoutError, SQLAlchemyError):
                return "authorization_error", 1011

    tasks = [asyncio.create_task(fn()) for fn in (upload, download, monitor)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return next(iter(done)).result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if not close_acknowledged:
            with suppress(Exception):
                await asyncio.wait_for(upstream.send('{"type":"session.close"}'), .5)
        await trace.close()


async def relay(socket, upstream, engine, cfg, grant, wire=None):
    if grant.model == E2E_MODEL:
        return await relay_e2e(socket, upstream, engine, cfg, grant, wire or WireProfile())
    wire = wire or WireProfile()
    hot=GatewayHotPath(wire.wants("performance") and getattr(grant,"tts_binding",None) is not None)

    # Authenticated app/session is already admitted. Display is separately
    # opt-in and never enabled for local models, unbound or unconfirmed routes.
    reasoning = ReasoningLane() if (wire.wants("reasoning") and grant.model == "cascade"
                                    and grant.binding is not None and not is_local(grant.binding)
                                    and getattr(grant.binding, "worker_route", None)) else None

    async def send_public(raw, kind):
        projected = hot.call("download_wire_projection",wire.project,raw,kind)
        if projected is not None:
            if reasoning is not None and route_update_sent and route_ready.is_set() and kind in {
                "response.created", "response.done", "output_audio_buffer.cleared",
            }:
                for terminal in reasoning.observe_public(json.loads(projected)):
                    await hot.wait("client_send", socket.send_json(terminal))
            await hot.wait("client_send",socket.send_text(projected))

    async def send_metrics():
        for metric in hot.call("trace_drain",trace.drain_latency):
            if wire.wants("performance"):
                await hot.wait("diagnostic_send",socket.send_json(metric))
        for row in hot.call("trace_drain",trace.drain):
            event = hot.call("trace_live_event",trace.live_event,row)  # Retire connection-local response refs even when not subscribed.
            if wire.wants("performance"):
                await hot.wait("diagnostic_send",socket.send_json(event))
    trace = TraceWriter(engine, grant.id, browser=grant.key_id is None,
                        provider_usage=grant.binding is not None and not is_local(grant.binding), provider_asr=grant.asr_binding is not None)
    if hot.enabled:
        trace.hotpath=hot
        if getattr(trace,"collector",None) is not None:trace.collector.hotpath=hot
    stage_secret = cfg.cascade_route_secret.get_secret_value()
    stage_io = None
    stage_io_requested = False
    policy = SessionPolicy(grant.model, grant.defaults, sdk=grant.key_id is not None)
    app_semantic_route = semantic_route_supported(cfg, grant.model, grant.upstream, grant.asr_binding)
    playground = PlaygroundModes(browser=grant.key_id is None, cascade=grant.model == "cascade", defaults=policy.defaults, turn_route=app_semantic_route)
    local_asr_values = validated_local_asr(grant.defaults.get("asr_parameters") or {}) if grant.model == "cascade" and grant.asr_binding is None else {}
    def internal_route(event):
        key = cfg.cascade_route_secret.get_secret_value()
        if grant.binding and grant.binding.worker_route:
            attach(event, grant.binding, key, llm_thinking_parameters=grant.defaults.get("llm_thinking_parameters"))
        if grant.asr_binding:
            asr_values = validated_parameters(grant.asr_binding.model_id, grant.defaults.get("asr_parameters") or {}) if is_stream_model(grant.asr_binding.model_id) else None
            attach(event, grant.asr_binding, key, field=ASR_ROUTE_FIELD, asr_parameters=asr_values)
        elif local_asr_values:
            attach(event, SimpleNamespace(worker_route="local_asr",connection_ref="asr:local",model_id=local_asr_model()), key, field=LOCAL_ASR_PROOF, asr_parameters=local_asr_values)
        extra = event["session"].get("extra_body", {})
        overrides = extra.pop("tts_parameters", None)
        if grant.tts_binding:
            values = dict(grant.tts_parameters)
            if overrides and policy.defaults.allow_override:
                values.update(overrides)
                validate_choice(*grant.tts_profile, values)
            attach_tts(event, grant.tts_binding, key, values)
        elif overrides is not None:
            raise ValueError("api_tts_binding_required")
        elif grant.model == "cascade":
            from .protocol import validate_local_tts_style
            validate_local_tts_style(extra.get("tts_instruct"))
    tool_io = ToolIOWriter(engine, cfg, grant.id) if cfg.mcp_executor_enabled else None
    if tool_io is not None and hot.enabled:tool_io.hotpath=hot
    mcp = McpRelay(engine, cfg, grant, upstream, socket, trace.enqueue, tool_io.observe) if tool_io else None
    if mcp is not None:
        mcp.diagnostics = wire.wants("mcp")
        if hot.enabled:mcp.hotpath=hot
    # A managed API Head defaults to local until the signed update is applied.
    managed = getattr(grant.binding, "connection_ref", "").startswith(MANAGED_REF)
    shared = (cfg.shared_cascade or managed or is_local(grant.binding)) and grant.model == "cascade"
    guard = SharedSession() if shared else None
    llm_route = None
    if shared:
        llm_route = grant.binding.worker_route if grant.binding and not is_local(grant.binding) else "local"
        if not llm_route:
            return "llm_route_unconfirmed", 1011
    route_ready = asyncio.Event()
    route_update_sent = False
    semantic_requested = False
    semantic_ready = asyncio.Event()
    input_ready = asyncio.Event()
    turn_ready = asyncio.Event()
    initial_parameters = None
    if grant.asr_binding is None and grant.tts_binding is None and not shared and not local_asr_values:
        route_ready.set()

    async def speech_authorized():
        try:
            return await asyncio.wait_for(asyncio.to_thread(
                still_authorized, engine, cfg, grant, check_session=True), AUTH_TIMEOUT)
        except (TimeoutError, SQLAlchemyError):
            return False

    speech = SpeechLane(grant, lambda payload: upstream.send(payload),
                        lambda event: socket.send_json(event), speech_authorized,
                        metrics=getattr(trace, "collector", None))

    async def upload():
        nonlocal route_update_sent, initial_parameters, semantic_requested, stage_io, stage_io_requested
        while True:
            message = await socket.receive()
            received_tick = monotonic()
            if message["type"] == "websocket.disconnect":
                return "client_closed", 1000
            raw = message.get("text")
            if raw is None or len(raw) > 2**22:
                return "invalid_frame", 1008
            try:
                event = hot.call("upload_json_parse",parse_event,raw)
                hot.frame("upload",event["type"])
                hot.call("upload_wire_normalize",wire.normalize_upload,event)
                if event["type"].startswith(SPEECH_PREFIX):
                    await hot.wait("upload_speech",speech.upload(event))
                    continue
                if event['type'] == PLAYBACK_EVENT:
                    if grant.key_id is not None:
                        return 'invalid_frame', 1008
                    hot.call("playback_observe",trace.report_playback,event)
                    continue  # Console-local telemetry never reaches the inference service.
                if policy.input_modalities is not None and not input_ready.is_set():
                    try:
                        await asyncio.wait_for(input_ready.wait(), AUTH_TIMEOUT)
                    except TimeoutError:
                        return "upstream_error", 1011
                if playground.turn is not None and not playground.turn_confirmed and event["type"] != "session.update":
                    try:
                        await asyncio.wait_for(turn_ready.wait(), AUTH_TIMEOUT)
                    except TimeoutError:
                        return "playground_turn_unconfirmed", 1011
                if ((semantic_requested or policy.text_policy) and not semantic_ready.is_set()
                        and event["type"] != "session.update"):
                    try:
                        await asyncio.wait_for(semantic_ready.wait(), AUTH_TIMEOUT)
                    except TimeoutError:
                        return "semantic_interrupt_unavailable", 1011
                if (grant.asr_binding or grant.tts_binding or shared or local_asr_values) and event["type"] != "session.update":
                    if not route_update_sent:
                        return "invalid_frame", 1008
                    # Old or incorrectly configured Heads must never silently
                    # recognize remote-bound application audio locally.
                    try:
                        await hot.wait("upload_route_ready",asyncio.wait_for(route_ready.wait(), AUTH_TIMEOUT))
                    except TimeoutError:
                        return ("llm_route_unconfirmed" if shared else
                                "tts_route_unconfirmed" if grant.tts_binding else "asr_route_unconfirmed"), 1011
                if guard and not mcp and not hot.call("upload_guard",guard.upload,event):
                    continue
                output_change = event["type"] == PLAYGROUND_OUTPUT_UPDATE
                if output_change:
                    event = playground.next_output(event)
                    if event["type"] == PLAYGROUND_OUTPUT_ERROR:
                        await socket.send_json(event)
                        continue
                    request_id = event["event_id"]
                else:
                    request_id = hot.call("upload_playground",playground.initial,event,already_open=route_update_sent)
                    hot.call("upload_playground",playground.validate_input,event)
                # Remote recognition is available only on the authenticated
                # managed Cascade route, from the correlated voice Playground
                # handshake. Audio stays gated on both route ACK and Judge ACK.
                managed_asr_playground = (
                    shared and playground.negotiated and playground.text is False
                    and grant.upstream == cfg.cascade_managed_upstream
                )
                initial_voice_playground = not output_change and request_id is not None and playground.text is False
                semantic_allowed = (not route_update_sent and grant.key_id is None
                                    and (grant.asr_binding is None or managed_asr_playground)
                                    and policy.defaults.allow_override
                                    and (initial_voice_playground or policy.defaults.output_audio is not False))
                def prepare_native(event):
                    nonlocal stage_io_requested
                    # A browser output-only update must retain the already
                    # admitted route and TTS options, including temporary voice
                    # overrides. The next upstream acknowledgement is still
                    # checked against the original route bindings below.
                    if not output_change:
                        internal_route(event)
                        if not route_update_sent and grant.model == "cascade" and len(stage_secret.encode()) >= 32:
                            event["session"].setdefault("extra_body", {})[PROOF_FIELD] = stage_io_proof(stage_secret)
                            stage_io_requested = True
                    playground.prepare_native(event, request_id)

                # This browser-only command was already validated against the
                # admission snapshot by next_output. The proven Native narrow
                # path must not rebuild turn settings, route or provider bindings.
                update_policy = None if output_change and playground.output_only else policy
                payload = hot.call("upload_native_validate_encode",native_event,event,grant.model,update_policy,internal_route=prepare_native, hotpath=hot,
                                       hosted_llm=grant.binding is not None and not is_local(grant.binding),
                                       llm_profile=grant.llm_profile,
                                       semantic_allowed=semantic_allowed, semantic_route=app_semantic_route,
                                       playground_voice_input=initial_voice_playground,
                                       playground_text_input=(
                                           not output_change and request_id is not None and playground.text is True
                                       ))
                if event["type"] == "session.update" and not route_update_sent:
                    semantic_requested = event["session"].get("extra_body", {}).get(SEMANTIC_INTERRUPT) is True
                    initial_parameters = snapshot(event["session"], grant)
                    route_update_sent = True
            except (ValueError, RecursionError) as error:
                if str(error) == "unsupported_local_tts_instructions":
                    return "unsupported_local_tts_instructions", 1008
                if str(error) == "playground_turn_unavailable":
                    return "playground_turn_unavailable", 1008
                if str(error) == "semantic_interrupt_route_unavailable":
                    return "semantic_interrupt_unavailable", 1011
                return "invalid_frame", 1008
            if event["type"] in ("response.create", "response.cancel", "output_audio_buffer.clear",
                                 "playback.interrupted", "session.close"):
                speech.client_event(event)
            if not mcp:
                if reasoning is not None and event["type"] in ("response.cancel", "output_audio_buffer.clear", "playback.interrupted"):
                    reasoning.cancel(event)
                if event["type"] == "conversation.item.create":
                    hot.call("trace_upload",trace.upload,event,received_tick)
                await hot.wait("upstream_send",upstream.send(payload))
                continue
            try:
                async with hot.locked("mcp_upload_lock",mcp.lock):
                    event = hot.call("upload_mcp_json_parse",json.loads,payload)
                    if guard and not hot.call("upload_guard",guard.upload,event):
                        continue
                    if await hot.wait("mcp_input",mcp.input(event)):
                        if reasoning is not None and event["type"] in ("response.cancel", "output_audio_buffer.clear", "playback.interrupted"):
                            reasoning.cancel(event)
                        if event["type"] == "conversation.item.create":
                            hot.call("trace_upload",trace.upload,event,received_tick)
                        await hot.wait("mcp_send",mcp.send(event))
                    await hot.wait("mcp_follow",mcp.maybe_follow())
            except (ValueError, RecursionError, TimeoutError):
                return "invalid_frame", 1008

    def observe_stage_io(snapshots):
        nonlocal stage_io
        if snapshots and stage_io_requested and route_update_sent and route_ready.is_set():
            if stage_io is None:
                stage_io = StageIOWriter(engine, cfg, grant.id, trace.collector.ref)
                if hot.enabled:stage_io.hotpath=hot
            hot.call("stage_io_observe",stage_io.observe,snapshots)

    async def download():
        nonlocal initial_parameters
        async for raw in upstream:
            received_tick = monotonic()
            if not isinstance(raw, str):
                return "upstream_error", 1011
            event = hot.call("download_json_parse",parse_event,raw)
            hot.frame("download",event["type"])
            # This is solely a transient display projection. Drop unknown,
            # malformed, unsubscribed, unowned or stale events before all
            # private telemetry, trace, ordinary projection and MCP paths.
            if event["type"].startswith(REASONING_PREFIX):
                if (reasoning is not None and route_update_sent and route_ready.is_set()
                        and guard is not None and guard.streaming and not guard.cancelled
                        and event.get("response_id") == guard.current):
                    projected = reasoning.project(event)
                    if projected is not None:
                        await hot.wait("client_send", socket.send_json(projected))
                continue
            if event["type"] == SEMANTIC_PREFLIGHT_EVENT:
                # DuplexRawEvent wraps the private metadata in "event".
                # Never forward the envelope to public, guard or MCP paths.
                private = event.get("event")
                if not isinstance(private, dict) or not semantic_ready.is_set() or not route_ready.is_set():
                    continue
                typed = "text_outcome" in private
                if not (semantic_requested or (typed and policy.text_policy == SEMANTIC_APP_POLICY)):
                    continue
                snapshots = hot.call("download_private_extract",extract_private,private)
                accepted = hot.call("trace_observe",trace.observe,event,received_tick)
                if snapshots and accepted:
                    observe_stage_io([s for s in snapshots if isinstance(s, dict)
                                      and isinstance(s.get("request_ref"), str) and isinstance(s.get("stage_id"), str)
                                      and (s["request_ref"], s["stage_id"]) in accepted])
                if typed:
                    await send_metrics()
                continue
            # Remove private content before guard, MCP, public projections, and
            # the ordinary performance observer. Never trust a client copy.
            if hot.call("download_private_check",has_private,event):
                observe_stage_io(hot.call("download_private_extract",extract_private,event))
                raw = hot.call("download_json_encode",json.dumps,event,allow_nan=False,separators=(",", ":"))
            if event["type"] == "omniduplex.stage_io":
                continue  # Reject the unnegotiated standalone event form.
            # Only this authenticated Gateway can publish its measurement events.
            if event["type"] in RETIRED_EVENTS:
                continue  # No protocol alias can drive public state or tools.
            if event["type"].startswith("console.performance."):
                continue
            if guard and not mcp and not hot.call("download_guard",guard.download,event):
                continue
            if event["type"] == "conversation.item.input_audio_transcription.partial":
                # Partial snapshots are transient client display state only.
                if grant.asr_binding and is_stream_model(grant.asr_binding.model_id) and route_ready.is_set():
                    await send_public(hot.call("download_public_projection",to_public,raw,grant.model),event["type"])
                continue
            if event["type"] == "overlap.decision" and str(event.get("reason")).startswith("text_"):
                # Native's detector policy may be listen_only even when the
                # negotiated application strategy is semantic or immediate.
                strategy = policy.text_policy or (SEMANTIC_APP_POLICY if semantic_requested else None)
                if strategy:
                    event["policy"] = strategy
                    if isinstance(event.get("metadata"), dict):
                        event["metadata"]["policy"] = strategy
                    raw = json.dumps(event, allow_nan=False, separators=(",", ":"))
            if event["type"] == ASR_OBSERVATION_EVENT:
                # Private Native telemetry, never forwarded to SDK/browser/MCP.
                if grant.asr_binding and route_ready.is_set():
                    hot.call("trace_observe",trace.observe,event,received_tick)
                continue
            if route_update_sent and event["type"] == "session.updated" and (shared or grant.asr_binding or grant.tts_binding or local_asr_values):
                session = event.get("session")
                if grant.tts_binding and (not isinstance(session, dict)
                                          or session.get(TTS_ACK_FIELD) != grant.tts_binding.worker_route):
                    return "tts_route_unconfirmed", 1011
                if local_asr_values and (not isinstance(session, dict) or session.get(LOCAL_ASR_ACK) != local_asr_values):
                    return "asr_route_unconfirmed", 1011
                if grant.asr_binding and (not isinstance(session, dict)
                                          or session.get(ASR_ACK_FIELD) != grant.asr_binding.worker_route):
                    return "asr_route_unconfirmed", 1011
                if shared and (not isinstance(session, dict) or session.get(LLM_ACK_FIELD) != llm_route):
                    return "llm_route_unconfirmed", 1011
                route_ready.set()
            if route_update_sent and event["type"] == "session.updated" and policy.text_policy:
                session = event.get("session")
                if not isinstance(session, dict) or session.get("text_overlap_policy") != policy.text_policy:
                    return "semantic_interrupt_unavailable", 1011
                session["overlap_policy"] = policy.text_policy
                raw = json.dumps(event, allow_nan=False, separators=(",", ":"))
                semantic_ready.set()
            if route_update_sent and event["type"] == "session.updated" and semantic_requested:
                session = event.get("session")
                if not isinstance(session, dict) or session.get(SEMANTIC_INTERRUPT) is not True:
                    return "semantic_interrupt_unavailable", 1011
                semantic_ready.set()
            if (route_update_sent and event["type"] == "session.updated"
                    and (policy.input_modalities is not None or policy.sdk_semantic)):
                session = event.get("session")
                if not isinstance(session, dict):
                    return "upstream_error", 1011
                # The Gateway owns this input restriction. Confirm only after
                # the actual Native session and required routes have acknowledged.
                if policy.input_modalities is not None:
                    session["input_modalities"] = policy.input_modalities
                if policy.sdk_semantic:
                    session["overlap_policy"] = SEMANTIC_APP_POLICY
                raw = hot.call("download_json_encode",json.dumps,event,allow_nan=False,separators=(",", ":"))
                input_ready.set()
            if initial_parameters is not None and event["type"] == "session.updated":
                session = event.get("session")
                if isinstance(session, dict):
                    confirm_local_models(initial_parameters, session.get(LOCAL_MODELS_FIELD), grant)
                    confirm_local_parameters(initial_parameters, session, grant)
                trace.enqueue(("parameters", initial_parameters))
                initial_parameters = None
            if playground.negotiated:
                try:
                    event = playground.reconcile(event)
                except ValueError:
                    return "playground_turn_unconfirmed", 1011
                if playground.turn_confirmed:
                    turn_ready.set()
                raw = hot.call("download_json_encode",json.dumps,event,allow_nan=False,separators=(",", ":"))
            if (event["type"] in ("session.created", "session.updated") or speech.mode != "disabled"
                    or speech.active or speech.retired):
                ready = route_ready.is_set() and route_update_sent and (
                    grant.key_id is not None or playground.negotiated and playground.pending is None)
                if not await hot.wait("download_speech",speech.observe(event,ready)):
                    continue
                if event["type"] in ("session.created", "session.updated", "response.done"):
                    raw = hot.call("download_json_encode",json.dumps,event,allow_nan=False,separators=(",", ":"))
            if not mcp:
                await send_public(hot.call("download_public_projection",to_public,raw,grant.model,lambda item: hot.call("trace_observe",trace.observe,item,received_tick),
                                            parsed_audio=event if event["type"] == "response.output_audio.delta" else None),
                                  event["type"])
                await send_metrics()
                continue
            async with hot.locked("mcp_download_lock",mcp.lock):
                if guard and not hot.call("download_guard",guard.download,event):
                    continue
                event = await hot.wait("mcp_observe",mcp.observe(raw))
                hot.call("trace_observe",trace.observe,event,received_tick)
                await send_public(hot.call("download_public_projection",to_public,hot.call("download_mcp_json_encode",json.dumps,event,allow_nan=False),grant.model),event["type"])
                await send_metrics()
        return "upstream_closed", 1000

    async def monitor():
        loop = asyncio.get_running_loop()
        next_renewal = loop.time() + RENEW_SECONDS
        # Preserve authorization cadence and result. If the opt-in shared
        # diagnostics window is active, combine only numeric timing summaries;
        # otherwise retain the existing per-session performance summary.
        observe = getattr(grant, "tts_binding", None) is not None
        stats = {"checks_completed": 0, "checks_started": 0}
        def record(name, ms):
            ms = max(0, round(ms))
            stats[name + "_total_ms"] = stats.get(name + "_total_ms", 0) + ms
            stats[name + "_max_ms"] = max(stats.get(name + "_max_ms", 0), ms)
            hot.authorization_phase(name, ms)

        def timed_check(queued):
            began = monotonic()
            result = still_authorized(engine, cfg, grant)
            finished = monotonic()
            return result, began - queued, finished - began, finished

        try:
            while True:
                wake = loop.time() + CHECK_INTERVAL
                await asyncio.sleep(CHECK_INTERVAL)
                try:
                    if observe:
                        record("wake_lag", (loop.time() - wake) * 1000)
                        stats["checks_started"] += 1
                        hot.authorization_count("checks_started")
                        queued = monotonic()
                        authorized, queue, run, finished = await asyncio.wait_for(
                            asyncio.to_thread(timed_check, queued), AUTH_TIMEOUT)
                        record("queue", queue * 1000)
                        record("run", run * 1000)
                        record("return", (monotonic() - finished) * 1000)
                        stats["checks_completed"] += 1
                        hot.authorization_count("checks_completed")
                    else:
                        authorized = await asyncio.wait_for(
                            asyncio.to_thread(still_authorized, engine, cfg, grant), AUTH_TIMEOUT)
                    if not authorized:
                        return "revoked", 1008
                    if loop.time() >= next_renewal:
                        if not await renew_lease(engine, grant):
                            return "lease_expired", 1013
                        next_renewal = loop.time() + RENEW_SECONDS
                        if mcp:
                            try:
                                await asyncio.wait_for(mcp.refresh_permissions(), AUTH_TIMEOUT)
                            except (TimeoutError, SQLAlchemyError):
                                # A failed tool-authorization refresh cannot authorize
                                # or keep cached credentials, but needn't terminate voice.
                                mcp.sessions.invalidate_all()
                except (TimeoutError, SQLAlchemyError):
                    return "authorization_error", 1011
        finally:
            if observe and stats["checks_started"] and not hot.enabled:
                logger.info("API TTS gateway authorization timing %s",
                            json.dumps(stats, separators=(",", ":")))

    async def tool_failure():
        await mcp.failed.wait()
        return "upstream_error", 1011

    hot.start()
    tasks = [asyncio.create_task(fn()) for fn in (upload, download, monitor, speech.run)]
    if mcp:
        tasks.append(asyncio.create_task(tool_failure()))
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        return next(iter(done)).result()
    finally:
        try:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if speech.active or speech.playback:
                with suppress(Exception):
                    await asyncio.wait_for(upstream.send('{"type":"session.close"}'), .5)
            if mcp:
                await mcp.close()
            if stage_io:
                await stage_io.close()
            if tool_io:
                await tool_io.close()
            await trace.close()

        finally:
            await hot.finish(logger)


def gateway_router(cfg: Settings, engine: Engine):
    api = APIRouter()

    @api.websocket("/v1/realtime")
    async def realtime(socket: WebSocket):
        try:
            grant = await cluster.authenticate(authorize, engine, cfg, socket)
        except cluster.Rejected as error:
            await socket.accept()
            await socket.send_json({"type": "error", "error": {"code": error.code,
                                    "message": "Native pipeline admission unavailable"}})
            await socket.close(code=1013, reason=error.code)
            return
        except ServiceUnderMaintenance:
            await socket.accept()
            await socket.send_json({"type":"error","error":{"code":"service_maintenance","message":"Inference service is under maintenance"}})
            await socket.close(code=1013,reason="service_maintenance")
            return
        except NoHealthyInstance:
            await socket.accept()
            await socket.send_json({'type':'error','error':{'code':'no_healthy_instance','message':'No healthy inference instance available'}})
            await socket.close(code=1013,reason='no_healthy_instance')
            return
        except CapacityExhausted:
            await socket.accept()
            await socket.send_json({"type": "error", "error": {"code": "capacity_exhausted", "message": "Platform connection limit reached"}})
            await socket.close(code=1013, reason="capacity_exhausted")
            return
        except SQLAlchemyError:
            await socket.close(code=1011)
            return
        if not grant:
            await socket.close(code=1008)
            return
        channel = getattr(grant, "cluster_channel", None)
        query = urlencode({"model": NATIVE_MODELS[grant.model], "duplex": 1, "autostart": 0})
        reason, code = "upstream_error", 1011
        try:
            await socket.accept()
            options = await channel.prepare(grant) if channel else {}
            async with FixedUpstream(grant.upstream + "?" + query, proxy=None, **options,
                                     open_timeout=5, close_timeout=1, max_size=2**22) as upstream:
                if (await asyncio.wait_for(asyncio.to_thread(still_authorized, engine, cfg, grant), AUTH_TIMEOUT)
                        and await renew_lease(engine, grant)):
                    reason, code = await relay(socket, upstream, engine, cfg, grant, WireProfile.from_query(socket.query_params))
                else:
                    reason, code = "revoked", 1008
        except cluster.Rejected as error:
            reason, code = error.code, 1013
            await socket.send_json({"type": "error", "error": {"code": reason,
                                    "message": "Native pipeline admission unavailable"}})
        except WebSocketDisconnect:
            reason, code = "client_closed", 1000
        except ConnectionClosedOK:
            reason, code = "upstream_closed", 1000
        except (SQLAlchemyError, TimeoutError):
            reason, code = "authorization_error", 1011
        except (OSError, WebSocketException, ValueError, RecursionError):
            pass
        finally:
            # ASGI can cancel the handler on disconnect, including during
            # a failed handshake. Finish both sides within a bounded scope.
            with CancelScope(shield=True), suppress(SQLAlchemyError, TimeoutError):
                if not channel or await channel.close():
                    await asyncio.wait_for(asyncio.to_thread(finish, engine, grant, reason), AUTH_TIMEOUT)
            with suppress(WebSocketDisconnect, RuntimeError):
                if code == 1013 or (grant.key_id is None and reason in BROWSER_CLOSE_REASONS):
                    await socket.close(code=code, reason=reason)
                else:
                    await socket.close(code=code)

    return api
