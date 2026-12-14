"""Stable opaque identities for deployment-owned gateway endpoints.

An identity represents the configured websocket endpoint, not physical GPU
ownership. Never infer monitor association from DNS or a hostname.
"""
from .access import digest
from .models import RealtimeSession, User
from sqlalchemy import func, select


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
