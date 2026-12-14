"""Route an app to a deployment-owned, fixed API LLM Head.

The API worker still owns its provider credentials and startup model.
No external URL, API key, or arbitrary model ID comes from a client.
"""
from dataclasses import dataclass, field

from sqlalchemy import select

from .models import ModelProvider, ProviderModel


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


def available(db, cfg, model_id=None):
    routes = {(r.connection_ref, r.model_id): r for r in cfg.cascade_api_routes.values()}
    if not routes:
        return
    query = (select(ProviderModel, ModelProvider)
             .join(ModelProvider, ModelProvider.id == ProviderModel.provider_id)
             .where(ModelProvider.issuer == cfg.oidc_issuer, ModelProvider.enabled,
                    ProviderModel.enabled, ProviderModel.kind == "llm",
                    ModelProvider.connection_ref.in_({r[0] for r in routes}),
                    ProviderModel.model_id.in_({r[1] for r in routes})))
    if model_id is not None:
        query = query.where(ProviderModel.id == model_id)
    for m, p in db.execute(query.order_by(ModelProvider.name, ProviderModel.alias, ProviderModel.id)):
        slot = cfg.provider_connections.get(p.connection_ref or "")
        route = routes.get((p.connection_ref, m.model_id))
        if slot and slot.base_url == p.base_url and route:
            yield Binding(m.id, p.id, p.version, m.version, m.model_id,
                          m.alias, p.name, route.upstream)


def resolve(db, cfg, app):
    if app.model != "cascade-api" or not app.provider_model_id:
        return None
    return next(available(db, cfg, app.provider_model_id), None)
