"""Per-issuer per-service alert policies; defaults require no database row."""
import secrets
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text, update
from sqlalchemy.orm import Session

from .gpu_history import digest
from .inference import SERVICES, ServiceId
from .models import Audit, InferenceAlertPolicy, InferenceAlertState, User


class PolicyEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    version: int = Field(ge=0, le=2147483646)
    gpu_percent: int = Field(ge=1, le=100)
    ttfa_ms: int = Field(ge=1, le=600000)
    failure_percent: int = Field(ge=1, le=100)
    min_samples: int = Field(ge=1, le=10000)
    consecutive: int = Field(ge=2, le=10)


class AlertPolicy(PolicyEdit):
    service: ServiceId


def default_policy(service):
    return AlertPolicy(service=service,version=0,gpu_percent=95,ttfa_ms=2000,
                       failure_percent=5,min_samples=20,consecutive=2)


def load_policies(db, issuer):
    result = {service:default_policy(service) for service in SERVICES}
    for row in db.scalars(select(InferenceAlertPolicy).where(InferenceAlertPolicy.issuer_ref==issuer)):
        if row.service in result:
            result[row.service]=AlertPolicy.model_validate(row,from_attributes=True)
    return result


def policy_router(database, admin):
    api=APIRouter()

    @api.get("/api/admin/inference/alert-policies")
    def policies(actor: User=Depends(admin), db: Session=Depends(database)) -> list[AlertPolicy]:
        return list(load_policies(db,digest(actor.issuer)).values())

    @api.patch("/api/admin/inference/alert-policies/{service}")
    def save(service: ServiceId, value: PolicyEdit, actor: User=Depends(admin),
             db: Session=Depends(database)) -> AlertPolicy:
        issuer=digest(actor.issuer)
        # Serialize with evaluator; current() already serializes admin writes.
        db.execute(text("SELECT pg_advisory_xact_lock(704332111)"))
        old=load_policies(db,issuer)[service]
        if old.version!=value.version:
            raise HTTPException(409,"settings_stale")
        fields=value.model_dump(exclude={"version"})
        if fields==old.model_dump(exclude={"service","version"}):
            return old
        row=db.get(InferenceAlertPolicy,(issuer,service))
        if row is None:
            row=InferenceAlertPolicy(issuer_ref=issuer,service=service)
            db.add(row)
        for key,val in fields.items():
            setattr(row,key,val)
        row.version=old.version+1
        # Existing active incidents remain active; discard partial evidence.
        db.execute(update(InferenceAlertState).where(InferenceAlertState.issuer_ref==issuer,
            InferenceAlertState.service==service).values(streak=0))
        new=AlertPolicy(service=service,version=row.version,**fields)
        db.add(Audit(actor_id=actor.id,user_id=actor.id,action="inference.alert_policy.update",
            before=old.model_dump_json(),after=new.model_dump_json(),request_id=secrets.token_hex(16)))
        db.commit()
        return new
    return api
