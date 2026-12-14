"""Resolve server-owned fixed, shared and Console-managed API LLM routes."""
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import re

from sqlalchemy import select

from .models import ModelProvider, ProviderModel

MANAGED_ROUTE = re.compile(r"odm_[0-9a-f]{60}")
MANAGED_REF = "model:"
OFFICIAL_ROOTS = {
    "https://api.siliconflow.cn/v1": "siliconflow",
    "https://api.siliconflow.com/v1": "siliconflow",
    "https://api.deepseek.com": "deepseek",
    "https://api.deepseek.com/v1": "deepseek",
    "https://dashscope.aliyuncs.com/compatible-mode/v1": "qwen",
    "https://dashscope-intl.aliyuncs.com/compatible-mode/v1": "qwen",
    "https://api.minimaxi.com/v1": "minimax",
    "https://api.minimaxi.com/anthropic": "minimax",
    "https://api.minimax.io/v1": "minimax",
    "https://api.minimax.io/anthropic": "minimax",
}
CLOUD = frozenset(("siliconflow", "deepseek", "qwen", "minimax"))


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


def managed_config(slot, model_id):
    """Only deployment-approved connections; eligibility is not a live probe."""
    provider = slot.provider or OFFICIAL_ROOTS.get(slot.base_url, "openai")
    key = slot.api_key.get_secret_value()
    if len(key) > 8192 or (key and not re.fullmatch(r"[!-~]+", key)):
        return None
    if provider in CLOUD and (not slot.base_url.startswith("https://") or not key):
        return None
    if provider == "minimax" and not (slot.base_url.endswith("/anthropic")
            or slot.base_url in ("https://api.minimaxi.com/v1", "https://api.minimax.io/v1")):
        return None
    if provider == "openai" and slot.enable_thinking is not None:
        return None
    return {"provider": provider, "base_url": slot.base_url, "api_key": key,
            "model": model_id, "enable_thinking": slot.enable_thinking}


def managed_binding(cfg, m, p, slot):
    if not cfg.cascade_api_dynamic_upstream:
        return None
    config = managed_config(slot, m.model_id)
    if config is None:
        return None
    # Pin database versions and deployment configuration. Never expose a raw
    # password or API-key hash to the Head or clients.
    snapshot = json.dumps([cfg.oidc_issuer, p.id, p.version, m.id, m.version,
                           p.connection_ref, cfg.cascade_api_dynamic_upstream, config],
                          ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    key = cfg.cascade_api_route_secret.get_secret_value().encode()
    identity = "odm_" + hmac.new(key, b"omniduplex-managed-route-v1\0" + snapshot,
                                 hashlib.sha256).hexdigest()[:60]
    return Binding(m.id, p.id, p.version, m.version, m.model_id, m.alias, p.name,
                   cfg.cascade_api_dynamic_upstream, MANAGED_REF + m.id, identity)


def available(db, cfg, model_id=None):
    routes = {(r.connection_ref, r.model_id): r for r in cfg.cascade_api_routes.values()}
    managed = bool(cfg.cascade_api_dynamic_upstream)
    if not routes and not managed:
        return
    refs = set(cfg.provider_connections) if managed else {r[0] for r in routes}
    query = (select(ProviderModel, ModelProvider)
             .join(ModelProvider, ModelProvider.id == ProviderModel.provider_id)
             .where(ModelProvider.issuer == cfg.oidc_issuer, ModelProvider.enabled,
                    ProviderModel.enabled, ProviderModel.kind == "llm",
                    ModelProvider.connection_ref.in_(refs)))
    if not managed:
        query = query.where(ProviderModel.model_id.in_({r[1] for r in routes}))
    if model_id is not None:
        query = query.where(ProviderModel.id == model_id)
    for m, p in db.execute(query.order_by(ModelProvider.name, ProviderModel.alias, ProviderModel.id)):
        slot = cfg.provider_connections.get(p.connection_ref or "")
        if not slot or slot.base_url != p.base_url:
            continue
        route = routes.get((p.connection_ref, m.model_id))
        if route:
            # Existing explicitly configured routes retain priority.
            yield Binding(m.id, p.id, p.version, m.version, m.model_id,
                          m.alias, p.name, route.upstream, p.connection_ref, route.worker_route)
        elif managed:
            binding = managed_binding(cfg, m, p, slot)
            if binding is not None:
                yield binding


def resolve(db, cfg, app):
    if app.model != "cascade-api" or not app.provider_model_id:
        return None
    return next(available(db, cfg, app.provider_model_id), None)


def managed_route_config(db, cfg, descriptor):
    """Re-resolve an exact managed version; never downgrade to a static route."""
    if (not isinstance(descriptor, dict) or set(descriptor) != {"route", "connection_ref", "model_id"}
            or not all(isinstance(v, str) for v in descriptor.values())
            or not MANAGED_ROUTE.fullmatch(descriptor["route"])
            or not descriptor["connection_ref"].startswith(MANAGED_REF)
            or not 1 <= len(descriptor["model_id"]) <= 120):
        return None
    model_id = descriptor["connection_ref"][len(MANAGED_REF):]
    if not 1 <= len(model_id) <= 36:
        return None
    binding = next(available(db, cfg, model_id), None)
    if (binding is None or binding.worker_route != descriptor["route"]
            or binding.connection_ref != descriptor["connection_ref"]
            or binding.model_id != descriptor["model_id"]):
        return None
    provider = db.get(ModelProvider, binding.provider_id)
    if (provider is None or provider.issuer != cfg.oidc_issuer
            or not provider.enabled or provider.version != binding.provider_version):
        return None
    slot = cfg.provider_connections.get(provider.connection_ref or "")
    if not slot or slot.base_url != provider.base_url:
        return None
    return managed_config(slot, binding.model_id)
