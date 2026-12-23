"""Observed production request usage and verified official account balance APIs.

Usage is a lower-bound observation, not a billing ledger. Provider-side
charges for failed, interrupted or unobserved requests may differ.
"""
import asyncio
import json
import re
from datetime import date, datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel
from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from .access import now
from .console_time import configured_zone, date_bounds, zone_info
from .models import ModelProvider, ProviderAsrSample, ProviderModel, ProviderUsageSample, RealtimeResponse, RealtimeSession, User
from .provider_credentials import CredentialError, decrypt, model_identity
from .provider_presets import valid_root

ROOT = "/api/admin/providers/{provider_id}"
DEEPSEEK_BALANCE = "https://api.deepseek.com/user/balance"
MINIMAX_BALANCES = {
    "api.minimaxi.com": ("https://api.minimax.cn/account/query_balance", "CNY"),
    "api.minimax.io": ("https://api.minimax.io/account/query_balance", "USD"),
}
MAX_BODY = 65536


class ProviderUsageTotals(BaseModel):
    sessions: int
    observed_requests: int
    measured_requests: int
    missing_usage_requests: int
    input_tokens: int | None
    output_tokens: int | None


class ProviderUsageModel(ProviderUsageTotals):
    model_id: str
    upstream_model: str


class ProviderUsageView(ProviderUsageTotals):
    provider_id: str
    start: date
    end: date
    models: list[ProviderUsageModel]


class ProviderAsrTotals(BaseModel):
    observed_requests: int
    succeeded_requests: int
    empty_requests: int
    failed_requests: int
    cancelled_requests: int
    unknown_requests: int
    measured_successes: int
    average_success_ms: int | None
    ended_without_response_trace: int


class ProviderAsrModel(ProviderAsrTotals):
    model_id: str
    upstream_model: str


class ProviderAsrUsageView(ProviderAsrTotals):
    provider_id: str
    start: date
    end: date
    models: list[ProviderAsrModel]


class ProviderBalanceAmount(BaseModel):
    currency: Literal["CNY", "USD"]
    total_balance: str
    granted_balance: str
    topped_up_balance: str


class MiniMaxBalanceAmount(BaseModel):
    currency: Literal["CNY", "USD"]
    total_balance: str
    cash_balance: str
    voucher_balance: str
    credit_balance: str
    owed_amount: str


class ProviderBalanceView(BaseModel):
    status: Literal["available", "unsupported", "unconfigured", "error", "stale"]
    code: str | None
    credential_source: Literal["provider", "model", "none"]
    queried_at: datetime | None
    available_for_calls: bool | None
    balances: list[ProviderBalanceAmount | MiniMaxBalanceAmount]


class BalanceFailure(Exception):
    pass


def amount(value):
    # The official API returns decimal strings. Preserve precision, never use
    # binary floats, and reject raw arbitrary text from an upstream response.
    if not isinstance(value, str) or not re.fullmatch(r"-?[0-9]{1,24}(?:\.[0-9]{1,12})?", value):
        raise ValueError("invalid balance")
    return value


async def balance_json(url, key):
    async with asyncio.timeout(5):
        async with httpx.AsyncClient(timeout=3, follow_redirects=False, trust_env=False) as client:
            async with client.stream("GET", url,
                    headers={"Authorization": "Bearer " + key, "Accept": "application/json"}) as response:
                if response.status_code in (401, 403):
                    raise BalanceFailure("balance_auth_failed")
                if response.status_code == 429:
                    raise BalanceFailure("balance_rate_limited")
                if response.status_code != 200:
                    raise BalanceFailure("balance_request_failed")
                raw = bytearray()
                async for chunk in response.aiter_bytes(chunk_size=8192):
                    raw.extend(chunk)
                    if len(raw) > MAX_BODY:
                        raise ValueError("balance response too large")
    return json.loads(raw)


async def deepseek_balance(key):
    """Official GET /user/balance; never use an arbitrary configured host."""
    try:
        body = await balance_json(DEEPSEEK_BALANCE, key)
        available = body["is_available"]
        balances = body["balance_infos"]
        if type(available) is not bool or not isinstance(balances, list) or len(balances) > 2:
            raise ValueError("invalid balance response")
        rows, currencies = [], set()
        for item in balances:
            currency = item["currency"]
            if currency not in ("CNY", "USD") or currency in currencies:
                raise ValueError("invalid balance currency")
            currencies.add(currency)
            rows.append(ProviderBalanceAmount(currency=currency,
                total_balance=amount(item["total_balance"]), granted_balance=amount(item["granted_balance"]),
                topped_up_balance=amount(item["topped_up_balance"])))
        return available, rows
    except (TimeoutError, httpx.TimeoutException):
        raise BalanceFailure("balance_timeout") from None
    except httpx.HTTPError:
        raise BalanceFailure("balance_request_failed") from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise BalanceFailure("balance_invalid_response") from None


