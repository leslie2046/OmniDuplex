"""Stable opaque identities for deployment-owned gateway endpoints.

An identity represents the configured websocket endpoint, not physical GPU
ownership. Never infer monitor association from DNS or a hostname.
"""
from .access import digest
from .models import RealtimeSession, ServiceMaintenance, User
from sqlalchemy import func, select, or_


def route_ref(upstream):
    return digest("gateway-route:"+upstream)


def route_leases(db,cfg,upstream):
    return db.scalar(select(func.count(RealtimeSession.id)).join(User,User.id==RealtimeSession.user_id)
        .where(User.issuer==cfg.oidc_issuer,RealtimeSession.route_ref==route_ref(upstream),
               RealtimeSession.ended_at.is_(None),RealtimeSession.lease_until>func.clock_timestamp()))


def monitor_leases(db,cfg,monitor):
    """Return attributed active leases only for an explicitly mapped endpoint."""
    if monitor.gateway_upstream is None:
        return None
    return route_leases(db,cfg,monitor.gateway_upstream)


def unknown_leases(db,cfg,service):
    """Legacy or unmapped sessions cannot safely be assigned to a host."""
    services = ("cascade-local", "cascade-api") if cfg.shared_cascade and service in ("cascade-local", "cascade-api") else (service,)
    mapped=[route_ref(m.gateway_upstream) for m in cfg.inference_monitors.values()
            if m.service in services and m.gateway_upstream is not None]
    return db.scalar(select(func.count(RealtimeSession.id)).join(User,User.id==RealtimeSession.user_id)
        .where(User.issuer==cfg.oidc_issuer,RealtimeSession.model.in_(services),
               RealtimeSession.ended_at.is_(None),RealtimeSession.lease_until>func.clock_timestamp(),
               or_(RealtimeSession.route_ref.is_(None),RealtimeSession.route_ref.not_in(mapped))))


def route_paused(db,cfg,upstream):
    if not upstream:
        return False
    row=db.get(ServiceMaintenance,(digest(cfg.oidc_issuer),"r:"+route_ref(upstream)))
    return bool(row and row.paused)


def monitor_drained(db,cfg,monitor):
    return (monitor.gateway_upstream is not None
            and route_paused(db,cfg,monitor.gateway_upstream)
            and monitor_leases(db,cfg,monitor)==0
            and unknown_leases(db,cfg,monitor.service)==0)
