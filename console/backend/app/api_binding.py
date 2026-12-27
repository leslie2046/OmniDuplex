"""Resolve Console-managed API LLM routes."""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re

from sqlalchemy import select
from types import SimpleNamespace

from .models import ModelProvider, ProviderModel
from .provider_presets import configured
from .provider_credentials import CredentialError, decrypt, model_identity

MANAGED_ROUTE = re.compile(r"odm_[0-9a-f]{60}")
MANAGED_REF = "model:"


@dataclass(frozen=True)
class Binding:
    id: str
    provider_id: str
    provider_version: int
    model_version: int
    model_id: str
    alias: str
    provider_name: str
    upstream: str = field(repr=False)
    connection_ref: str = ''
    worker_route: str | None = None


def managed_config(p, m, key=""):
    if not configured(p, m):
        return None
    return {"provider": p.preset_id, "base_url": p.base_url, "api_key": key,
            "model": m.model_id, "enable_thinking": m.enable_thinking}


def managed_binding(cfg, m, p):
    if not cfg.cascade_managed_upstream or not configured(p, m):
        return None
    # Pin the row versions and non-secret identity. The authenticated ciphertext
    # is included in the HMAC snapshot; plaintext is only decrypted by resolver.
    snapshot = json.dumps([cfg.oidc_issuer, p.id, p.version, m.id, m.version,
                           p.preset_id, p.base_url, p.credential_ciphertext,
                           m.model_id, m.credential_ciphertext, m.enable_thinking, cfg.cascade_managed_upstream],
                          ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    key = cfg.cascade_route_secret.get_secret_value().encode()
    identity = "odm_" + hmac.new(key, b"omniduplex-managed-route-v1\0" + snapshot,
                                 hashlib.sha256).hexdigest()[:60]
    return Binding(m.id, p.id, p.version, m.version, m.model_id, m.alias, p.name,
                   cfg.cascade_managed_upstream, MANAGED_REF + m.id, identity)


def _llm_rows(db, cfg, model_id=None):
    if not cfg.cascade_managed_upstream:
        return
    query = (select(ProviderModel, ModelProvider)
             .join(ModelProvider, ModelProvider.id == ProviderModel.provider_id)
             .where(ModelProvider.issuer == cfg.oidc_issuer, ModelProvider.enabled,
                    ProviderModel.enabled, ProviderModel.kind == "llm"))
    if model_id is not None:
        query = query.where(ProviderModel.id == model_id)
    yield from db.execute(query.order_by(ModelProvider.name, ProviderModel.alias, ProviderModel.id))


def available(db, cfg, model_id=None):
    for m, p in _llm_rows(db, cfg, model_id):
        binding = managed_binding(cfg, m, p)
        if binding is not None:
            yield binding


LOCAL_LLM = "local-llm"


def local_llm(cfg):
    return Binding(LOCAL_LLM, "", 0, 0, "local", "本地 LLM", "本地推理",
                   cfg.cascade_managed_upstream, "local")


def is_local(binding):
    return getattr(binding, "id", None) == LOCAL_LLM


def resolve(db, cfg, app):
    if app.model != "cascade":
        return None
    if app.provider_model_id == LOCAL_LLM or (
            app.provider_model_id is None and (app.asr_model_id or app.tts_model_id)):
        # An explicitly selected API ASR or TTS needs the managed Head, which
        # can still use its local LLM.
        return local_llm(cfg) if cfg.cascade_managed_upstream else None
    return next(available(db, cfg, app.provider_model_id), None) if app.provider_model_id else None


def binding_is_current(db, cfg, binding, kind):
    """Fresh scalar read, not an ORM identity-map hit or directory rebuild."""
    return db.scalar(
        select(ProviderModel.id).join(ModelProvider, ModelProvider.id == ProviderModel.provider_id)
        .where(ModelProvider.issuer == cfg.oidc_issuer,
               ModelProvider.id == binding.provider_id, ModelProvider.enabled,
               ModelProvider.version == binding.provider_version, ModelProvider.connection_ref.is_(None),
               ProviderModel.id == binding.id, ProviderModel.enabled,
               ProviderModel.version == binding.model_version, ProviderModel.kind == kind,
               ProviderModel.model_id == binding.model_id)
    ) is not None


def monitor_rows(db, cfg, binding, kind):
    """Read current route metadata, deliberately excluding the voice snapshot."""
    model_columns = (ProviderModel.id, ProviderModel.provider_id, ProviderModel.kind,
                     ProviderModel.model_id, ProviderModel.alias, ProviderModel.version,
                     ProviderModel.credential_ciphertext, ProviderModel.enable_thinking)
    provider_columns = (ModelProvider.id, ModelProvider.issuer, ModelProvider.name,
                        ModelProvider.preset_id, ModelProvider.base_url, ModelProvider.version,
                        ModelProvider.connection_ref, ModelProvider.credential_ciphertext,
                        ModelProvider.voice_catalog_ciphertext)
    row = db.execute(
        select(*model_columns, *provider_columns)
        .join(ModelProvider, ModelProvider.id == ProviderModel.provider_id)
        .where(ModelProvider.issuer == cfg.oidc_issuer,
               ModelProvider.id == binding.provider_id, ModelProvider.enabled,
               ModelProvider.version == binding.provider_version,
               ProviderModel.id == binding.id, ProviderModel.enabled,
               ProviderModel.version == binding.model_version, ProviderModel.kind == kind)
    ).one_or_none()
    if row is None:
        return None
    # Scalar projection cannot accidentally reuse an ORM identity-map row.
    return (SimpleNamespace(**{col.key: value for col, value in zip(model_columns, row)}),
            SimpleNamespace(**{col.key: value for col, value in zip(provider_columns, row[len(model_columns):])}))


@dataclass(frozen=True)
class RouteValidation:
    # Authorization proof only, never a reusable credential or provider config.
    metadata_digest: bytes = field(repr=False)
    key_digest: bytes | None = field(default=None, repr=False)


def validation_digest(m, p):
    """Detect unversioned credential/metadata drift too; don't retain ciphertext."""
    return hashlib.sha256(json.dumps([
        p.issuer, p.id, p.name, p.version, p.preset_id, p.base_url, p.connection_ref,
        p.credential_ciphertext, p.voice_catalog_ciphertext,
        m.id, m.provider_id, m.kind, m.model_id, m.alias, m.version, m.credential_ciphertext, m.enable_thinking,
    ], separators=(",", ":")).encode()).digest()


def managed_route_config(db, cfg, descriptor, *, observe_validation=None):
    """Re-resolve the exact provider and model versions attached to the session."""
    if (not isinstance(descriptor, dict) or set(descriptor) != {"route", "connection_ref", "model_id"}
            or not all(isinstance(v, str) for v in descriptor.values())
            or not MANAGED_ROUTE.fullmatch(descriptor["route"])
            or not descriptor["connection_ref"].startswith(MANAGED_REF)
            or not 1 <= len(descriptor["model_id"]) <= 120):
        return None
    model_id = descriptor["connection_ref"][len(MANAGED_REF):]
    if not 1 <= len(model_id) <= 36:
        return None
    rows = next(_llm_rows(db, cfg, model_id), None)
    if rows is None:
        return None
    model, provider = rows
    binding = managed_binding(cfg, model, provider)
    if (binding is None or binding.worker_route != descriptor["route"]
            or binding.connection_ref != descriptor["connection_ref"]
            or binding.model_id != descriptor["model_id"]):
        return None
    keys = []
    options = {"observe_key": keys.append} if observe_validation is not None else {}
    try:
        if model.credential_ciphertext:
            key = decrypt(cfg.provider_key_dir, provider.issuer, model_identity(provider.id, model.id),
                          model.credential_ciphertext, **options)
        else:
            key = decrypt(cfg.provider_key_dir, provider.issuer, provider.id, provider.credential_ciphertext, **options)
    except CredentialError:
        # Never fall back to the provider when an explicit override cannot be decrypted.
        return None
    result = managed_config(provider, model, key)
    # The original row pair came from the same authorized query. Check current
    # issuer/enable/version before returning, not an ORM identity-map lookup.
    if result is None or not binding_is_current(db, cfg, binding, "llm"):
        return None
    if observe_validation is not None:
        observe_validation(binding, RouteValidation(validation_digest(model, provider), keys[0] if keys else None))
    return result
