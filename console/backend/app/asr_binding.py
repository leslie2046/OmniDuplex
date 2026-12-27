"""Version-pinned ASR bindings, deliberately separate from the LLM resolver."""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re

from sqlalchemy import select

from .api_binding import Binding, MANAGED_REF, is_local, binding_is_current
from .models import ModelProvider, ProviderModel
from .provider_credentials import CredentialError, decrypt, model_identity
from .provider_presets import PRESETS, configured
from .asr_parameters import admitted_model, supported_provider, streaming_model, validated_asr


ASR_REF = "asr:"
ASR_ROUTE = re.compile(r"oda_[0-9a-f]{60}")


@dataclass(frozen=True)
class _ASRCandidate:
    binding: Binding
    credential: str | None = field(default=None, repr=False)
    identity: str | None = field(default=None, repr=False)
    ciphertext: str | None = field(default=None, repr=False)


def _available_asr_candidates(db, cfg, model_id=None):
    if not cfg.cascade_managed_upstream:
        return
    query = (select(ProviderModel, ModelProvider)
             .join(ModelProvider, ModelProvider.id == ProviderModel.provider_id)
             .where(ModelProvider.issuer == cfg.oidc_issuer, ModelProvider.enabled,
                    ProviderModel.enabled, ProviderModel.kind == "asr",
                    ModelProvider.preset_id.in_(tuple(p for p in PRESETS if supported_provider(p)))))
    if model_id is not None:
        query = query.where(ProviderModel.id == model_id)
    for m, p in db.execute(query.order_by(ModelProvider.name, ProviderModel.alias, ProviderModel.id)):
        if not configured(p, m) or not admitted_model(p.preset_id, m.model_id):
            continue
        credential = identity = ciphertext = None
        if streaming_model(p.preset_id, m.model_id):
            identity = model_identity(p.id, m.id) if m.credential_ciphertext else p.id
            ciphertext = m.credential_ciphertext or p.credential_ciphertext
            try:
                credential = decrypt(cfg.provider_key_dir, p.issuer, identity, ciphertext)
            except CredentialError:
                continue
            if not credential or credential.lstrip().startswith("{"):
                continue
        snapshot = json.dumps([cfg.oidc_issuer, p.id, p.version, m.id, m.version,
            p.preset_id, p.base_url, p.credential_ciphertext, m.model_id,
            m.credential_ciphertext, cfg.cascade_managed_upstream], separators=(",", ":")).encode()
        key = cfg.cascade_route_secret.get_secret_value().encode()
        route = "oda_" + hmac.new(key, b"omniduplex-managed-asr-v1\0" + snapshot, hashlib.sha256).hexdigest()[:60]
        binding = Binding(m.id, p.id, p.version, m.version, m.model_id, m.alias, p.name,
                          cfg.cascade_managed_upstream, ASR_REF + m.id, route)
        yield _ASRCandidate(binding, credential, identity, ciphertext)


def available_asr(db, cfg, model_id=None):
    for candidate in _available_asr_candidates(db, cfg, model_id):
        yield candidate.binding


def resolve_asr(db, cfg, app, llm_binding):
    if (app.model != "cascade" or not app.asr_model_id or llm_binding is None
            or not (is_local(llm_binding) or llm_binding.connection_ref.startswith(MANAGED_REF))
            or llm_binding.upstream != cfg.cascade_managed_upstream):
        return None
    return next(available_asr(db, cfg, app.asr_model_id), None)


def managed_asr_config(db, cfg, descriptor):
    if (not isinstance(descriptor, dict) or set(descriptor) not in ({"route", "connection_ref", "model_id"}, {"route","connection_ref","model_id","parameters"})
            or not all(isinstance(descriptor.get(k), str) for k in ("route","connection_ref","model_id"))
            or not ASR_ROUTE.fullmatch(descriptor["route"])
            or not descriptor["connection_ref"].startswith(ASR_REF)
            or not 1 <= len(descriptor["model_id"]) <= 120):
        return None
    mid = descriptor["connection_ref"][len(ASR_REF):]
    if not 1 <= len(mid) <= 36:
        return None
    candidate = next(_available_asr_candidates(db, cfg, mid), None)
    binding = candidate.binding if candidate is not None else None
    if (binding is None or binding.worker_route != descriptor["route"]
            or binding.model_id != descriptor["model_id"]):
        return None
    p, m = db.get(ModelProvider, binding.provider_id), db.get(ProviderModel, binding.id)
    if (p is None or m is None or p.issuer != cfg.oidc_issuer or not p.enabled or not m.enabled
            or m.provider_id != p.id or m.kind != "asr" or p.version != binding.provider_version
            or m.version != binding.model_version or m.model_id != binding.model_id):
        return None
    identity = model_identity(p.id, m.id) if m.credential_ciphertext else p.id
    ciphertext = m.credential_ciphertext or p.credential_ciphertext
    try:
        if candidate.credential is not None:
            # The original checks above still validate this model and provider.
            # Reuse only a successfully checked credential from this same request.
            if (identity, ciphertext) != (candidate.identity, candidate.ciphertext):
                return None
            key = candidate.credential
        else:
            key = decrypt(cfg.provider_key_dir, p.issuer, identity, ciphertext)
    except CredentialError:
        return None
    result = {"provider": p.preset_id, "base_url": p.base_url, "model": m.model_id, "api_key": key}
    if streaming_model(p.preset_id, m.model_id):
        if key.lstrip().startswith("{") or "parameters" not in descriptor:
            return None
        try:
            result["parameters"] = validated_asr(p.preset_id, m.model_id, descriptor["parameters"])
        except ValueError:
            return None
        if result["parameters"] != descriptor["parameters"]:
            return None
    elif "parameters" in descriptor:
        return None
    # Batch ASR still uses its original one-time decrypt and version checks.
    if candidate.credential is not None and not binding_is_current(db, cfg, binding, "asr"):
        return None
    return result
