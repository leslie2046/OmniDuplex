import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app import provider_usage as usage
from app.access import now
from app.models import ModelProvider, ProviderUsageSample, RealtimeSession, User
from app.performance import Collector, persist
from tests.test_access import change, profile, setup, signin

SECRET = "fixture-provider-balance-key"
OVERRIDE = "fixture-model-balance-key"


def metadata(ref, pair=(10, 5), *, completed=True):
    row = {"omni_llm_input_tokens": 999, "omni_llm_output_tokens": 999,
           "omni_api_request_completed": completed}
    if pair is not None:
        row.update(omni_api_input_tokens=pair[0], omni_api_output_tokens=pair[1])
    return {"vllm_omni": {"omniduplex_request_trace": {"request_ref": ref, "stages": {"2": row}}}}


def test_usage_deduplicates_requests_across_responses_and_ignores_local_counts():
    output = []
    c = Collector("session", output.append, provider_usage=True)
    for rid, ref, pair, complete in (
            ("r1", "a"*64, (10, 5), True), ("r2", "a"*64, (10, 5), True),
            ("r3", "b"*64, None, True), ("r4", "c"*64, (100, 50), False),
            ("r5", "d"*64, (0, 0), True), ("r6", "e"*64, (True, 3), True)):
        c.observe({"type": "response.created", "response": {"id": rid}})
        c.observe({"type": "response.function_call_arguments.done", "response_id": rid,
                   "metadata": metadata(ref, pair, completed=complete)})
        c.observe({"type": "response.done", "response": {"id": rid, "status": "completed",
                   "metadata": metadata(ref, pair, completed=complete),
                   "usage": {"input_tokens": 1000, "output_tokens": 1000}}})
    rows = [row for kind, row in output if kind == "provider_usage"]
    assert [(row["input_tokens"], row["output_tokens"]) for row in rows] == [(10, 5), (None, None), (0, 0), (None, None)]
    assert len({row["id"] for row in rows}) == 4
    assert all(row["session_id"] == "session" and len(row["id"]) == 64 for row in rows)
    c.observe({"type": "response.done", "metadata": metadata("f"*64, (2, 1))})
    assert len([row for kind, row in output if kind == "provider_usage"]) == 5
    local = []
    Collector("local", local.append).observe({"type": "response.done", "metadata": metadata("f"*64)})
    assert local == []


