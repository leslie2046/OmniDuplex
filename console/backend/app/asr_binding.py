"""Version-pinned ASR bindings, deliberately separate from the LLM resolver."""
import hashlib
import hmac
import json
import re

from sqlalchemy import select

from .api_binding import Binding, MANAGED_REF, is_local
from .models import ModelProvider, ProviderModel
from .provider_credentials import CredentialError, decrypt, model_identity
from .provider_presets import configured

ASR_PRESETS = frozenset(("siliconflow", "vllm", "xinference"))
ASR_REF = "asr:"
ASR_ROUTE = re.compile(r"oda_[0-9a-f]{60}")


def available_asr(db, cfg, model_id=None):
    if not cfg.api_asr_enabled or not cfg.cascade_api_dynamic_upstream:
        return
    query = (select(ProviderModel, ModelProvider)
             .join(ModelProvider, ModelProvider.id == ProviderModel.provider_id)
             .where(ModelProvider.issuer == cfg.oidc_issuer, ModelProvider.enabled,
                    ProviderModel.enabled, ProviderModel.kind == "asr",
                    ModelProvider.preset_id.in_(ASR_PRESETS)))
    if model_id is not None:
        query = query.where(ProviderModel.id == model_id)
    for m, p in db.execute(query.order_by(ModelProvider.name, ProviderModel.alias, ProviderModel.id)):
        if not configured(p, m):
            continue
        snapshot = json.dumps([cfg.oidc_issuer, p.id, p.version, m.id, m.version,
            p.preset_id, p.base_url, p.credential_ciphertext, m.model_id,
            m.credential_ciphertext, cfg.cascade_api_dynamic_upstream], separators=(",", ":")).encode()
        key = cfg.cascade_api_route_secret.get_secret_value().encode()
        route = "oda_" + hmac.new(key, b"omniduplex-managed-asr-v1\0" + snapshot, hashlib.sha256).hexdigest()[:60]
        yield Binding(m.id, p.id, p.version, m.version, m.model_id, m.alias, p.name,
                      cfg.cascade_api_dynamic_upstream, ASR_REF + m.id, route)


def resolve_asr(db, cfg, app, llm_binding):
    if (app.model != "cascade-api" or not app.asr_model_id or llm_binding is None
            or not (is_local(llm_binding) or llm_binding.connection_ref.startswith(MANAGED_REF))
            or llm_binding.upstream != cfg.cascade_api_dynamic_upstream):
        return None
    return next(available_asr(db, cfg, app.asr_model_id), None)


def managed_asr_config(db, cfg, descriptor):
    if (not isinstance(descriptor, dict) or set(descriptor) != {"route", "connection_ref", "model_id"}
            or not all(isinstance(v, str) for v in descriptor.values())
            or not ASR_ROUTE.fullmatch(descriptor["route"])
            or not descriptor["connection_ref"].startswith(ASR_REF)
            or not 1 <= len(descriptor["model_id"]) <= 120):
        return None
    mid = descriptor["connection_ref"][len(ASR_REF):]
    if not 1 <= len(mid) <= 36:
        return None
    binding = next(available_asr(db, cfg, mid), None)
    if (binding is None or binding.worker_route != descriptor["route"]
            or binding.model_id != descriptor["model_id"]):
        return None
    p, m = db.get(ModelProvider, binding.provider_id), db.get(ProviderModel, binding.id)
    if (p is None or m is None or p.issuer != cfg.oidc_issuer or not p.enabled or not m.enabled
            or m.provider_id != p.id or m.kind != "asr" or p.version != binding.provider_version
            or m.version != binding.model_version or m.model_id != binding.model_id):
        return None
    try:
        key = decrypt(cfg.provider_key_dir, p.issuer,
            model_identity(p.id, m.id) if m.credential_ciphertext else p.id,
            m.credential_ciphertext or p.credential_ciphertext)
    except CredentialError:
        return None
    return {"provider": p.preset_id, "base_url": p.base_url, "model": m.model_id, "api_key": key}
