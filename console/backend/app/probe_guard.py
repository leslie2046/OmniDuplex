"""Short-lived shared exclusion for destructive operations and manual probes."""
from sqlalchemy import func,select

from .access import digest
from .models import NativeProbe, ProviderModel, ProviderModelProbe
from .gpu_history import monitor_ref
from .route_identity import route_ref


def provider_probe_running(db, cfg, *, provider_id=None, model_id=None):
    query = select(ProviderModelProbe.id).where(
        ProviderModelProbe.issuer_ref == digest(cfg.oidc_issuer),
        ProviderModelProbe.state == "running", ProviderModelProbe.deadline > func.clock_timestamp())
    if provider_id is not None:
        query = query.join(ProviderModel, ProviderModel.id == ProviderModelProbe.model_id).where(
            ProviderModel.provider_id == provider_id)
    if model_id is not None:
        query = query.where(ProviderModelProbe.model_id == model_id)
    return db.scalar(query.limit(1)) is not None


def probe_running(db,cfg):
    return (db.scalar(select(NativeProbe.id).where(
        NativeProbe.issuer_ref==digest(cfg.oidc_issuer),
        NativeProbe.state=="running",NativeProbe.deadline>func.clock_timestamp()).limit(1)) is not None
        or provider_probe_running(db, cfg))


def probe_identity(name,monitor):
    return digest(monitor_ref(name,monitor)+":"+route_ref(monitor.gateway_upstream))


def generation_passed_after(db,cfg,name,monitor,after):
    row=db.get(NativeProbe,(digest(cfg.oidc_issuer),name))
    return (row is not None and row.target_ref==probe_identity(name,monitor)
            and row.state=="passed" and row.mode=="text_audio"
            and row.started_at>=after and row.finished_at is not None)