def test_usage_query_historical_identity_scope_and_retention(setup):
    admin, member = signin(setup, "owner"), signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    root = "/api/admin/providers"
    response = admin.post(root, json={"name": "DeepSeek", "base_url": "https://api.deepseek.com", "api_key": SECRET})
    assert response.is_success, response.text
    p = response.json()["id"]
    path = root + "/" + p + "/usage"
    engine = create_engine(setup.database_url.get_secret_value())
    stamp = now()
    day = (stamp + timedelta(hours=8)).date().isoformat()
    owner, uid = profile(admin)["id"], profile(member)["id"]
    try:
        with Session(engine) as db, db.begin():
            foreign = User(issuer="https://foreign.example/", subject="foreign", name="Foreign", status="active")
            db.add(foreign)
            db.flush()
            for sid, user, model, upstream, app, key in (
                ("s1", uid, "model1", "first", "app1", "key1"),
                ("s2", uid, "model1", "renamed", "app2", None),
                ("s3", owner, "model2", "second", "app3", "key3"),
                ("foreign", foreign.id, "model1", "first", "app1", "key1"),
                ("legacy", owner, None, "first", "app1", None)):
                db.add(RealtimeSession(id=sid, user_id=user, app_id=app, app_version=1,
                    source="sdk" if key else "browser", key_id=key, started_at=stamp,
                    model="cascade", provider_id=p if model else None,
                    provider_model_id=model, llm_model=upstream))
        def write(sid, index, pair, at=stamp):
            sample = {"id": f"{index:064x}", "session_id": sid, "observed_at": at,
                      "input_tokens": pair[0], "output_tokens": pair[1]}
            batch = [("provider_usage", sample)]
            persist(engine, sid, batch)
            persist(engine, sid, batch)
        write("s1", 1, (100, 10))
        write("s1", 2, (200, 20))
        write("s1", 3, (None, None))
        write("s2", 4, (300, 30))
        write("s3", 5, (0, 0))
        write("s3", 6, (1000, 1000), stamp-timedelta(days=1))
        write("foreign", 7, (900, 90))
        write("legacy", 8, (700, 70))
        assert member.get(path).status_code == 403
        assert admin.get(root+"/unknown/usage").status_code == 404
        assert admin.get(path, params={"start": "2020-01-01", "end": day}).status_code == 422
        response = admin.get(path, params={"start": day, "end": day})
        assert response.is_success, response.text
        result = response.json()
        assert (result["sessions"], result["observed_requests"], result["measured_requests"],
                result["missing_usage_requests"], result["input_tokens"], result["output_tokens"]) == (3, 5, 4, 1, 600, 60)
        assert {(m["model_id"], m["upstream_model"]) for m in result["models"]} == {
            ("model1", "first"), ("model1", "renamed"), ("model2", "second")}
        filtered = admin.get(path, params={"model_id": "model1", "app_id": "app1", "key_id": "key1"}).json()
        assert (filtered["observed_requests"], filtered["input_tokens"]) == (3, 300)
        empty = admin.get(path, params={"app_id": "absent"}).json()
        assert empty["observed_requests"] == 0 and empty["input_tokens"] is None and empty["models"] == []
        assert SECRET not in response.text
        with Session(engine) as db, db.begin():
            db.delete(db.get(RealtimeSession, "s1"))
        assert admin.get(path).json()["observed_requests"] == 2
        with Session(engine) as db:
            assert db.scalar(select(ProviderUsageSample.id).where(ProviderUsageSample.session_id == "s1")) is None
    finally:
        engine.dispose()


