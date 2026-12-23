"""Conservative inventory of local model names on explicitly mapped Native routes."""
import asyncio
from time import monotonic

import httpx

from .inference_runtime import probe
from .model_display import LocalModelInventory, ModelRoutes, local_models


def common_models(endpoints, found):
    maps = [found.get(endpoint, {}) for endpoint in endpoints]
    return {role: name for role, name in maps[0].items()
            if all(other.get(role) == name for other in maps[1:])} if maps else {}


class LocalInventoryReader:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = asyncio.Lock()
        self.value = LocalModelInventory()
        self.expires = 0
        self.key = None

    async def get(self):
        async with self.lock:
            cfg = self.cfg
            monitors = [(name, monitor) for name, monitor in cfg.inference_monitors.items()
                        if monitor.gateway_upstream and monitor.service in ("cascade", "aura")]
            cascade, managed, aura = cfg.upstreams_for("cascade"), cfg.api_upstreams(), cfg.upstreams_for("aura")
            key = (cascade, managed, aura, tuple((name,m.gateway_upstream,m.endpoint,m.profile) for name,m in monitors))
            if key == self.key and monotonic() < self.expires:
                return self.value
            async with httpx.AsyncClient(timeout=2, follow_redirects=False, trust_env=False) as client:
                views = await asyncio.gather(*(probe(name, monitor, client, include_local_models=True)
                                               for name, monitor in monitors))
            found = {monitor.gateway_upstream: local_models(view.snapshot.native_readiness.local_models)
                     for (_, monitor), view in zip(monitors, views)
                     if view.status == "ok" and view.snapshot and view.snapshot.native_readiness
                     and not view.snapshot.native_readiness.warmup_pending}
            self.value = LocalModelInventory(
                cascade=ModelRoutes(local=common_models(cascade, found),
                                    managed=common_models(managed, found)),
                aura=ModelRoutes(local=common_models(aura, found)),
            )
            self.key = key
            self.expires = monotonic() + 15
            return self.value
