"""Short-lived shared exclusion for destructive operations and manual probes."""
from sqlalchemy import func,select

from .access import digest
from .models import NativeProbe


def probe_running(db,cfg):
    return db.scalar(select(NativeProbe.id).where(
        NativeProbe.issuer_ref==digest(cfg.oidc_issuer),
        NativeProbe.state=="running",NativeProbe.deadline>func.clock_timestamp()).limit(1)) is not None