def test_balance_admin_only_provider_and_model_key_selection(setup, monkeypatch):
    admin, other, member = signin(setup, "owner"), signin(setup, "owner"), signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    root = "/api/admin/providers"
    spec = {"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "api_key": SECRET}
    p = admin.post(root, json=spec).json()
    prefix = root + "/" + p["id"]
    m = admin.post(prefix + "/models", json={"model_id": "first", "kind": "llm", "api_key": OVERRIDE}).json()
    calls = []
    async def query(key):
        calls.append(key)
        return True, [usage.ProviderBalanceAmount(currency="CNY", total_balance="10.0001",
                                                  granted_balance="0", topped_up_balance="10.0001")]
    monkeypatch.setattr(usage, "deepseek_balance", query)
    path = prefix + "/balance"
    assert member.get(path).status_code == 403
    assert admin.get(path, params={"model_id": "unknown"}).status_code == 404
    response = admin.get(path)
    assert response.is_success and response.headers["cache-control"] == "no-store"
    assert response.json()["credential_source"] == "provider"
    assert response.json()["balances"][0]["total_balance"] == "10.0001"
    response = admin.get(path, params={"model_id": m["id"]})
    assert response.json()["credential_source"] == "model"
    assert calls == [SECRET, OVERRIDE]
    assert SECRET not in response.text and OVERRIDE not in response.text
    for name, url in (("硅基流动", "https://api.siliconflow.cn/v1"),
                      ("千问", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
                      ("vLLM", "http://router/v1"),
                      ("Xinference", "http://router:9997/v1")):
        p2 = admin.post(root, json={"name": name, "base_url": url, "api_key": SECRET})
        assert p2.is_success, p2.text
        result = admin.get(root+"/"+p2.json()["id"]+"/balance").json()
        assert result["status"] == "unsupported" and result["balances"] == []
    assert calls == [SECRET, OVERRIDE]
    async def rotate(key):
        result = await asyncio.to_thread(other.patch, prefix, json={**spec, "version": p["version"], "api_key": "replacement"})
        assert result.is_success
        return await query(key)
    monkeypatch.setattr(usage, "deepseek_balance", rotate)
    result = admin.get(path).json()
    assert result["status"] == "stale" and result["balances"] == []


@pytest.mark.parametrize("status,body,expected", [
    (200, {"is_available": True, "balance_infos": [{"currency": "USD", "total_balance": "1.0001",
        "granted_balance": "0", "topped_up_balance": "1.0001"}]}, None),
    (401, {"message": SECRET}, "balance_auth_failed"),
    (429, {"message": SECRET}, "balance_rate_limited"),
    (302, {}, "balance_request_failed"),
    (200, {"is_available": 1, "balance_infos": []}, "balance_invalid_response"),
    (200, {"is_available": True, "balance_infos": [{"currency": "CNY", "total_balance": SECRET,
        "granted_balance": "0", "topped_up_balance": "1"}]}, "balance_invalid_response"),
])
def test_official_deepseek_balance_contract(monkeypatch, status, body, expected):
    client = httpx.AsyncClient
    def handler(request):
        assert str(request.url) == usage.DEEPSEEK_BALANCE
        assert request.method == "GET" and request.headers["authorization"] == "Bearer " + SECRET
        return httpx.Response(status, json=body)
    def create(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        return client(transport=httpx.MockTransport(handler), **kwargs)
    monkeypatch.setattr(usage.httpx, "AsyncClient", create)
    if expected:
        with pytest.raises(usage.BalanceFailure, match=expected) as exc:
            asyncio.run(usage.deepseek_balance(SECRET))
        assert SECRET not in str(exc.value)
    else:
        available, balances = asyncio.run(usage.deepseek_balance(SECRET))
        assert available is True and balances[0].total_balance == "1.0001"


MINIMAX_KEY = "sk-api-fixture-wallet-key"
MINIMAX_OVERRIDE = "sk-api-fixture-model-wallet-key"
MINIMAX_RESPONSE = {
    "base_resp": {"status_code": 0, "status_msg": "ok"}, "available_amount": "-0.0001",
    "cash_balance": "0.0000", "voucher_balance": "1.234567", "credit_balance": "2.00", "owed_amount": "0.0001",
}


@pytest.mark.parametrize("root,official,currency,key", [
    ("https://api.minimaxi.com/v1", "https://api.minimax.cn/account/query_balance", "CNY", MINIMAX_KEY),
    ("https://api.minimax.io/anthropic", "https://api.minimax.io/account/query_balance", "USD", MINIMAX_OVERRIDE),
])
def test_minimax_wallet_route_is_same_domain_admin_safe(setup, monkeypatch, root, official, currency, key):
    admin, member = signin(setup, "owner"), signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    collection = "/api/admin/providers"
    spec = {"name": "MiniMax", "base_url": root, "api_key": MINIMAX_KEY if currency == "CNY" else "sk-cp-fixture-plan-key"}
    p = admin.post(collection, json=spec)
    assert p.is_success, p.text
    provider = p.json()
    prefix = f"{collection}/{provider['id']}"
    url = prefix + "/balance"
    extra = {}
    calls = []
    real = httpx.AsyncClient

    def handler(request):
        calls.append(str(request.url))
        assert str(request.url) == official
        assert request.method == "GET" and request.headers["Authorization"] == "Bearer " + key
        return httpx.Response(200, json={**MINIMAX_RESPONSE, "provider_private": key})

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        return real(transport=httpx.MockTransport(handler), **kwargs)

    # Patch the adapter's narrow transport, after local authentication and creation.
    monkeypatch.setattr(usage.httpx, "AsyncClient", client)
    if currency == "USD":
        unsupported = admin.get(url).json()
        assert unsupported["status"] == "unsupported" and unsupported["balances"] == []
        # Use a persisted model-key fixture; no provider discovery or inference.
        monkeypatch.undo()
        m = admin.post(prefix + "/models", json={"model_id": "first", "kind": "llm", "api_key": MINIMAX_OVERRIDE})
        assert m.is_success
        extra["model_id"] = m.json()["id"]
        monkeypatch.setattr(usage.httpx, "AsyncClient", client)
    assert member.get(url, params=extra).status_code == 403
    assert admin.get(url, params={"model_id": "foreign"}).status_code == 404
    assert calls == []
    response = admin.get(url, params=extra)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json()["available_for_calls"] is None
    assert response.json()["credential_source"] == ("model" if extra else "provider")
    assert response.json()["balances"] == [{"currency": currency, "total_balance": "-0.0001",
        "cash_balance": "0.0000", "voucher_balance": "1.234567", "credit_balance": "2.00", "owed_amount": "0.0001"}]
    assert key not in response.text and "provider_private" not in response.text and calls == [official]

    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.get(ModelProvider, provider["id"]).base_url = "https://foreign-wallet.test/v1"
        denied = admin.get(url, params=extra).json()
        assert denied["status"] == "unconfigured" and denied["balances"] == []
        assert calls == [official]
        with Session(engine) as db, db.begin():
            db.get(ModelProvider, provider["id"]).issuer = "https://foreign-issuer.test"
        assert admin.get(url, params=extra).status_code == 404
        assert calls == [official]
    finally:
        engine.dispose()


@pytest.mark.parametrize("status,body,expected", [
    (200, {**MINIMAX_RESPONSE, "available_amount": "0.0000"}, None),
    (200, {**MINIMAX_RESPONSE, "base_resp": {"status_code": 1004, "status_msg": MINIMAX_KEY}}, "balance_request_failed"),
    (200, {**MINIMAX_RESPONSE, "base_resp": {"status_code": False}}, "balance_invalid_response"),
    (200, {k: v for k, v in MINIMAX_RESPONSE.items() if k != "available_amount"}, "balance_invalid_response"),
    (200, {**MINIMAX_RESPONSE, "cash_balance": MINIMAX_KEY}, "balance_invalid_response"),
    (200, {**MINIMAX_RESPONSE, "available_amount": 0.0}, "balance_invalid_response"),
    (200, {"base_resp": {"status_code": 0}, "model_remains": []}, "balance_invalid_response"),
    (200, {"oversized": "x" * (usage.MAX_BODY + 1)}, "balance_invalid_response"),
    (302, {}, "balance_request_failed"),
    (401, {"message": MINIMAX_KEY}, "balance_auth_failed"),
    (403, {}, "balance_auth_failed"),
    (429, {}, "balance_rate_limited"),
    (500, {}, "balance_request_failed"),
    (None, {}, "balance_timeout"),
])
def test_minimax_wallet_contract_rejects_errors_without_exposing_key(monkeypatch, status, body, expected):
    target = usage.MINIMAX_BALANCES["api.minimaxi.com"]
    real = httpx.AsyncClient
    calls = []
    def handler(request):
        calls.append(str(request.url))
        assert request.headers["authorization"] == "Bearer " + MINIMAX_KEY
        if status is None:
            raise httpx.ReadTimeout(MINIMAX_KEY, request=request)
        return httpx.Response(status, json=body, headers={"Location": "https://foreign-wallet.test"})
    monkeypatch.setattr(usage.httpx, "AsyncClient", lambda **kwargs: real(
        transport=httpx.MockTransport(handler), **kwargs))
    if expected:
        with pytest.raises(usage.BalanceFailure, match=expected) as exc:
            asyncio.run(usage.minimax_balance(MINIMAX_KEY, target))
        assert MINIMAX_KEY not in str(exc.value)
    else:
        availability, balances = asyncio.run(usage.minimax_balance(MINIMAX_KEY, target))
        assert availability is None and balances[0].total_balance == "0.0000"
    assert calls == [target[0]]
