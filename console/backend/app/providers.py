"""Admin-only provider metadata; outbound access is restricted to server-owned slots."""
import json
import secrets
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .models import Audit, ModelProvider, ProviderModel, User


class ProviderInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=64)
    base_url: str = Field(min_length=1, max_length=1024)
    connection_ref: str | None = Field(default=None, max_length=64)
    enabled: bool = True

    @field_validator("base_url")
    @classmethod
    def valid_url(cls, value):
        try:
            target = urlsplit(value)
            if (target.scheme not in {"http", "https"} or not target.hostname or
                    target.username is not None or target.query or target.fragment or target.port == 0):
                raise ValueError()
        except ValueError:
            raise ValueError("Invalid provider URL") from None
        return value.rstrip("/")


class ProviderEdit(ProviderInput):
    version: int = Field(ge=1)


class ModelInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    model_id: str = Field(min_length=1, max_length=120)
    alias: str = Field(max_length=120, default="")
    kind: Literal["llm", "asr"]
    enabled: bool = True


class ModelEdit(ModelInput):
    version: int = Field(ge=1)


class ModelView(ModelEdit):
    id: str


class ProviderView(ProviderEdit):
    id: str
    configured: bool
    models: list[ModelView]


class ConnectionSlot(BaseModel):
    ref: str
    base_url: str
    has_key: bool


class Catalog(BaseModel):
    providers: list[ProviderView]
    connections: list[ConnectionSlot]


class Discovery(BaseModel):
    model_ids: list[str]


