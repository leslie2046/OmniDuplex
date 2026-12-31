from .model_display import model_label
"""Admin-only fixed provider catalog and encrypted database credentials."""
import secrets
import json
import re
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy import select, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import Application, Audit, ModelProvider, ProviderModel, User
from .access import lock_access
from .provider_credentials import CredentialError, decrypt, encrypt, existing_credentials, model_identity
from .provider_presets import PRESETS, TTS_ONLY_PRESETS, compatible_origin, configured, preset_id, valid_root
from .provider_discovery import discover_models, supports_discovery
from .asr_parameters import asr_presets, is_stream_model, streaming_model
from .probe_guard import provider_probe_running
from .credential_preview import contains_mask, key_preview
from .tts_admin import mount_voice_routes
from .tts_catalog import (VoiceView, XfyunCredentialError, adapter_for, credential_fields, ensure_tts_presets, official_voices,
                          listed_tts_model, preset_tts_models, voice_catalog_capabilities, voice_directory, voice_snapshot, xfyun_credentials)


class VoiceCatalogCredentials(BaseModel):
    """Separate read-only management credential; never sent to the TTS worker."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    project: str = Field(min_length=1, max_length=128)
    access_key_id: SecretStr | None = None
    secret_access_key: SecretStr | None = None

    @field_validator("access_key_id")
    @classmethod
    def valid_access_key_id(cls, value):
        # The AK is inserted into the Authorization Credential field. Keep its
        # existing delimiter restrictions, unlike the opaque HMAC secret.
        if value is not None:
            raw = value.get_secret_value()
            if not re.fullmatch(r"[A-Za-z0-9_+/=-]{1,256}", raw) or contains_mask(raw):
                raise ValueError("Invalid voice catalog credentials")
        return value

    @field_validator("secret_access_key", mode="before")
    @classmethod
    def valid_secret_access_key(cls, value):
        # The SK is only a HMAC key, never interpolated into an HTTP header.
        # Validate before Pydantic strips whitespace so the bytes are exact.
        raw = value.get_secret_value() if isinstance(value, SecretStr) else value
        if isinstance(raw, str):
            if len(raw) > 256 or not re.fullmatch(r"[!-~]+", raw) or contains_mask(raw):
                raise ValueError("Invalid voice catalog credentials")
        return value

    @field_validator("project")
    @classmethod
    def valid_project(cls, value):
        if not value.isprintable():
            raise ValueError("Invalid project")
        return value


class ProviderInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    base_url: str = Field(min_length=1, max_length=1024)
    connection_ref: str | None = Field(default=None, max_length=64)
    enabled: bool = True
    # Omitted/null preserves a saved credential; explicit empty string clears it.
    api_key: SecretStr | None = None
    # Omit to retain; explicit null clears this separate management credential.
    voice_catalog: VoiceCatalogCredentials | None = None

    @field_validator("api_key")
    @classmethod
    def valid_key(cls, value):
        if value is not None:
            raw = value.get_secret_value()
            if len(raw) > 8192 or contains_mask(raw) or (raw and not re.fullmatch(r"[!-~]+", raw)):
                raise ValueError("Invalid provider API key")
        return value

    @field_validator("base_url")
    @classmethod
    def valid_url(cls, value):
        try:
            target = urlsplit(value)
            if (target.scheme not in {"http", "https"} or not target.hostname or
                    target.username is not None or target.query or target.fragment or target.port == 0):
                raise ValueError()
        except ValueError:
            raise ValueError("Invalid provider URL") from None
        return value.rstrip("/")


class ProviderEdit(ProviderInput):
    version: int = Field(ge=1)


class ModelMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model_id: str = Field(min_length=1, max_length=120)
    alias: str = Field(max_length=120, default="")
    kind: Literal["llm", "asr", "tts"]
    enabled: bool = True


class ModelInput(ModelMetadata):
    # Omitted/null preserves the override; empty string returns to inheritance.
    api_key: SecretStr | None = None
    # Omitted preserves an existing override, null returns to adapter default.
    enable_thinking: bool | None = Field(default=None, strict=True)

    @field_validator("api_key")
    @classmethod
    def valid_key(cls, value):
        return ProviderInput.valid_key(value)


class ModelEdit(ModelInput):
    version: int = Field(ge=1)


class TTSInventory(BaseModel):
    preset: bool
    official_voices: int
    custom_voices: int = 0
    voice_sync: bool = False
    voice_synced: bool = False
    voice_sources: list[str] | None = None
    voice_catalog_credentials: Literal["ak_sk_project", "api_key"] | None = None
    voice_catalog_adapter: Literal["qwen", "volcengine", "minimax"] | None = None
    sync_voice_kind: Literal["account", "clone"] | None = None
    system_catalog: bool | None = None
    description: str | None = None


class ModelView(ModelMetadata):
    id: str
    version: int = Field(ge=1)
    app_count: int | None = None
    credential_source: Literal["model", "provider", "deployment", "none"] | None = None
    enable_thinking: bool | None = None
    tts_inventory: TTSInventory | None = None
    asr_streaming: bool | None = None


class ProviderView(BaseModel):
    id: str
    name: str
    base_url: str
    connection_ref: str | None = None  # retained wire compatibility; never a credential
    enabled: bool = True
    version: int
    configured: bool
    has_api_key: bool = False
    api_key_preview: str | None = None
    credential_mode: Literal["api_key", "app_access"] | None = None
    app_count: int | None = None
    voice_catalog_project: str | None = None
    models: list[ModelView]


class ConnectionSlot(BaseModel):
    ref: str
    base_url: str
    has_key: bool


class Catalog(BaseModel):
    providers: list[ProviderView]
    connections: list[ConnectionSlot]
    tts_presets: dict[str, dict[str, TTSInventory]] = Field(default_factory=dict)
    asr_presets: dict[str, list[str]] | None = None


class ProviderAppReference(BaseModel):
    id: str
    name: str
    model: Literal["cascade"]
    enabled: bool


class ProviderAppReferences(BaseModel):
    total: int
    items: list[ProviderAppReference]


class ReferencedAppDetail(ProviderAppReference):
    version: int
    llm_model: str | None
    asr_model: str | None
    tts_model: str | None = None


class RemovalItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)


class RemoveModels(BaseModel):
    model_config = ConfigDict(extra="forbid")
    models: list[RemovalItem] = Field(min_length=1, max_length=500)


class Discovery(BaseModel):
    kinds: dict[str, Literal["llm", "asr"]] = Field(default_factory=dict)
    model_ids: list[str]


class ImportModels(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_ids: list[str] = Field(min_length=1, max_length=100)
    kind: Literal["llm", "asr"]


class ImportItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: str
    kind: Literal["llm", "asr"]


class MixedImport(BaseModel):
    model_config = ConfigDict(extra="forbid")
    models: list[ImportItem] = Field(min_length=1, max_length=100)


def provider_router(cfg, database, admin):
    api = APIRouter(prefix="/api/admin/providers")

    def app_references(db, p):
        # Deduplicate apps which use both an ASR and an LLM in one provider.
        queries = []
        for field in (Application.provider_model_id, Application.asr_model_id, Application.tts_model_id):
            queries.append(select(Application.id.label("app_id"), field.label("model_id"))
                .join(User, User.id == Application.owner_id)
                .join(ProviderModel, ProviderModel.id == field)
                .where(User.issuer == p.issuer, Application.model == "cascade",
                       ProviderModel.provider_id == p.id))
        return queries[0].union(*queries[1:]).subquery()

    def app_counts(db, p):
        refs = app_references(db, p)
        return dict(db.execute(select(refs.c.model_id, func.count(refs.c.app_id))
                               .group_by(refs.c.model_id)).all())

    def model_view(db, p, m, counts=None):
        if counts is None:
            counts = app_counts(db, p)
        source = ("model" if m.credential_ciphertext else
                  "provider" if p.credential_ciphertext else "none")
        inventory = None
        if m.kind == "tts" and (adapter := adapter_for(p.preset_id, m.model_id)):
            spec = preset_tts_models(p.preset_id).get(m.model_id)
            voices, _ = voice_directory(db, m, p, adapter)
            official = sum(v.preset for v in voices)
            inventory = TTSInventory(preset=spec is not None, official_voices=official,
                                     custom_voices=len(voices)-official,
                                     **voice_catalog_capabilities(p.preset_id, m.model_id),
                                     voice_synced=voice_snapshot(p, m) is not None,
                                     description=spec.get("description") if spec else None)
        return ModelView(id=m.id, model_id=m.model_id, alias=m.alias, kind=m.kind,
                         enabled=m.enabled, version=m.version, app_count=counts.get(m.id, 0),
                         credential_source=source, enable_thinking=m.enable_thinking, tts_inventory=inventory,
                         asr_streaming=m.kind == "asr" and streaming_model(p.preset_id, m.model_id))

    def view(db, p):
        rows = db.scalars(select(ProviderModel).where(ProviderModel.provider_id == p.id)
                          .order_by(ProviderModel.alias, ProviderModel.id)).all()
        counts = app_counts(db, p)
        preview = None
        credential_mode = None
        if p.credential_ciphertext:
            try:
                raw = decrypt(cfg.provider_key_dir, p.issuer, p.id, p.credential_ciphertext)
                structured = p.preset_id == "xfyun"
                if p.preset_id == "volcengine":
                    structured = raw.lstrip().startswith("{")
                    credential_mode = "app_access" if structured else "api_key"
                if not structured:
                    preview = key_preview(raw)
            except CredentialError:
                preview = "********"
        project = None
        if p.preset_id == "volcengine" and p.voice_catalog_ciphertext:
            try:
                project = json.loads(decrypt(cfg.provider_key_dir, p.issuer, "voice-catalog:" + p.id,
                                             p.voice_catalog_ciphertext))["project"]
            except (CredentialError, ValueError, TypeError, KeyError):
                pass
        return ProviderView(voice_catalog_project=project, id=p.id, name=p.name, base_url=p.base_url, connection_ref=p.connection_ref,
                            enabled=p.enabled, version=p.version, configured=configured(p),
                            has_api_key=bool(p.credential_ciphertext), api_key_preview=preview, credential_mode=credential_mode,
                            app_count=db.scalar(select(func.count(func.distinct(app_references(db, p).c.app_id)))),
                            models=[model_view(db, p, m, counts) for m in rows
                                    if (m.kind != "tts" or listed_tts_model(p.preset_id, m.model_id))
                                    and compatible_origin(p.preset_id, p.base_url, m.kind, m.model_id)])

    def owned(db, actor, provider_id):
        p = db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id,
                      ModelProvider.issuer == actor.issuer, ModelProvider.preset_id.is_not(None)).with_for_update())
        if not p:
            raise HTTPException(404, "unknown_provider")
        return p

    def owned_model(db, p, model_id):
        m = db.scalar(select(ProviderModel).where(ProviderModel.id == model_id,
                      ProviderModel.provider_id == p.id).with_for_update())
        if not m:
            raise HTTPException(404, "unknown_model")
        return m

    def validate_connection(value, preset):
        if value.connection_ref is not None or not valid_root(preset, value.base_url):
            raise HTTPException(422, "invalid_provider_connection")

    def validate_key_format(p, raw):
        if p.preset_id == "xfyun":
            try:
                xfyun_credentials(raw)
            except XfyunCredentialError:
                raise HTTPException(422, "invalid_xfyun_credentials") from None
        if p.preset_id == "volcengine" and raw.lstrip().startswith("{"):
            try:
                credential_fields(raw, {"app_id", "key"})
            except ValueError:
                raise HTTPException(422, "invalid_volcengine_credentials") from None

    def save_key(db, p, value):
        if value.api_key is None:
            if p.credential_ciphertext and p.base_url != value.base_url:
                raise HTTPException(422, "provider_key_required_for_url_change")
            return
        raw = value.api_key.get_secret_value()
        if not raw:
            p.credential_ciphertext = None
            return
        validate_key_format(p, raw)
        existing = existing_credentials(db, p.issuer)
        try:
            p.credential_ciphertext = encrypt(cfg.provider_key_dir, p.issuer, p.id, raw, create=not existing)
        except CredentialError:
            raise HTTPException(503, "provider_credential_unavailable") from None

    def save_voice_catalog(db, p, value):
        if "voice_catalog" not in value.model_fields_set:
            return
        if p.preset_id != "volcengine":
            raise HTTPException(422, "voice_catalog_unsupported")
        entry = value.voice_catalog
        if entry is None:
            p.voice_catalog_ciphertext = None
            return
        if (entry.access_key_id is None) != (entry.secret_access_key is None):
            raise HTTPException(422, "voice_catalog_credentials_incomplete")
        try:
            if entry.access_key_id is not None:
                raw = {"ak": entry.access_key_id.get_secret_value(), "sk": entry.secret_access_key.get_secret_value()}
            elif p.voice_catalog_ciphertext:
                raw = json.loads(decrypt(cfg.provider_key_dir, p.issuer, "voice-catalog:" + p.id,
                                         p.voice_catalog_ciphertext))
                if set(raw) != {"project", "ak", "sk"}:
                    raise ValueError()
                if raw["project"] == entry.project:
                    return
            else:
                raise HTTPException(422, "voice_catalog_credentials_incomplete")
            raw["project"] = entry.project
            p.voice_catalog_ciphertext = encrypt(cfg.provider_key_dir, p.issuer, "voice-catalog:" + p.id,
                                                 json.dumps(raw, separators=(",", ":")),
                                                 create=not existing_credentials(db, p.issuer))
        except (CredentialError, ValueError, TypeError, KeyError):
            raise HTTPException(503, "provider_credential_unavailable") from None

    def save_model_key(db, p, m, value):
        if value.api_key is None:
            if m.credential_ciphertext and (m.model_id, m.kind) != (value.model_id, value.kind):
                raise HTTPException(422, "model_key_required_for_identity_change")
            return
        raw = value.api_key.get_secret_value()
        if not raw:
            m.credential_ciphertext = None
            return
        if p.connection_ref is not None:
            # Reconfigure legacy provider rows before saving a model key.
            raise HTTPException(409, "model_key_requires_managed_provider")
        validate_key_format(p, raw)
        try:
            m.credential_ciphertext = encrypt(cfg.provider_key_dir, p.issuer, model_identity(p.id, m.id),
                raw, create=not existing_credentials(db, p.issuer))
        except CredentialError:
            raise HTTPException(503, "provider_credential_unavailable") from None

    def commit(db, actor, action, identifier):
        db.add(Audit(actor_id=actor.id, user_id=actor.id, action=action,
                     after=identifier, request_id=secrets.token_hex(16)))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "provider_duplicate") from None

    def check_version(row, version):
        if row.version != version:
            raise HTTPException(409, "provider_stale")

    def model_values(value):
        data = value.model_dump(exclude={"version", "api_key"})
        if "enable_thinking" not in value.model_fields_set:
            data.pop("enable_thinking", None)
        data["alias"] = data["alias"] or data["model_id"]
        return data

    def validate_thinking(p, value, model=None):
        effective = (value.enable_thinking if "enable_thinking" in value.model_fields_set
                     else model.enable_thinking if model is not None else None)
        if effective is not None and (value.kind != "llm" or p.connection_ref is not None
                                      or p.preset_id not in PRESETS):
            raise HTTPException(422, "thinking_requires_managed_llm")

    def validate_tts_kind(p, value, existing=None):
        if not compatible_origin(p.preset_id, p.base_url, value.kind, value.model_id):
            raise HTTPException(422, "provider_model_category_mismatch")
        if value.kind == "tts":
            unchanged = existing is not None and existing.kind == value.kind and existing.model_id == value.model_id
            if (not adapter_for(p.preset_id, value.model_id) or
                    not unchanged and not listed_tts_model(p.preset_id, value.model_id)):
                raise HTTPException(422, "unsupported_tts_model")
        elif value.kind == "asr" and streaming_model(p.preset_id, value.model_id):
            return
        elif p.preset_id in TTS_ONLY_PRESETS or value.kind == "asr" and is_stream_model(value.model_id):
            raise HTTPException(422, "provider_model_category_mismatch")

    @api.get("")
    def catalog(actor: User = Depends(admin), db: Session = Depends(database)) -> Catalog:
        rows = db.scalars(select(ModelProvider).where(ModelProvider.issuer == actor.issuer,
                          ModelProvider.preset_id.is_not(None))
                          .order_by(ModelProvider.name, ModelProvider.id)).all()
        presets = {preset: {mid: TTSInventory(preset=True, official_voices=len(profile.get("voices", ())),
                                               **voice_catalog_capabilities(preset, mid),
                                               description=profile.get("description"))
                            for mid, profile in models.items()}
                   for preset in PRESETS if (models := preset_tts_models(preset))}
        streams = asr_presets()
        for p in rows:
            preset = p.preset_id
            if preset in presets:
                presets[preset] = {mid: item for mid, item in presets[preset].items()
                                   if compatible_origin(preset, p.base_url, "tts", mid)}
            if preset in streams:
                streams[preset] = [mid for mid in streams[preset]
                                   if compatible_origin(preset, p.base_url, "asr", mid)]
        return Catalog(providers=[view(db, p) for p in rows], connections=[], tts_presets=presets,
                       asr_presets=streams)

    @api.get("/tts-presets/{preset}/voices")
    def preset_voices(preset: str, model_id: str = Query(max_length=120),
                      actor: User = Depends(admin)) -> list[VoiceView]:
        spec = preset_tts_models(preset).get(model_id)
        if spec is None:
            raise HTTPException(404, "unknown_tts_model")
        return official_voices(spec)

    @api.post("", status_code=201)
    def create(value: ProviderInput, actor: User = Depends(admin), db: Session = Depends(database)) -> ProviderView:
        # This configures a built-in preset, never registers a new provider type.
        preset = preset_id(value.name)
        if not preset:
            raise HTTPException(422, "unknown_provider_preset")
        validate_connection(value, preset)
        lock_access(db)
        if db.scalar(select(ModelProvider.id).where(ModelProvider.issuer == actor.issuer,
                                                    ModelProvider.preset_id == preset)):
            raise HTTPException(409, "provider_duplicate")
        p = ModelProvider(id="pv_" + uuid4().hex, issuer=actor.issuer, preset_id=preset,
                          name=PRESETS[preset][0], base_url=value.base_url, enabled=value.enabled)
        save_key(db, p, value)
        save_voice_catalog(db, p, value)
        db.add(p)
        ensure_tts_presets(db, p)
        commit(db, actor, "provider.configure", p.id)
        return view(db, p)

    @api.patch("/{provider_id}")
    def edit(provider_id: str, value: ProviderEdit, actor: User = Depends(admin),
             db: Session = Depends(database)) -> ProviderView:
        lock_access(db)
        p = owned(db, actor, provider_id)
        check_version(p, value.version)
        if provider_probe_running(db, cfg, provider_id=p.id):
            raise HTTPException(409, "probe_in_progress")
        if preset_id(value.name) != p.preset_id:
            raise HTTPException(422, "provider_identity_immutable")
        validate_connection(value, p.preset_id)
        if p.base_url != value.base_url and db.scalar(select(func.count()).select_from(ProviderModel).where(
                ProviderModel.provider_id == p.id, ProviderModel.credential_ciphertext.is_not(None))):
            # Do not forward an old model-specific key to a different server.
            raise HTTPException(422, "provider_model_keys_must_be_cleared")
        save_key(db, p, value)
        save_voice_catalog(db, p, value)
        p.base_url = value.base_url
        p.name = PRESETS[p.preset_id][0]
        p.enabled = value.enabled
        # Explicitly saving a preset migrates it away from an environment slot.
        p.connection_ref = None
        p.version += 1
        ensure_tts_presets(db, p)
        commit(db, actor, "provider.update", p.id)
        return view(db, p)

    @api.delete("/{provider_id}", status_code=204)
    def remove(provider_id: str, version: int = Query(ge=1), actor: User = Depends(admin),
               db: Session = Depends(database)):
        p = owned(db, actor, provider_id)
        check_version(p, version)
        raise HTTPException(409, "provider_preset_cannot_delete")

    @api.get("/{provider_id}/models/{model_id}/apps")
    def model_app_references(provider_id: str, model_id: str, actor: User = Depends(admin),
                             db: Session = Depends(database),
                             page: int = Query(1, ge=1, le=1000000)) -> ProviderAppReferences:
        # Read-only and issuer-scoped. The same reference set drives counts and
        # list results, including disabled applications.
        p = db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id,
            ModelProvider.issuer == actor.issuer, ModelProvider.preset_id.is_not(None)))
        if p is None:
            raise HTTPException(404, "unknown_provider")
        m = db.scalar(select(ProviderModel.id).where(ProviderModel.provider_id == p.id,
                                                    ProviderModel.id == model_id))
        if m is None:
            raise HTTPException(404, "unknown_model")
        refs = app_references(db, p)
        query = (select(Application).join(refs, refs.c.app_id == Application.id)
                 .where(refs.c.model_id == m))
        total = db.scalar(select(func.count()).select_from(query.subquery()))
        rows = db.scalars(query.order_by(Application.name, Application.id)
                          .offset((page - 1) * 20).limit(20)).all()
        return ProviderAppReferences(total=total, items=[
            ProviderAppReference(id=a.id, name=a.name, model=a.model, enabled=a.enabled)
            for a in rows])

    @api.get("/referenced-apps/{app_id}", response_model_exclude_unset=True)
    def referenced_app(app_id: str, actor: User = Depends(admin),
                       db: Session = Depends(database)) -> ReferencedAppDetail:
        # A provider administrator may inspect the binding of a referenced app,
        # not act as its owner. Never expose API keys, tools or session contents.
        model_scope = (select(ProviderModel.id).join(ModelProvider,
                ModelProvider.id == ProviderModel.provider_id)
            .where(ModelProvider.issuer == actor.issuer, ModelProvider.preset_id.is_not(None)))
        a = db.scalar(select(Application).join(User, User.id == Application.owner_id)
            .where(Application.id == app_id, User.issuer == actor.issuer,
                   Application.model == "cascade",
                   or_(Application.provider_model_id.in_(model_scope),
                       Application.asr_model_id.in_(model_scope), Application.tts_model_id.in_(model_scope))))
        if a is None:
            raise HTTPException(404, "app_missing")

        def binding(mid):
            if mid is None:
                return None
            row = db.execute(select(ModelProvider.name, ProviderModel.model_id)
                .join(ProviderModel, ProviderModel.provider_id == ModelProvider.id)
                .where(ProviderModel.id == mid, ModelProvider.issuer == actor.issuer,
                       ModelProvider.preset_id.is_not(None))).one_or_none()
            return model_label(*row) if row else "绑定不可用"

        return ReferencedAppDetail(id=a.id, name=a.name, model=a.model, enabled=a.enabled,
            version=a.version, llm_model=binding(a.provider_model_id) if a.provider_model_id != "local-llm" else None, asr_model=binding(a.asr_model_id),
            **({"tts_model": binding(a.tts_model_id)} if a.tts_model_id else {}))

    @api.post("/{provider_id}/models", status_code=201)
    async def create_model(provider_id: str, value: ModelInput, actor: User = Depends(admin),
                     db: Session = Depends(database)) -> ModelView:
        lock_access(db)
        p = owned(db, actor, provider_id)
        validate_thinking(p, value)
        validate_tts_kind(p, value)
        if value.kind == "tts" and value.model_id in preset_tts_models(p.preset_id):
            existing = db.scalar(select(ProviderModel).where(ProviderModel.provider_id == p.id,
                                 ProviderModel.kind == "tts", ProviderModel.model_id == value.model_id))
            if existing is not None:
                if value.api_key is not None or (value.alias and existing.alias != value.alias) or existing.enabled != value.enabled:
                    raise HTTPException(409, "provider_duplicate")
                return model_view(db, p, existing)
        # Streaming ASR presets are registered explicitly, like the other
        # fixed speech protocols. The compatible chat catalog can omit them.
        if (value.kind == "asr" and streaming_model(p.preset_id, value.model_id)
                and supports_discovery(p.preset_id, p.base_url)):
            if not p.enabled or p.connection_ref is not None or not (configured(p) or value.api_key):
                raise HTTPException(409, "provider_unconfigured")
        elif value.kind != "tts" and p.connection_ref is None and supports_discovery(p.preset_id, p.base_url):
            override = value.api_key.get_secret_value() if value.api_key else None
            p, kinds = await verified_catalog(db, actor, p, override=override)
            if kinds.get(value.model_id) != value.kind:
                raise HTTPException(422, "provider_model_category_mismatch")
        if db.scalar(select(func.count()).select_from(ProviderModel).where(
                ProviderModel.provider_id == p.id)) >= 500:
            raise HTTPException(409, "provider_model_limit")
        m = ProviderModel(id="pm_" + uuid4().hex, provider_id=p.id, **model_values(value))
        save_model_key(db, p, m, value)
        db.add(m)
        commit(db, actor, "provider.model.create", m.id)
        return model_view(db, p, m)

    @api.patch("/{provider_id}/models/{model_id}")
    async def edit_model(provider_id: str, model_id: str, value: ModelEdit, actor: User = Depends(admin),
                   db: Session = Depends(database)) -> ModelView:
        lock_access(db)
        p = owned(db, actor, provider_id)
        m = owned_model(db, p, model_id)
        check_version(m, value.version)
        if provider_probe_running(db, cfg, model_id=m.id):
            raise HTTPException(409, "probe_in_progress")
        if (m.kind != value.kind or (m.kind == "tts" and m.model_id != value.model_id)) and app_counts(db, p).get(m.id, 0):
            raise HTTPException(409, "provider_model_in_use")
        validate_tts_kind(p, value, m)
        if m.kind == "tts" and (m.kind, m.model_id) != (value.kind, value.model_id):
            raise HTTPException(409, "tts_model_identity_immutable")
        if ((m.model_id, m.kind) != (value.model_id, value.kind) and
                value.kind != "tts" and p.connection_ref is None and supports_discovery(p.preset_id, p.base_url)):
            p, kinds = await verified_catalog(db, actor, p)
            m = owned_model(db, p, model_id)
            check_version(m, value.version)
            if kinds.get(value.model_id) != value.kind:
                raise HTTPException(422, "provider_model_category_mismatch")
        if provider_probe_running(db, cfg, model_id=m.id):
            raise HTTPException(409, "probe_in_progress")
        if m.kind != value.kind and app_counts(db, p).get(m.id, 0):
            raise HTTPException(409, "provider_model_in_use")
        validate_thinking(p, value, m)
        save_model_key(db, p, m, value)
        for k, v in model_values(value).items():
            setattr(m, k, v)
        m.version += 1
        commit(db, actor, "provider.model.update", m.id)
        return model_view(db, p, m)

    @api.delete("/{provider_id}/models/{model_id}", status_code=204)
    def remove_model(provider_id: str, model_id: str, version: int = Query(ge=1),
                     actor: User = Depends(admin), db: Session = Depends(database)):
        lock_access(db)
        p = owned(db, actor, provider_id)
        m = removable(db, p, model_id, version, app_counts(db, p))
        db.delete(m)
        commit(db, actor, "provider.model.delete", model_id)

    def removable(db, p, model_id, version, counts):
        m = owned_model(db, p, model_id)
        check_version(m, version)
        if m.kind == "tts" and m.model_id in preset_tts_models(p.preset_id):
            raise HTTPException(409, "provider_preset_cannot_delete")
        if provider_probe_running(db, cfg, model_id=m.id):
            raise HTTPException(409, "probe_in_progress")
        if counts.get(m.id, 0):
            raise HTTPException(409, "provider_model_in_use")
        return m

    @api.post("/{provider_id}/models/remove-batch", status_code=204)
    def remove_batch(provider_id: str, value: RemoveModels, actor: User = Depends(admin),
                     db: Session = Depends(database)):
        lock_access(db)
        p = owned(db, actor, provider_id)
        if len({item.id for item in value.models}) != len(value.models):
            raise HTTPException(422, "duplicate_model")
        counts = app_counts(db, p)
        models = [removable(db, p, item.id, item.version, counts) for item in value.models]
        for model in models:
            db.delete(model)
        commit(db, actor, "provider.model.delete_batch", p.id)

    async def verified_catalog(db, actor, p, override=None):
        model_key = bool(override and not configured(p) and not p.connection_ref
                         and valid_root(p.preset_id, p.base_url))
        if not (configured(p) or model_key) or not p.enabled:
            raise HTTPException(409, "provider_unconfigured")
        try:
            key = override if model_key else decrypt(cfg.provider_key_dir, p.issuer, p.id, p.credential_ciphertext)
        except CredentialError:
            raise HTTPException(503, "provider_credential_unavailable") from None
        provider_id, base_url, preset = p.id, p.base_url, p.preset_id
        issuer, actor_id, version = actor.issuer, actor.id, p.version
        db.rollback()
        try:
            kinds = await discover_models(preset, base_url, key)
        finally:
            key = ""
        # Reacquire the access lock in the normal order before any writes.
        lock_access(db)
        if db.scalar(select(User.id).where(User.id == actor_id, User.issuer == issuer,
                User.status == "active", User.role == "admin")) is None:
            raise HTTPException(403, "admin_required")
        p = db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id,
            ModelProvider.issuer == issuer, ModelProvider.preset_id == preset).with_for_update())
        if p is None or p.version != version or not p.enabled or not (configured(p) or model_key):
            raise HTTPException(409, "provider_stale")
        return p, {mid: kind for mid, kind in kinds.items()
                   if compatible_origin(p.preset_id, p.base_url, kind, mid)}

    @api.post("/{provider_id}/discover")
    async def discover(provider_id: str, actor: User = Depends(admin), db: Session = Depends(database)) -> Discovery:
        _, kinds = await verified_catalog(db, actor, owned(db, actor, provider_id))
        return Discovery(model_ids=list(kinds), kinds=kinds)

    @api.post("/{provider_id}/import")
    async def import_models(provider_id: str, value: ImportModels | MixedImport, actor: User = Depends(admin),
                      db: Session = Depends(database)) -> ProviderView:
        lock_access(db)
        p = owned(db, actor, provider_id)
        if not configured(p) or not p.enabled:
            raise HTTPException(409, "provider_unconfigured")
        p, kinds = await verified_catalog(db, actor, p)
        if provider_probe_running(db, cfg, provider_id=p.id):
            raise HTTPException(409, "probe_in_progress")
        rows = db.scalars(select(ProviderModel).where(ProviderModel.provider_id == p.id)).all()
        ids = {(m.kind, m.model_id) for m in rows}
        aliases = {m.alias for m in rows}
        existing_kinds = {m.model_id: m.kind for m in rows}
        items = (value.models if isinstance(value, MixedImport) else
                 [ImportItem(model_id=name, kind=value.kind) for name in value.model_ids])
        for item in items:
            name = item.model_id.strip()
            if not name or len(name) > 120 or any(ord(c) < 32 or ord(c) == 127 for c in name):
                raise HTTPException(422, "invalid_model_id")
            if kinds.get(name) != item.kind:
                raise HTTPException(422, "provider_model_category_mismatch")
            if name in existing_kinds and existing_kinds[name] != item.kind:
                raise HTTPException(409, "provider_model_category_conflict")
            if (item.kind, name) in ids or name in aliases:
                continue
            if len(aliases) >= 500:
                raise HTTPException(409, "provider_model_limit")
            db.add(ProviderModel(id="pm_" + uuid4().hex, provider_id=p.id,
                                 model_id=name, alias=name, kind=item.kind, enabled=True))
            aliases.add(name)
            ids.add((item.kind, name))
        commit(db, actor, "provider.model.import", p.id)
        return view(db, p)

    mount_voice_routes(api, cfg, database, admin, owned, owned_model, commit)
    return api
