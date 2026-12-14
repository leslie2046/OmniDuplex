"""Shared exclusion for rolling jobs, under the Console access lock."""
from fastapi import HTTPException
from sqlalchemy import select

from .access import digest
from .models import RollingJob

TERMINAL=("completed","failed","stopped")


def active_job(db,cfg):
    return db.scalar(select(RollingJob).where(
        RollingJob.issuer_ref==digest(cfg.oidc_issuer),
        RollingJob.state.not_in(TERMINAL)).limit(1))


def require_no_rolling(db,cfg):
    if active_job(db,cfg) is not None:
        raise HTTPException(409,"rolling_in_progress")