class ImportModels(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_ids: list[str] = Field(min_length=1, max_length=100)
    kind: Literal["llm", "asr"]


def provider_router(cfg, database, admin):
    api = APIRouter(prefix="/api/admin/providers")

    def slot(p):
        value = cfg.provider_connections.get(p.connection_ref or "")
        return value if value and value.base_url == p.base_url else None

    def model_view(m):
        return ModelView(id=m.id, model_id=m.model_id, alias=m.alias, kind=m.kind,
                         enabled=m.enabled, version=m.version)

    def view(db, p):
        rows = db.scalars(select(ProviderModel).where(ProviderModel.provider_id == p.id)
                          .order_by(ProviderModel.alias, ProviderModel.id))
        return ProviderView(id=p.id, name=p.name, base_url=p.base_url, connection_ref=p.connection_ref,
                            enabled=p.enabled, version=p.version, configured=slot(p) is not None,
                            models=[model_view(m) for m in rows])

    def owned(db, actor, provider_id):
        p = db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id,
                      ModelProvider.issuer == actor.issuer).with_for_update())
        if not p:
            raise HTTPException(404, "unknown_provider")
        return p

    def owned_model(db, p, model_id):
        m = db.scalar(select(ProviderModel).where(ProviderModel.id == model_id,
                      ProviderModel.provider_id == p.id).with_for_update())
        if not m:
            raise HTTPException(404, "unknown_model")
        return m

    def validate_slot(value):
        if value.connection_ref is not None and not slot(value):
            raise HTTPException(422, "provider_connection_mismatch")

    def commit(db, actor, action, identifier):
        db.add(Audit(actor_id=actor.id, user_id=actor.id, action=action,
                     after=identifier, request_id=secrets.token_hex(16)))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "provider_duplicate") from None

    def check_version(row, version):
        if row.version != version:
            raise HTTPException(409, "provider_stale")

    def model_values(value):
        data = value.model_dump(exclude={"version"})
        data["alias"] = data["alias"] or data["model_id"]
        return data

    @api.get("")
    def catalog(actor: User = Depends(admin), db: Session = Depends(database)) -> Catalog:
        rows = db.scalars(select(ModelProvider).where(ModelProvider.issuer == actor.issuer)
                          .order_by(ModelProvider.name, ModelProvider.id)).all()
        return Catalog(providers=[view(db, p) for p in rows], connections=[
            ConnectionSlot(ref=k, base_url=v.base_url, has_key=bool(v.api_key.get_secret_value()))
            for k, v in sorted(cfg.provider_connections.items())
        ])

    @api.post("", status_code=201)
    def create(value: ProviderInput, actor: User = Depends(admin), db: Session = Depends(database)) -> ProviderView:
        validate_slot(value)
        p = ModelProvider(id="pv_" + uuid4().hex, issuer=actor.issuer, **value.model_dump())
        db.add(p)
        commit(db, actor, "provider.create", p.id)
        return view(db, p)

    @api.patch("/{provider_id}")
    def edit(provider_id: str, value: ProviderEdit, actor: User = Depends(admin),
             db: Session = Depends(database)) -> ProviderView:
        p = owned(db, actor, provider_id)
        check_version(p, value.version)
        validate_slot(value)
        for k, v in value.model_dump(exclude={"version"}).items():
            setattr(p, k, v)
        p.version += 1
        commit(db, actor, "provider.update", p.id)
        return view(db, p)

    @api.delete("/{provider_id}", status_code=204)
    def remove(provider_id: str, version: int = Query(ge=1), actor: User = Depends(admin),
               db: Session = Depends(database)):
        p = owned(db, actor, provider_id)
        check_version(p, version)
        db.delete(p)
        commit(db, actor, "provider.delete", provider_id)

    @api.post("/{provider_id}/models", status_code=201)
    def create_model(provider_id: str, value: ModelInput, actor: User = Depends(admin),
                     db: Session = Depends(database)) -> ModelView:
        p = owned(db, actor, provider_id)
        if db.scalar(select(func.count()).select_from(ProviderModel).where(
                ProviderModel.provider_id == p.id)) >= 500:
            raise HTTPException(409, "provider_model_limit")
        m = ProviderModel(id="pm_" + uuid4().hex, provider_id=p.id, **model_values(value))
        db.add(m)
        commit(db, actor, "provider.model.create", m.id)
        return model_view(m)

    @api.patch("/{provider_id}/models/{model_id}")
    def edit_model(provider_id: str, model_id: str, value: ModelEdit, actor: User = Depends(admin),
                   db: Session = Depends(database)) -> ModelView:
        p = owned(db, actor, provider_id)
        m = owned_model(db, p, model_id)
        check_version(m, value.version)
        for k, v in model_values(value).items():
            setattr(m, k, v)
        m.version += 1
        commit(db, actor, "provider.model.update", m.id)
        return model_view(m)

    @api.delete("/{provider_id}/models/{model_id}", status_code=204)
    def remove_model(provider_id: str, model_id: str, version: int = Query(ge=1),
                     actor: User = Depends(admin), db: Session = Depends(database)):
        p = owned(db, actor, provider_id)
        m = owned_model(db, p, model_id)
        check_version(m, version)
        db.delete(m)
        commit(db, actor, "provider.model.delete", model_id)

    @api.post("/{provider_id}/discover")
    def discover(provider_id: str, actor: User = Depends(admin), db: Session = Depends(database)) -> Discovery:
        p = owned(db, actor, provider_id)
        connection = slot(p)
        if not connection or not p.enabled:
            raise HTTPException(409, "provider_unconfigured")
        # Release the row lock before external IO; the target is fixed by server settings.
        db.rollback()
        key = connection.api_key.get_secret_value()
        headers = {"Authorization": "Bearer " + key} if key else {}
        try:
            with httpx.Client(timeout=3, follow_redirects=False, trust_env=False) as client:
                with client.stream("GET", connection.base_url + "/models", headers=headers) as response:
                    if response.status_code != 200:
                        raise HTTPException(502, "provider_discovery_failed")
                    body = bytearray()
                    import time
                    deadline = time.monotonic() + 5
                    for chunk in response.iter_bytes(chunk_size=8192):
                        body.extend(chunk)
                        if len(body) > 1048576 or time.monotonic() > deadline:
                            raise HTTPException(502, "provider_discovery_failed")
            rows = json.loads(body)["data"]
            if not isinstance(rows, list):
                raise ValueError()
            ids = sorted({r["id"] for r in rows if isinstance(r, dict) and
                          isinstance(r.get("id"), str) and 0 < len(r["id"]) <= 120})
            return Discovery(model_ids=ids[:500])
        except (httpx.HTTPError, ValueError, KeyError, TypeError, RecursionError):
            raise HTTPException(502, "provider_discovery_failed") from None

    @api.post("/{provider_id}/import")
    def import_models(provider_id: str, value: ImportModels, actor: User = Depends(admin),
                      db: Session = Depends(database)) -> ProviderView:
        p = owned(db, actor, provider_id)
        rows = db.scalars(select(ProviderModel).where(ProviderModel.provider_id == p.id)).all()
        ids = {(m.kind, m.model_id) for m in rows}
        aliases = {m.alias for m in rows}
        for raw in dict.fromkeys(value.model_ids):
            name = raw.strip()
            if not name or len(name) > 120:
                raise HTTPException(422, "invalid_model_id")
            if (value.kind, name) in ids or name in aliases:
                continue
            if len(aliases) >= 500:
                raise HTTPException(409, "provider_model_limit")
            db.add(ProviderModel(id="pm_" + uuid4().hex, provider_id=p.id,
                                 model_id=name, alias=name, kind=value.kind, enabled=True))
            aliases.add(name)
            ids.add((value.kind, name))
        commit(db, actor, "provider.model.import", p.id)
        return view(db, p)

    return api