async def minimax_balance(key, target):
    """Pinned official CLI contract for the pay-as-you-go wallet, not Token Plan."""
    url, currency = target
    try:
        body = await balance_json(url, key)
        code = body["base_resp"]["status_code"]
        if type(code) is not int:
            raise ValueError("invalid MiniMax balance status")
        if code:
            raise BalanceFailure("balance_request_failed")
        # No is_available field: do not infer inference access from amount.
        return None, [MiniMaxBalanceAmount(currency=currency,
            total_balance=amount(body["available_amount"]),
            cash_balance=amount(body["cash_balance"]),
            voucher_balance=amount(body["voucher_balance"]),
            credit_balance=amount(body["credit_balance"]),
            owed_amount=amount(body["owed_amount"]))]
    except (TimeoutError, httpx.TimeoutException):
        raise BalanceFailure("balance_timeout") from None
    except httpx.HTTPError:
        raise BalanceFailure("balance_request_failed") from None
    except (ValueError, KeyError, TypeError, RecursionError):
        raise BalanceFailure("balance_invalid_response") from None


def provider_usage_router(cfg, database, admin):
    api = APIRouter()

    def owned(db, actor, provider_id):
        p = db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id,
            ModelProvider.issuer == actor.issuer, ModelProvider.preset_id.is_not(None)))
        if p is None:
            raise HTTPException(404, "unknown_provider")
        return p

    def model(db, p, model_id):
        if model_id is None:
            return None
        m = db.scalar(select(ProviderModel).where(ProviderModel.provider_id == p.id,
                                                ProviderModel.id == model_id))
        if m is None:
            raise HTTPException(404, "unknown_model")
        return m

    @api.get(ROOT + "/usage")
    def provider_usage(provider_id: str, actor: User = Depends(admin),
                       db: Session = Depends(database), start: date | None = None, end: date | None = None,
                       model_id: str | None = Query(None, max_length=36),
                       app_id: str | None = Query(None, max_length=36),
                       key_id: str | None = Query(None, max_length=36)) -> ProviderUsageView:
        owned(db, actor, provider_id)
        zone = zone_info(configured_zone(db, actor.issuer))
        start, end, lower, upper = date_bounds(start, end, now(), zone)
        sample, session = ProviderUsageSample, RealtimeSession
        scope = [User.issuer == actor.issuer, session.provider_id == provider_id,
                 session.model == "cascade", session.provider_model_id.is_not(None),
                 session.llm_model.is_not(None), sample.observed_at >= lower, sample.observed_at < upper]
        for name, value in (("provider_model_id", model_id), ("app_id", app_id), ("key_id", key_id)):
            if value is not None:
                scope.append(getattr(session, name) == value)

        def query(*columns):
            return (select(*columns).select_from(sample).join(session, session.id == sample.session_id)
                    .join(User, User.id == session.user_id).where(*scope))

        metrics = (func.count(func.distinct(session.id)), func.count(sample.id),
                   func.count(sample.input_tokens), func.sum(sample.input_tokens), func.sum(sample.output_tokens))

        def totals(row):
            sessions, observed, measured, inputs, outputs = row
            return dict(sessions=sessions, observed_requests=observed, measured_requests=measured,
                        missing_usage_requests=observed-measured, input_tokens=inputs, output_tokens=outputs)

        # Each session pins one historical model identity, so the per-model
        # groups partition both samples and sessions. Derive totals from the
        # same statement rather than racing a second query with new usage.
        rows = db.execute(query(session.provider_model_id, session.llm_model, *metrics)
            .group_by(session.provider_model_id, session.llm_model)
            .order_by(session.provider_model_id, session.llm_model)).all()
        groups = [ProviderUsageModel(model_id=model_ref, upstream_model=upstream_model, **totals(counts))
                  for model_ref, upstream_model, *counts in rows]
        measured = sum(row.measured_requests for row in groups)
        summary = totals((sum(row.sessions for row in groups),
                          sum(row.observed_requests for row in groups), measured,
                          sum(row.input_tokens or 0 for row in groups) if measured else None,
                          sum(row.output_tokens or 0 for row in groups) if measured else None))
        return ProviderUsageView(provider_id=provider_id, start=start, end=end, models=groups, **summary)

    @api.get(ROOT + "/asr-usage")
    def provider_asr_usage(provider_id: str, actor: User = Depends(admin),
                           db: Session = Depends(database), start: date | None = None, end: date | None = None,
                           model_id: str | None = Query(None, max_length=36),
                           app_id: str | None = Query(None, max_length=36),
                           key_id: str | None = Query(None, max_length=36)) -> ProviderAsrUsageView:
        owned(db, actor, provider_id)
        zone = zone_info(configured_zone(db, actor.issuer))
        start, end, lower, upper = date_bounds(start, end, now(), zone)
        sample, session = ProviderAsrSample, RealtimeSession
        scope = [User.issuer == actor.issuer, session.asr_provider_id == provider_id,
                 session.model == "cascade", session.asr_provider_model_id.is_not(None),
                 session.asr_upstream_model.is_not(None), sample.observed_at >= lower, sample.observed_at < upper]
        for name, value in (("asr_provider_model_id", model_id), ("app_id", app_id), ("key_id", key_id)):
            if value is not None:
                scope.append(getattr(session, name) == value)
        # Count only ended sessions with a known input association and no
        # corresponding stored response trace. This is not a Judge decision.
        linked = select(RealtimeResponse.id).where(
            RealtimeResponse.session_id == sample.session_id,
            RealtimeResponse.input_ref == sample.input_ref).correlate(sample).exists()
        succeeded = sample.status == "succeeded"
        statuses = ("succeeded", "empty", "failed", "cancelled", "unknown")
        counts = [func.count(sample.id).filter(sample.status == status) for status in statuses]
        measured = and_(succeeded, sample.total_ms.is_not(None))
        rows = db.execute(select(session.asr_provider_model_id, session.asr_upstream_model,
            *counts, func.count(sample.id).filter(measured),
            func.coalesce(func.sum(sample.total_ms).filter(measured), 0),
            func.count(sample.id).filter(and_(session.ended_at.is_not(None),
                sample.input_ref.is_not(None), ~linked)))
            .select_from(sample).join(session, session.id == sample.session_id)
            .join(User, User.id == session.user_id).where(*scope)
            .group_by(session.asr_provider_model_id, session.asr_upstream_model)
            .order_by(session.asr_provider_model_id, session.asr_upstream_model)).all()

        def totals(values):
            return dict(observed_requests=sum(values[:5]),
                        **{status + "_requests": values[i] for i, status in enumerate(statuses)},
                        measured_successes=values[5],
                        average_success_ms=round(values[6]/values[5]) if values[5] else None,
                        ended_without_response_trace=values[7])

        groups = [ProviderAsrModel(model_id=row[0], upstream_model=row[1], **totals(row[2:])) for row in rows]
        combined = [sum(row[i+2] for row in rows) for i in range(8)]
        return ProviderAsrUsageView(provider_id=provider_id, start=start, end=end, models=groups, **totals(combined))

    @api.get(ROOT + "/balance")
    async def provider_balance(provider_id: str, response: Response, actor: User = Depends(admin),
                               db: Session = Depends(database),
                               model_id: str | None = Query(None, max_length=36)) -> ProviderBalanceView:
        response.headers["Cache-Control"] = "no-store"
        p = owned(db, actor, provider_id)
        m = model(db, p, model_id)
        source = ("model" if m is not None and m.credential_ciphertext else
                  "provider" if p.credential_ciphertext else "none")

        def result(status, code=None, *, stamp=None, available=None, balances=None):
            return ProviderBalanceView(status=status, code=code, credential_source=source, queried_at=stamp,
                                       available_for_calls=available, balances=balances or [])

        if p.preset_id not in ("deepseek", "minimax"):
            # SiliconFlow retired /user/info. Qwen account balance requires
            # separate billing permissions. Do not guess private endpoints.
            return result("unsupported", "balance_api_not_supported")
        if p.connection_ref is not None or not valid_root(p.preset_id, p.base_url) or source == "none":
            return result("unconfigured", "balance_credential_unavailable")
        target = MINIMAX_BALANCES.get(urlsplit(p.base_url).hostname) if p.preset_id == "minimax" else None
        if p.preset_id == "minimax" and target is None:
            return result("unconfigured", "balance_credential_unavailable")
        issuer, actor_id = actor.issuer, actor.id
        snapshot = (p.version, m.version if m is not None else None)
        try:
            key = decrypt(cfg.provider_key_dir, issuer,
                model_identity(p.id, m.id) if source == "model" else p.id,
                m.credential_ciphertext if source == "model" else p.credential_ciphertext)
        except CredentialError:
            return result("error", "balance_credential_unavailable")
        if not key:
            return result("unconfigured", "balance_credential_unavailable")
        if target and not key.startswith("sk-api-"):
            return result("unsupported", "balance_api_not_supported")
        # Release database locks before network IO, then recheck versions and
        # actor role so a concurrent key rotation cannot return a stale balance.
        db.rollback()
        stamp = now()
        failure = None
        try:
            available, balances = await minimax_balance(key, target) if target else await deepseek_balance(key)
        except BalanceFailure as exc:
            failure = str(exc)
        finally:
            key = ""
        actor_live = db.scalar(select(User.id).where(User.id == actor_id, User.issuer == issuer,
                                                    User.status == "active", User.role == "admin"))
        if actor_live is None:
            raise HTTPException(403, "admin_required")
        p = db.scalar(select(ModelProvider).where(ModelProvider.id == provider_id,
                                                ModelProvider.issuer == issuer))
        m = db.scalar(select(ProviderModel).where(ProviderModel.provider_id == provider_id,
                                                ProviderModel.id == model_id)) if model_id is not None else None
        if p is None or (model_id is not None and m is None) or (
                p.version, m.version if m is not None else None) != snapshot:
            return result("stale", "balance_configuration_changed", stamp=stamp)
        if failure:
            return result("error", failure, stamp=stamp)
        return result("available", stamp=stamp, available=available, balances=balances)

    return api
