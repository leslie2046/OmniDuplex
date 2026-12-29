from .model_display import LocalModelInventory, model_label
from .e2e_session import MODEL as E2E_MODEL, validate_defaults as validate_e2e_defaults
from .model_inventory import LocalInventoryReader
import secrets
from datetime import date, datetime, time, timedelta
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from sqlalchemy import case, delete, func, literal, or_, select, update
from sqlalchemy.orm import Session

from .model_schema import ModelCatalog, ModelProfile, catalog, model_profile, validate_parameters
from .models import ModelProvider, ProviderModel, RealtimeResponse
from .access import digest, now, lock_access
from .console_time import configured_zone, date_bounds, zone_info
from .api_binding import is_local, available, LOCAL_LLM, resolve
from .asr_binding import available_asr, resolve_asr
from .models import ApiKey, AppMcpGrant, Application, Audit, McpServer, McpTool, RealtimeSession, User
from .service_defaults import configured_defaults, display_defaults
from .session_defaults import SMART_TURN_PRESETS, DefaultsEdit, DefaultsView, SessionDefaults, SmartTurnOverride, legacy_smart_turn, semantic_route_supported
from .session_activity import active_user_count, sdk_default_groups, sdk_display_user
from .turn_latency import completed_turn_latency
from .tts_catalog import ParameterValue, TTSChoice, available_tts, choice, resolve_tts, validated_tts


LogStatus = Literal["open", "ended", "failed"]


class SessionLog(BaseModel):
    id: str
    app_version: int
    source: Literal["browser", "sdk"]
    key_name: str | None
    user_username: str | None = None
    started_at: datetime
    ended_at: datetime | None
    end_reason: str | None
    status: LogStatus
    duration_seconds: int


class SessionPage(BaseModel):
    items: list[SessionLog]
    total: int


class AppSessionUsageBucket(BaseModel):
    day: date
    browser: int
    sdk: int


class AppSessionUsage(BaseModel):
    app_id: str
    start: date
    end: date
    buckets: list[AppSessionUsageBucket]


class AppInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="", max_length=256)
    model: Literal["cascade", "minicpm-o", "aura"]
    provider_model_id: str | None = Field(default=None, min_length=1, max_length=36)
    asr_model_id: str | None = Field(default=None, min_length=1, max_length=36)


class ApiModelChoice(BaseModel):
    profile: ModelProfile | None = None
    id: str
    model_id: str
    alias: str
    provider_name: str
    preset_id: str | None = None


class LlmChoice(ApiModelChoice):
    label: str
    binding_id: str | None
    binding_ids: list[str | None]
    default_for_api_speech: bool = False


class AppEdit(AppInput):
    enabled: bool
    version: int = Field(ge=1)


class Configuration(DefaultsEdit):
    provider_model_id: str | None = Field(default=None, min_length=1, max_length=36)
    asr_model_id: str | None = Field(default=None, min_length=1, max_length=36)
    tts_model_id: str | None = Field(default=None, min_length=1, max_length=36)
    tts_parameters: dict[str, ParameterValue] = Field(default_factory=dict, max_length=20)
    tool_ids: list[str] | None = Field(default=None, max_length=32)


class AppView(AppEdit):
    owner_id: int
    creator: str
    id: str
    created_at: datetime
    active_keys: int
    mcp_tool_count: int | None = None
    today_sessions: int | None = None
    today_active_users: int | None = None
    today_p50_ttfa_ms: int | None = None
    today_sdk_default_groups: int | None = None
    tts_model_id: str | None = None
    tts_parameters: dict[str, ParameterValue] = Field(default_factory=dict)


class KeyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    expires_at: AwareDatetime | None = None


