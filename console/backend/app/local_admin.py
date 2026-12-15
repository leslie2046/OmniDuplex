"""Single protected local administrator per configured issuer.

Bootstrap is create-only. Password rotation is an explicit deployment operation.
Only salted scrypt hashes are persisted. Never log credentials or request bodies.
"""
import asyncio
import hashlib
import json
import re
import secrets
from datetime import timedelta
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import Session

from .access import digest, lock_access, now, record, revoke
from .config import Settings
from .models import LocalAdmin, LoginSession, User

USERNAME = re.compile(r"[A-Za-z0-9_.-]{3,64}")
MAX_ATTEMPTS = 8
WINDOW = timedelta(minutes=1)


def credentials(cfg):
    name, password = cfg.admin_username, cfg.admin_password.get_secret_value()
    if not name and not password:
        return None
    if not USERNAME.fullmatch(name) or not 16 <= len(password.encode("utf-8")) <= 256:
        raise RuntimeError("Set both OD_ADMIN_USERNAME (3-64 ASCII name characters) and OD_ADMIN_PASSWORD (16-256 UTF-8 bytes)")
    return name, password


def derive(password, salt):
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=32768, r=8, p=3,
                          dklen=32, maxmem=64 * 1024 * 1024)


def hash_password(password):
    salt = secrets.token_bytes(16)
    return "scrypt$" + salt.hex() + "$" + derive(password, salt).hex()


def verify_password(password, stored):
    try:
        algorithm, salt, expected = stored.split("$")
        if algorithm != "scrypt":
            return False
        salt_bytes, expected_bytes = bytes.fromhex(salt), bytes.fromhex(expected)
        if len(salt_bytes) != 16 or len(expected_bytes) != 32:
            return False
        return secrets.compare_digest(derive(password, salt_bytes), expected_bytes)
    except (ValueError, UnicodeError):
        return False


def initialize(engine, cfg, *, rotate=False):
    pair = credentials(cfg)
    if pair is None:
        if rotate:
            raise RuntimeError("Configure both administrator environment variables for rotation")
        return False
    name, password = pair
    with Session(engine) as db, db.begin():
        lock_access(db)
        existing = db.get(LocalAdmin, cfg.oidc_issuer)
        if existing:
            if not rotate:
                if name != existing.username:
                    raise RuntimeError("Existing local administrator name differs; use explicit credential rotation")
                return False
            user = db.get(User, existing.user_id)
            existing.username, existing.password_hash = name, hash_password(password)
            existing.attempts, existing.window_started = 0, None
            user.name = name
            user.username = name
            user.version += 1
            revoke(db, user)
            record(db, user, "local_admin.rotate")
            return True
        if rotate:
            raise RuntimeError("No local administrator exists; initialize first")
        user = User(issuer=cfg.oidc_issuer, subject="local:" + uuid4().hex,
                    name=name, username=name, auth_source="local", role="admin", status="active")
        db.add(user)
        db.flush()
        db.add(LocalAdmin(issuer=cfg.oidc_issuer, user_id=user.id, username=name,
                          password_hash=hash_password(password)))
        record(db, user, "local_admin.bootstrap")
        return True


def authenticate(engine, cfg, name, password, previous_cookie):
    # Reserve an attempt before the expensive KDF, serializing across API workers.
    # The fixed window counts all attempts, including unknown usernames.
    with Session(engine) as db, db.begin():
        row = db.scalar(select(LocalAdmin).where(LocalAdmin.issuer == cfg.oidc_issuer).with_for_update())
        if row is None:
            return None
        stamp = db.scalar(select(func.clock_timestamp()))
        if row.window_started is None or stamp - row.window_started >= WINDOW:
            row.window_started, row.attempts = stamp, 0
        if row.attempts >= MAX_ATTEMPTS:
            raise HTTPException(429, "local_login_rate_limited", headers={"Retry-After": "60"})
        row.attempts += 1
        saved_name, saved_hash, user_id = row.username, row.password_hash, row.user_id
    # Always check the hash even when the username differs.
    valid = verify_password(password, saved_hash)
    if not valid or not secrets.compare_digest(name.encode(), saved_name.encode()):
        return None
    with Session(engine) as db, db.begin():
        lock_access(db)
        row = db.get(LocalAdmin, cfg.oidc_issuer)
        user = db.get(User, user_id)
        if (row is None or row.password_hash != saved_hash or row.username != saved_name
                or row.user_id != user_id or user is None or user.auth_source != "local"
                or user.status != "active" or user.role != "admin" or user.issuer != cfg.oidc_issuer):
            return None
        token = secrets.token_urlsafe(48)
        stamp = now()
        user.last_login = stamp
        user.username = saved_name
        db.execute(delete(LoginSession).where(LoginSession.expires <= stamp))
        if previous_cookie:
            db.execute(delete(LoginSession).where(LoginSession.digest == digest(previous_cookie)))
        db.add(LoginSession(digest=digest(token), user_id=user.id,
                            expires=stamp + timedelta(hours=cfg.session_hours)))
        record(db, user, "local_admin.login", actor=user.id)
        return token


class LocalLoginStatus(BaseModel):
    enabled: bool


class LocalLoginInput(BaseModel):
    # Keep the existing bounded streaming parser and generic failure response.
    model_config = ConfigDict(extra="forbid", strict=True)
    username: str = Field(max_length=256, description="At most 256 UTF-8 bytes.")
    password: str = Field(min_length=1, max_length=256,
                          description="1–256 UTF-8 bytes.", json_schema_extra={"format": "password", "writeOnly": True})

    @field_validator("username", "password")
    @classmethod
    def byte_limit(cls, value):
        if len(value.encode("utf-8")) > 256:
            raise ValueError("Invalid credential length")
        return value


def local_router(cfg, engine):
    api = APIRouter()

    @api.get("/auth/local/status")
    def status() -> LocalLoginStatus:
        with Session(engine) as db:
            return {"enabled": db.get(LocalAdmin, cfg.oidc_issuer) is not None}

    @api.post("/auth/local/login", status_code=204, openapi_extra={
        "requestBody": {"required": True, "content": {"application/json": {
            "schema": LocalLoginInput.model_json_schema()}}}
    })
    async def login(request: Request):
        if request.headers.get("origin") != cfg.origin:
            raise HTTPException(403, "csrf")
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(400, "local_login_invalid")
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 4096:
                raise HTTPException(400, "local_login_invalid")
            raw.extend(chunk)
        try:
            value = LocalLoginInput.model_validate(json.loads(raw))
            name, password = value.username, value.password
        except (ValueError, UnicodeError, RecursionError):
            raise HTTPException(400, "local_login_invalid") from None
        sid = cfg.cookie("session")
        token = await asyncio.to_thread(authenticate, engine, cfg, name, password, request.cookies.get(sid))
        if token is None:
            raise HTTPException(401, "local_login_failed")
        response = Response(status_code=204)
        response.set_cookie(sid, token, max_age=3600 * cfg.session_hours, secure=cfg.secure,
                            httponly=True, samesite="lax", path="/")
        response.delete_cookie(cfg.cookie("flow"), secure=cfg.secure, httponly=True, samesite="lax", path="/")
        return response

    return api


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Initialize or explicitly rotate the local super administrator")
    parser.add_argument("--rotate", action="store_true")
    args = parser.parse_args()
    cfg = Settings()
    engine = create_engine(cfg.database_url.get_secret_value(), hide_parameters=True)
    try:
        changed = initialize(engine, cfg, rotate=args.rotate)
        print("Local administrator credentials initialized/rotated" if changed else "Local administrator unchanged")
    finally:
        engine.dispose()
