"""Version-pinned ASR bindings, deliberately separate from the LLM resolver."""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re

from sqlalchemy import select

from .api_binding import Binding, MANAGED_REF, is_local, binding_is_current, monitor_rows, RouteValidation, validation_digest
from .models import ModelProvider, ProviderModel
from .provider_credentials import CredentialError, decrypt, model_identity, key_fingerprint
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


def binding_for(cfg, m, p):
    snapshot = json.dumps([cfg.oidc_issuer, p.id, p.version, m.id, m.version,
        p.preset_id, p.base_url, p.credential_ciphertext, m.model_id,
        m.credential_ciphertext, cfg.cascade_managed_upstream], separators=(",", ":")).encode()
    key = cfg.cascade_route_secret.get_secret_value().encode()
    route = "oda_" + hmac.new(key, b"omniduplex-managed-asr-v1\0" + snapshot, hashlib.sha256).hexdigest()[:60]
    return Binding(m.id, p.id, p.version, m.version, m.model_id, m.alias, p.name,
                      cfg.cascade_managed_upstream, ASR_REF + m.id, route)


def _available_asr_candidates(db, cfg, model_id=None, *, observe_validation=None):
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
        key_digests = []
        if streaming_model(p.preset_id, m.model_id):
            identity = model_identity(p.id, m.id) if m.credential_ciphertext else p.id
            ciphertext = m.credential_ciphertext or p.credential_ciphertext
            try:
                credential = decrypt(cfg.provider_key_dir, p.issuer, identity, ciphertext,
                                     **({"observe_key": key_digests.append} if observe_validation is not None else {}))
            except CredentialError:
                continue
            if not credential or credential.lstrip().startswith("{"):
                continue
        binding = binding_for(cfg, m, p)
        if observe_validation is not None:
            observe_validation(RouteValidation(validation_digest(m, p),
                                               key_digests[0] if key_digests else None))
        yield _ASRCandidate(binding, credential, identity, ciphertext)


def available_asr(db, cfg, model_id=None):
    for candidate in _available_asr_candidates(db, cfg, model_id):
        yield candidate.binding


def resolve_asr(db, cfg, app, llm_binding, *, observe_validation=None):
    if (app.model != "cascade" or not app.asr_model_id or llm_binding is None
            or not (is_local(llm_binding) or llm_binding.connection_ref.startswith(MANAGED_REF))
            or llm_binding.upstream != cfg.cascade_managed_upstream):
        return None
    candidate = next(_available_asr_candidates(db, cfg, app.asr_model_id,
                                               observe_validation=observe_validation), None)
    return candidate.binding if candidate else None


def recheck_asr(db, cfg, app, llm_binding, binding, validation):
    if (binding is None or validation is None or app.asr_model_id != binding.id
            or app.model != "cascade" or llm_binding is None
            or not (is_local(llm_binding) or llm_binding.connection_ref.startswith(MANAGED_REF))
            or llm_binding.upstream != cfg.cascade_managed_upstream
            or binding.upstream != cfg.cascade_managed_upstream):
        return resolve_asr(db, cfg, app, llm_binding) == binding
    rows = monitor_rows(db, cfg, binding, "asr")
    if rows is None:
        return False
    m, p = rows
    if (not configured(p, m) or not supported_provider(p.preset_id)
            or not admitted_model(p.preset_id, m.model_id)):
        return False
    if (validation_digest(m, p) == validation.metadata_digest
            and (not streaming_model(p.preset_id, m.model_id)
                 or (validation.key_digest is not None
                     and key_fingerprint(cfg.provider_key_dir, p.issuer) == validation.key_digest))):
        # Still check the current signing secret and exact original route proof.
        return binding_for(cfg, m, p) == binding
    # A changed/unreadable issuer key or unversioned metadata is not a cache hit.
    # Preserve full resolver semantics on this exceptional path.
    return resolve_asr(db, cfg, app, llm_binding) == binding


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