class KeyState(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool = Field(strict=True)


class KeyView(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    prefix: str
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    status: Literal["active", "disabled", "expired", "revoked"]


class KeyListItem(KeyView):
    last_used_at: datetime | None


class Issued(BaseModel):
    key: KeyView
    secret: str
    replaced: KeyView | None


def key_view(key):
    status = "revoked" if key.revoked_at else (
        "expired" if key.expires_at and key.expires_at <= now() else "active" if key.enabled else "disabled")
    return KeyView(id=key.id, name=key.name, prefix=key.prefix, created_at=key.created_at,
                   expires_at=key.expires_at, revoked_at=key.revoked_at, status=status)


def revoke_owner_keys(db, owner_id):
    ids = select(Application.id).where(Application.owner_id == owner_id)
    db.execute(update(ApiKey).where(ApiKey.app_id.in_(ids), ApiKey.revoked_at.is_(None))
               .values(revoked_at=now()))


def app_view(item, count, mcp_count, creator, *, today_sessions=None, today_active_users=None, today_sdk_default_groups=None, today_p50_ttfa_ms=None):
    return AppView(id=item.id, owner_id=item.owner_id, creator=creator, name=item.name, description=item.description, model=item.model,
                   enabled=item.enabled, version=item.version, created_at=item.created_at,
                   active_keys=count, mcp_tool_count=mcp_count, today_sessions=today_sessions,
                   today_active_users=today_active_users, today_sdk_default_groups=today_sdk_default_groups,
                   today_p50_ttfa_ms=today_p50_ttfa_ms,
                   provider_model_id=item.provider_model_id,
                   asr_model_id=item.asr_model_id, tts_model_id=item.tts_model_id, tts_parameters=item.tts_parameters)


def mcp_count_query():
    return (select(func.count(AppMcpGrant.tool_id))
        .join(McpTool, McpTool.id == AppMcpGrant.tool_id)
        .join(McpServer, McpServer.id == McpTool.server_id)
        .where(AppMcpGrant.app_id == Application.id, McpTool.enabled, McpServer.enabled,
               McpServer.connection_ciphertext.is_not(None),
               Application.model.in_(("cascade", "aura")))
        .correlate(Application).scalar_subquery())


def active_count():
    return func.count(ApiKey.id).filter(ApiKey.enabled, ApiKey.revoked_at.is_(None),
                                       or_(ApiKey.expires_at.is_(None), ApiKey.expires_at > now()))


def event(db, item, action, before=None, key=None, *, actor=None):
    # Audit only opaque identifiers and safe state, never the secret or user-entered text.
    ref = item.id + ("/" + key.id if key else "")
    state = {
        "app.delete": "deleted", "key.create": "issued", "key.rotate": "issued", "key.revoke": "revoked", "key.delete": "deleted",
        "key.enable": "enabled", "key.disable": "disabled"
    }.get(action, item.model + (" enabled" if item.enabled else " disabled"))
    if action in {"app.create", "app.update"} and item.provider_model_id:
        state += " binding=" + item.provider_model_id
    if action in {"app.create", "app.update"} and item.asr_model_id:
        state += " asr=" + item.asr_model_id
    db.add(Audit(actor_id=actor.id if actor else item.owner_id, user_id=item.owner_id, action=action,
                 request_id=secrets.token_hex(16), before=before,
                 after=ref + " " + state))


def shared_application(db, actor, app_id, *, lock=False):
    query = select(Application).join(User, User.id == Application.owner_id).where(
        Application.id == app_id, User.issuer == actor.issuer)
    item = db.scalar(query.with_for_update(of=Application) if lock else query)
    if not item:
        raise HTTPException(404, "app_missing")
    return item


def router(database, current, cfg):
    api = APIRouter(prefix="/api/me/apps")

    def active(user: User = Depends(current)):
        if user.status != "active":
            raise HTTPException(403, "approval_required")
        return user

    def shared(app_id: str, actor: User = Depends(active), db: Session = Depends(database)):
        return shared_application(db, actor, app_id)

    def shared_write(app_id: str, actor: User = Depends(active), db: Session = Depends(database)):
        return shared_application(db, actor, app_id, lock=True)

    def owned(app_id: str, user: User = Depends(active), db: Session = Depends(database)):
        item = db.scalar(select(Application).filter_by(id=app_id, owner_id=user.id))
        if not item:
            raise HTTPException(404, "app_missing")
        return item

    def owned_write(app_id: str, user: User = Depends(active), db: Session = Depends(database)):
        item = db.scalar(select(Application).filter_by(id=app_id, owner_id=user.id).with_for_update())
        if not item:
            raise HTTPException(404, "app_missing")
        return item

    def owned_key(key_id: str, item: Application = Depends(owned_write), db: Session = Depends(database)):
        key = db.scalar(select(ApiKey).filter_by(id=key_id, app_id=item.id).with_for_update())
        if not key:
            raise HTTPException(404, "key_missing")
        return key

    def save(db, item, action, actor, before=None):
        if db.scalar(select(Application.id).where(
                Application.owner_id == item.owner_id, Application.name == item.name,
                Application.id != item.id).execution_options(autoflush=False)):
            raise HTTPException(409, "duplicate_app")
        db.add(item)
        event(db, item, action, before, actor=actor)
        db.flush()
        count = db.scalar(select(active_count()).where(ApiKey.app_id == item.id))
        tools = db.scalar(select(mcp_count_query()).select_from(Application).where(Application.id == item.id))
        db.commit()
        owner = db.get(User, item.owner_id)
        return app_view(item, count, tools, owner.username or owner.name)

    local_inventory = LocalInventoryReader(cfg)

    @api.get("/local-models")
    async def local_model_inventory(user: User = Depends(active)) -> LocalModelInventory:
        return await local_inventory.get()

    @api.get("/model-schema")
    def model_schema(user: User = Depends(active)) -> ModelCatalog:
        return catalog()

    def choices_view(db, choices, kind="llm"):
        choices = list(choices)
        flags = dict(db.execute(select(ProviderModel.id, ProviderModel.enable_thinking)
                                .where(ProviderModel.id.in_([b.id for b in choices]))).all())
        presets = dict(db.execute(select(ModelProvider.id, ModelProvider.preset_id)
                                  .where(ModelProvider.issuer == cfg.oidc_issuer)).all())
        return [ApiModelChoice(id=b.id, model_id=b.model_id, alias=b.alias,
                               provider_name=b.provider_name, preset_id=presets.get(b.provider_id),
                               profile=catalog().profiles["cascade"] if is_local(b) else
                               model_profile(presets.get(b.provider_id), b.model_id, kind, flags.get(b.id)))
                for b in choices]

    @api.get("/available-api-models")
    def api_models(user: User = Depends(active), db: Session = Depends(database)) -> list[LlmChoice]:
        local = bool(cfg.upstreams_for("cascade"))
        managed = bool(cfg.cascade_managed_upstream)
        profile = catalog().profiles["cascade"]
        choices = []
        if local:
            default_id = LOCAL_LLM if cfg.shared_cascade else "cascade-local-default"
            label = "本地 LLM · 服务端默认路由" if managed and not cfg.shared_cascade else "本地 LLM"
            choices.append(LlmChoice(id=default_id, model_id="local", alias="本地 LLM", label=label,
                                     provider_name="本地推理", profile=profile, binding_id=None,
                                     binding_ids=[None, LOCAL_LLM] if cfg.shared_cascade else [None],
                                     default_for_api_speech=cfg.shared_cascade))
        if managed and not cfg.shared_cascade:
            label = "本地 LLM · 托管实例" if local else "本地 LLM"
            choices.append(LlmChoice(id=LOCAL_LLM, model_id="local", alias="本地 LLM", label=label,
                                     provider_name="本地推理", profile=profile, binding_id=LOCAL_LLM,
                                     binding_ids=[LOCAL_LLM], default_for_api_speech=True))
        choices.extend(LlmChoice(**item.model_dump(), label=model_label(item.provider_name, item.model_id),
                                  binding_id=item.id, binding_ids=[item.id])
                       for item in choices_view(db, available(db, cfg)))
        return choices

    @api.get("/available-api-asr-models")
    def api_asr_models(user: User = Depends(active), db: Session = Depends(database)) -> list[ApiModelChoice]:
        return choices_view(db, available_asr(db, cfg), "asr")

    @api.get("/available-api-tts-models")
    def api_tts_models(user: User = Depends(active), db: Session = Depends(database),
                       app_id: str | None = Query(default=None, max_length=36)) -> list[TTSChoice]:
        existing = shared_application(db, user, app_id).tts_model_id if app_id else None
        return [choice(db, m, p) for m, p in available_tts(db, cfg, existing_model_id=existing)]

    def validate_binding(db, item, *, new_tts_binding=False):
        if item.model == E2E_MODEL and (item.provider_model_id or item.asr_model_id or item.tts_model_id or item.tts_parameters):
            raise HTTPException(422, "unsupported_e2e_model_binding")
        if item.provider_model_id:
            # Serialize new bindings with model deletion/identity changes.
            lock_access(db)
            if item.model != "cascade" or not resolve(db, cfg, item):
                raise HTTPException(422, "api_model_unavailable")
        if item.asr_model_id:
            lock_access(db)
            if not resolve_asr(db, cfg, item, resolve(db, cfg, item)):
                raise HTTPException(422, "api_asr_model_unavailable")
        if item.tts_model_id:
            lock_access(db)
            if not resolve_tts(db, cfg, item, resolve(db, cfg, item)):
                raise HTTPException(422, "api_tts_model_unavailable")
            try:
                validated_tts(db, cfg, item.tts_model_id, item.tts_parameters, new_binding=new_tts_binding)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from None

    @api.get("")
    def apps(user: User = Depends(active), db: Session = Depends(database)) -> list[AppView]:
        stamp = now()
        zone = zone_info(configured_zone(db, user.issuer))
        _, _, lower, upper = date_bounds(None, None, stamp, zone)
        # Same cohort as Application Monitor: sessions started today within the
        # app owner's issuer. Aggregate before joining keys (one app has many keys).
        log = RealtimeSession
        today = (select(log.app_id, func.count(log.id).label("sessions"),
                        active_user_count(log).label("users"), sdk_default_groups(log).label("defaults"))
                 .join(Application, (Application.id == log.app_id) & (Application.owner_id == log.user_id))
                 .join(User, User.id == Application.owner_id)
                 .where(User.issuer == user.issuer, log.started_at >= lower, log.started_at < upper,
                        log.started_at <= stamp)
                 .group_by(log.app_id).subquery())
        # Gateway TTFA uses the completed turn's timestamp, not the session
        # start. Narrow to sessions with a response in today's window, while
        # retaining every fragment of those turns for the shared deduplication.
        response = RealtimeResponse
        candidates = (select(log.id, log.app_id)
            .join(Application, (Application.id == log.app_id) & (Application.owner_id == log.user_id))
            .join(User, User.id == Application.owner_id)
            .where(User.issuer == user.issuer,
                   select(response.id).where(response.session_id == log.id,
                       response.ended_at >= lower, response.ended_at < upper,
                       response.ended_at <= stamp).exists()).subquery())
        turn = completed_turn_latency(candidates)
        latency = (select(candidates.c.app_id,
                          func.percentile_cont(.5).within_group(turn.c.ttfa_ms).label("p50"))
                   .select_from(turn).join(candidates, candidates.c.id == turn.c.session_id)
                   .where(turn.c.ended_at >= lower, turn.c.ended_at < upper,
                          turn.c.ended_at <= stamp, turn.c.ttfa_ms.is_not(None))
                   .group_by(candidates.c.app_id).subquery())
        rows = db.execute(select(Application, active_count(), mcp_count_query(), User.username, User.name,
                                 func.coalesce(today.c.sessions, 0), func.coalesce(today.c.users, 0),
                                 func.coalesce(today.c.defaults, 0), latency.c.p50)
                          .join(User, User.id == Application.owner_id)
                          .outerjoin(today, today.c.app_id == Application.id)
                          .outerjoin(latency, latency.c.app_id == Application.id)
                          .outerjoin(ApiKey, ApiKey.app_id == Application.id)
                          .where(User.issuer == user.issuer).group_by(Application.id, User.id, today.c.sessions, today.c.users, today.c.defaults, latency.c.p50)
                          .order_by(Application.created_at.desc()))
        return [app_view(item, count, tools, username or name, today_sessions=sessions,
                         today_active_users=active_users, today_sdk_default_groups=defaults,
                         today_p50_ttfa_ms=round(p50) if p50 is not None else None)
                for item, count, tools, username, name, sessions, active_users, defaults, p50 in rows]

    @api.post("", status_code=201)
    def create(value: AppInput, user: User = Depends(active), db: Session = Depends(database)) -> AppView:
        item = Application(id="app_" + uuid4().hex, owner_id=user.id, enabled=True, **value.model_dump())
        validate_binding(db, item)
        if item.model == "cascade":
            binding = resolve(db, cfg, item)
            # Respect an explicit service-level choice of ordinary VAD. Add the
            # default only upon creation, not when editing any existing app.
            service = display_defaults(cfg, item.model, hosted=binding is not None and not is_local(binding))
            if supports_smart_turn(item, binding) and service.vad_mode == "semantic_vad":
                item.session_defaults = {"smart_turn": SmartTurnOverride(
                    preset="balanced", preset_version="console_v1").model_dump(exclude_none=True)}
            # Persist the new-app default only, not a service-level override
            # or migration of existing applications. This only establishes
            # route eligibility; the actual Head must still acknowledge it.
            # An app-wide text-only output default is not yet supported by
            # the authenticated SDK's semantic open contract.
            if supports_semantic_interrupt(db, item, binding) and service.output_audio is not False:
                item.session_defaults = {**(item.session_defaults or {}),
                                         "overlap_policy": "semantic_interrupt"}
        return save(db, item, "app.create", user)

    @api.patch("/{app_id}")
    def edit(value: AppEdit, item: Application = Depends(shared_write),
             actor: User = Depends(active), db: Session = Depends(database)) -> AppView:
        if item.version != value.version:
            raise HTTPException(409, "app_stale")
        if actor.id != item.owner_id and value.enabled != item.enabled:
            raise HTTPException(403, "owner_required")
        before = item.model + (" enabled" if item.enabled else " disabled")
        if item.provider_model_id:
            before += " binding=" + item.provider_model_id
        if item.model != value.model:
            if value.model == E2E_MODEL:
                item.session_defaults = {k:v for k,v in item.session_defaults.items() if k in {"instructions", "allow_override"}}
                db.execute(delete(AppMcpGrant).where(AppMcpGrant.app_id == item.id))
            # AURA fixes these two penalties; do not carry incompatible preferences across modes.
            if value.model == "aura":
                item.session_defaults = {k: v for k, v in item.session_defaults.items()
                                         if k not in {"presence_penalty", "repetition_penalty"}}
        old_model = item.model
        old_binding = item.provider_model_id
        old_asr = item.asr_model_id
        item.name, item.description, item.model = value.name, value.description, value.model
        if "provider_model_id" in value.model_fields_set:
            item.provider_model_id = value.provider_model_id
        elif old_model != item.model:
            item.provider_model_id = None
        if "asr_model_id" in value.model_fields_set:
            item.asr_model_id = value.asr_model_id
        elif old_model != item.model:
            item.asr_model_id = None
        if old_asr != item.asr_model_id or old_model != item.model:
            item.session_defaults = {k:v for k,v in item.session_defaults.items() if k != "asr_parameters"}
        if old_model != item.model:
            item.session_defaults = {k: v for k, v in item.session_defaults.items() if k != "llm_thinking_parameters"}
            item.tts_model_id, item.tts_parameters = None, {}
        if item.asr_model_id or item.tts_model_id or {"provider_model_id", "asr_model_id"} & value.model_fields_set:
            validate_binding(db, item)
        if (item.session_defaults.get("overlap_policy") == "semantic_interrupt"
                and (old_model, old_binding, old_asr) != (item.model, item.provider_model_id, item.asr_model_id)):
            with db.no_autoflush:
                if not supports_semantic_interrupt(db, item, resolve(db, cfg, item)):
                    raise HTTPException(422, "semantic_interrupt_route_unsupported")
        if item.model == "cascade" and old_model == item.model and old_binding != item.provider_model_id:
            llm_parameters = catalog().profiles["cascade"].parameters
            item.session_defaults = {k: v for k, v in item.session_defaults.items() if k not in [*llm_parameters, "llm_thinking_parameters"]}
        elif item.model == "cascade" and (old_model != item.model or "provider_model_id" in value.model_fields_set):
            bound = resolve(db, cfg, item)
            if bound is not None and not is_local(bound):
                item.session_defaults = {k: v for k, v in item.session_defaults.items()
                                         if k not in {"top_k", "min_p", "repetition_penalty"}}
        item.enabled = value.enabled
        item.version += 1
        return save(db, item, "app.update", actor, before)

    @api.delete("/{app_id}", status_code=204)
    def remove(version: int = Query(ge=1), item: Application = Depends(owned_write), db: Session = Depends(database)):
        if version != item.version:
            raise HTTPException(409, "app_stale")
        event(db, item, "app.delete")
        db.delete(item)
        db.commit()

    def supports_smart_turn(item, binding):
        # Only the configured OmniDuplex Native Cascade route contract is
        # supported. The instance version is not inferred from health alone.
        if item.model != "cascade":
            return False
        needs_binding = item.provider_model_id or item.asr_model_id or item.tts_model_id
        return binding is not None if needs_binding else bool(cfg.upstreams_for("cascade"))

    def supports_semantic_interrupt(db, item, binding):
        asr = resolve_asr(db, cfg, item, binding) if item.asr_model_id else None
        if item.asr_model_id and asr is None:
            return False
        if item.provider_model_id and not binding:
            return False
        upstreams = (binding.upstream,) if binding else cfg.upstreams_for(item.model)
        return bool(upstreams and all(semantic_route_supported(cfg, item.model, url, asr) for url in upstreams))

    def check_defaults(db, item, defaults):
        if item.model == E2E_MODEL:
            try:
                validate_e2e_defaults(defaults.model_dump(exclude_none=True))
            except ValueError:
                raise HTTPException(422, "unsupported_session_defaults") from None
            return
        from .asr_parameters import validated_asr, validated_local_asr
        m = db.get(ProviderModel, item.asr_model_id) if item.asr_model_id else None
        p = db.get(ModelProvider, m.provider_id) if m else None
        try:
            if not item.asr_model_id and defaults.asr_parameters:
                if item.model != "cascade" or len(cfg.cascade_route_secret.get_secret_value().encode()) < 32:
                    raise ValueError("local ASR overrides unavailable")
                validated_local_asr(defaults.asr_parameters)
            else:
                validated_asr(p.preset_id if p else None, m.model_id if m else None, defaults.asr_parameters or {})
        except ValueError:
            raise HTTPException(422, "unsupported_asr_parameters") from None
        if item.model == "cascade" and not item.tts_model_id:
            from .protocol import validate_local_tts_style
            try:
                validate_local_tts_style(defaults.tts_instruct)
            except ValueError:
                raise HTTPException(422, "unsupported_local_tts_instructions") from None
        if not defaults.supported_for(item.model):
            raise HTTPException(422, "unsupported_session_defaults")
        binding = resolve(db, cfg, item) if (
            item.model == "cascade" and (item.provider_model_id or item.asr_model_id or item.tts_model_id)
        ) else None
        if defaults.overlap_policy == "semantic_interrupt":
            service = display_defaults(cfg, item.model, hosted=binding is not None and not is_local(binding))
            if (not supports_semantic_interrupt(db, item, binding) or defaults.output_audio is False
                    or (defaults.output_audio is None and service.output_audio is False)):
                raise HTTPException(422, "semantic_interrupt_route_unsupported")
        if defaults.smart_turn is not None and not supports_smart_turn(item, binding):
            if defaults.smart_turn.model_dump(exclude_none=True) != item.session_defaults.get("smart_turn"):
                raise HTTPException(422, "smart_turn_route_unsupported")
        provider = db.get(ModelProvider, binding.provider_id) if binding and binding.provider_id else None
        model = db.get(ProviderModel, binding.id) if provider else None
        from omniduplex_native.llm_thinking_profiles import profile_for, validate_overrides
        inherited = model.enable_thinking if model else None
        try:
            values = validate_overrides(profile_for(provider.preset_id, binding.model_id)
                                        if provider and binding else None,
                                        defaults.llm_thinking_parameters, inherited)
        except ValueError:
            raise HTTPException(422, "unsupported_llm_thinking_parameters") from None
        validate_parameters(defaults, item.model, provider.preset_id if provider else None,
                            binding.model_id if binding else None, thinking=values.get("enable_thinking", inherited))

    @api.patch("/{app_id}/configuration")
    def configure(value: Configuration, item: Application = Depends(shared_write),
                  actor: User = Depends(active), db: Session = Depends(database)) -> AppView:
        if item.version != value.version:
            raise HTTPException(409, "app_stale")
        old_asr = item.asr_model_id
        old_llm = item.provider_model_id
        for field in ("provider_model_id", "asr_model_id"):
            if field in value.model_fields_set:
                setattr(item, field, getattr(value, field))
        if old_asr != item.asr_model_id and "asr_parameters" not in value.defaults.model_fields_set:
            value.defaults.asr_parameters = None
        if old_llm != item.provider_model_id and "llm_thinking_parameters" not in value.defaults.model_fields_set:
            value.defaults.llm_thinking_parameters = None
        new_tts_binding = "tts_model_id" in value.model_fields_set and value.tts_model_id != item.tts_model_id
        if new_tts_binding:
            item.tts_model_id, item.tts_parameters = value.tts_model_id, {}
        if "tts_parameters" in value.model_fields_set:
            item.tts_parameters = value.tts_parameters
        if not item.tts_model_id and item.tts_parameters:
            raise HTTPException(422, "api_tts_binding_required")
        with db.no_autoflush:
            validate_binding(db, item, new_tts_binding=new_tts_binding)
            check_defaults(db, item, value.defaults)
        if value.tool_ids is not None:
            selected = set(value.tool_ids)
            if item.model == E2E_MODEL and selected:
                raise HTTPException(422, "unsupported_e2e_tools")
            existing = set(db.scalars(select(AppMcpGrant.tool_id).where(AppMcpGrant.app_id == item.id)))
            available_ids = set(db.scalars(select(McpTool.id).join(McpServer, McpServer.id == McpTool.server_id)
                .where(McpServer.issuer == actor.issuer, McpTool.enabled, McpServer.enabled,
                       McpServer.connection_ciphertext.is_not(None)).with_for_update(of=McpServer)))
            if not selected <= available_ids | existing:
                raise HTTPException(422, "mcp_invalid_tools")
            db.execute(delete(AppMcpGrant).where(AppMcpGrant.app_id == item.id))
            db.add_all([AppMcpGrant(app_id=item.id, tool_id=tid) for tid in selected])
            event(db, item, "app.mcp.update", actor=actor)
        item.session_defaults = value.defaults.model_dump(exclude_none=True, exclude_unset=True)
        item.version += 1
        return save(db, item, "app.defaults.update", actor)

    @api.get("/{app_id}/defaults")
    def defaults(item: Application = Depends(shared), db: Session = Depends(database)) -> DefaultsView:
        binding = resolve(db, cfg, item) if item.model == "cascade" else None
        service = display_defaults(cfg, item.model, hosted=binding is not None and not is_local(binding))
        # Console environment is a configuration copy, never proof of the
        # parameters loaded by a remote Head. Do not invent missing values.
        stages = {"asr": cfg.asr_defaults.model_dump()} if item.model != E2E_MODEL and "asr_defaults" in cfg.model_fields_set else {}
        if item.model == "cascade":
            stages["remote_asr"] = {"识别语言": "供应商自动检测"}
        if item.model == "cascade" and "judge_defaults" in cfg.model_fields_set:
            stages["judge"] = cfg.judge_defaults.model_dump()
        smart_supported = supports_smart_turn(item, binding)
        runtime = configured_defaults(cfg, db, item.model, binding) if smart_supported else {}
        effective = SessionDefaults.model_validate(
            {"allow_override": service.allow_override, **item.session_defaults})
        return DefaultsView(version=item.version, model=item.model, service_defaults=service,
                            smart_turn_presets=SMART_TURN_PRESETS if smart_supported else None,
                            smart_turn_saved_parameters=effective.smart_turn.resolved_parameters()
                            if smart_supported and effective.smart_turn is not None else None,
                            smart_turn_legacy=legacy_smart_turn(item.session_defaults.get("silence_ms", runtime.get("silence_ms")))
                            if smart_supported else None,
                            semantic_interrupt_supported=supports_semantic_interrupt(db, item, binding),
                            local_asr_options_supported=item.model == "cascade" and len(cfg.cascade_route_secret.get_secret_value().encode()) >= 32,
                            stage_defaults=stages, inherits_override="allow_override" not in item.session_defaults,
                            defaults=effective)

    @api.patch("/{app_id}/defaults")
    def save_defaults(value: DefaultsEdit, item: Application = Depends(shared_write), actor: User = Depends(active),
                      db: Session = Depends(database)) -> DefaultsView:
        if item.version != value.version:
            raise HTTPException(409, "app_stale")
        check_defaults(db, item, value.defaults)
        item.session_defaults = value.defaults.model_dump(exclude_none=True, exclude_unset=True)
        item.version += 1
        event(db, item, "app.defaults.update", actor=actor)
        db.commit()
        return defaults(item, db)

    @api.get("/{app_id}/session-usage")
    def session_usage(item: Application = Depends(shared), db: Session = Depends(database),
                      days: int = Query(7, ge=1, le=30)) -> AppSessionUsage:
        # Historical sessions can outlive an application. Constrain both its
        # current owner and app id just like the app-scoped logs endpoint.
        configured = configured_zone(db, cfg.oidc_issuer)
        zone = zone_info(configured)
        end = now().astimezone(zone).date()
        start = end - timedelta(days=days - 1)
        log = RealtimeSession
        # Use the same Python tzdb day boundaries as the other date-based views,
        # even if PostgreSQL ships a different tzdb rules revision.
        boundaries = [datetime.combine(start + timedelta(days=i), time.min, zone) for i in range(days + 1)]
        day = case(*((log.started_at < boundaries[i + 1], i) for i in range(days)))
        counts = {i: (browser, sdk) for i, browser, sdk in db.execute(
            select(day, func.count().filter(log.source == "browser"), func.count().filter(log.source == "sdk"))
            .where(log.app_id == item.id, log.user_id == item.owner_id,
                   log.started_at >= boundaries[0], log.started_at < boundaries[-1])
            .group_by(day)
        )}
        buckets = []
        for offset in range(days):
            stamp = start + timedelta(days=offset)
            browser, sdk = counts.get(offset, (0, 0))
            buckets.append(AppSessionUsageBucket(day=stamp, browser=browser, sdk=sdk))
        return AppSessionUsage(app_id=item.id, start=start, end=end, buckets=buckets)

    @api.get("/{app_id}/sessions")
    def sessions(item: Application = Depends(shared), actor: User = Depends(active), db: Session = Depends(database),
                 q: str = Query("", max_length=100), status: LogStatus | None = None,
                 source: Literal["browser", "sdk"] | None = None,
                 page: int = Query(1, ge=1, le=1000000)) -> SessionPage:
        log = RealtimeSession
        state = case((log.ended_at.is_(None), "open"),
                     (log.end_reason.in_(("client_closed", "upstream_closed", "revoked")), "ended"),
                     else_="failed")
        # App ownership and credentials are unchanged. Do not expose another
        # owner's key name, including through search or counts.
        own_app = actor.id == item.owner_id
        query = select(log, ApiKey.name if own_app else literal(None), state)
        if own_app:
            query = query.outerjoin(ApiKey, (ApiKey.id == log.key_id) & (ApiKey.app_id == item.id))
        query = query.where(log.app_id == item.id, log.user_id == item.owner_id)
        if source:
            query = query.where(log.source == source)
        if status:
            query = query.where(state == status)
        if term := q.strip():
            matches = log.id.icontains(term, autoescape=True)
            if own_app:
                matches = or_(matches, ApiKey.name.icontains(term, autoescape=True))
            query = query.where(matches)
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.execute(query.order_by(log.started_at.desc(), log.id.desc())
                          .offset((page - 1) * 10).limit(10)).all()
        visible_actors = {row.browser_user_id or row.user_id for row, _, _ in rows if row.source == "browser"
                          and (actor.role == "admin" or actor.id == (row.browser_user_id or row.user_id))}
        usernames = dict(db.execute(select(User.id, User.username)
                                    .where(User.id.in_(visible_actors), User.issuer == actor.issuer)).all())
        stamp = now()
        return SessionPage(total=total, items=[
            SessionLog(id=row.id, app_version=row.app_version, source=row.source, key_name=name,
                       user_username=usernames.get(row.browser_user_id or row.user_id) if row.source == "browser" else sdk_display_user(row),
                       started_at=row.started_at, ended_at=row.ended_at, end_reason=row.end_reason,
                       status=label, duration_seconds=max(0, int(((row.ended_at or stamp)
                                                                 - row.started_at).total_seconds())))
            for row, name, label in rows
        ])

    @api.get("/{app_id}/keys")
    def keys(item: Application = Depends(owned), db: Session = Depends(database)) -> list[KeyListItem]:
        usage = (select(RealtimeSession.key_id, func.max(RealtimeSession.started_at).label("last_used"))
                 .where(RealtimeSession.app_id == item.id, RealtimeSession.source == "sdk")
                 .group_by(RealtimeSession.key_id).subquery())
        rows = (select(ApiKey, usage.c.last_used).outerjoin(usage, ApiKey.id == usage.c.key_id)
                .where(ApiKey.app_id == item.id).order_by(ApiKey.created_at.desc()))
        return [KeyListItem(**key_view(key).model_dump(), last_used_at=used)
                for key, used in db.execute(rows)]

    def issue(db, item, value, previous=None):
        if not item.enabled:
            raise HTTPException(409, "app_disabled")
        if value.expires_at and value.expires_at <= now():
            raise HTTPException(422, "invalid_expiry")
        if previous:
            if key_view(previous).status not in ("active", "disabled"):
                raise HTTPException(409, "key_inactive")
            previous.revoked_at = now()
        secret = "od_sk_" + secrets.token_urlsafe(36)
        key = ApiKey(id="key_" + uuid4().hex, app_id=item.id, digest=digest(secret),
                     prefix=secret[:16], enabled=previous.enabled if previous else True, **value.model_dump())
        db.add(key)
        event(db, item, "key.rotate" if previous else "key.create",
              previous.id if previous else None, key)
        db.commit()
        return Issued(key=key_view(key), secret=secret, replaced=key_view(previous) if previous else None)

    @api.post("/{app_id}/keys", status_code=201)
    def create_key(value: KeyInput, item: Application = Depends(owned),
                   db: Session = Depends(database)) -> Issued:
        return issue(db, item, value)

    @api.post("/{app_id}/keys/{key_id}/rotate", status_code=201)
    def rotate(value: KeyInput, key: ApiKey = Depends(owned_key), item: Application = Depends(owned),
               db: Session = Depends(database)) -> Issued:
        return issue(db, item, value, key)

    @api.post("/{app_id}/keys/{key_id}/reset", status_code=201)
    def reset_key(key: ApiKey = Depends(owned_key), item: Application = Depends(owned_write),
                  db: Session = Depends(database)) -> Issued:
        if key_view(key).status not in ("active", "disabled"):
            raise HTTPException(409, "key_inactive")
        return issue(db, item, KeyInput(name=key.name, expires_at=key.expires_at), key)

    @api.patch("/{app_id}/keys/{key_id}")
    def set_key_state(value: KeyState, key: ApiKey = Depends(owned_key), item: Application = Depends(owned_write),
                      db: Session = Depends(database)) -> KeyView:
        if key_view(key).status in ("revoked", "expired"):
            raise HTTPException(409, "key_inactive")
        if value.enabled and not item.enabled:
            raise HTTPException(409, "app_disabled")
        if key.enabled != value.enabled:
            key.enabled = value.enabled
            if not key.enabled:
                # A quick re-enable must not revive a connection between gateway checks.
                key.generation += 1
            event(db, item, "key.enable" if key.enabled else "key.disable", key=key)
            db.commit()
        return key_view(key)

    @api.post("/{app_id}/keys/{key_id}/revoke")
    def revoke(key: ApiKey = Depends(owned_key), item: Application = Depends(owned),
               db: Session = Depends(database)) -> KeyView:
        if not key.revoked_at:
            key.revoked_at = now()
            event(db, item, "key.revoke", key=key)
            db.commit()
        return key_view(key)

    @api.delete("/{app_id}/keys/{key_id}", status_code=204)
    def delete_key(key_id: str, item: Application = Depends(owned_write), db: Session = Depends(database)):
        key = db.scalar(select(ApiKey).filter_by(id=key_id, app_id=item.id).with_for_update())
        if not key:
            raise HTTPException(404, "key_missing")
        event(db, item, "key.delete", key=key)
        db.delete(key)
        db.commit()

    return api
