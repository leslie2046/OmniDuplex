"""Short-lived shared exclusion for destructive operations and manual probes."""
from sqlalchemy import func,select

from .access import digest
from .models import NativeProbe
from .gpu_history import monitor_ref
from .route_identity import route_ref


def probe_running(db,cfg):
    return db.scalar(select(NativeProbe.id).where(
        NativeProbe.issuer_ref==digest(cfg.oidc_issuer),
        NativeProbe.state=="running",NativeProbe.deadline>func.clock_timestamp()).limit(1)) is not None


def probe_identity(name,monitor):
    return digest(monitor_ref(name,monitor)+":"+route_ref(monitor.gateway_upstream))


def generation_passed_after(db,cfg,name,monitor,after):
    row=db.get(NativeProbe,(digest(cfg.oidc_issuer),name))
    return (row is not None and row.target_ref==probe_identity(name,monitor)
            and row.state=="passed" and row.mode=="text_audio"
            and row.started_at>=after and row.finished_at is not None)
