"""Race two independently pooled gateways for one shared Head/Talker slot."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import os
from threading import Barrier
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from starlette.datastructures import Headers, QueryParams

from app import gateway
from app.access import digest, now
from app.lifecycle import renew
from app.models import ApiKey, Application, Base, ModelProvider, ProviderModel, RealtimeSession, User
from app.model_schema import model_profile
from app.route_identity import route_leases
from tests.test_shared_cascade import settings


def test_shared_slot_race_and_recovery():
    url = make_url(os.environ["OD_TEST_DATABASE_URL"])
    schema = "slots_" + uuid4().hex
    root = create_engine(url)
    with root.begin() as conn:
        conn.execute(text("CREATE SCHEMA " + schema))
    scoped = url.update_query_dict({"options": "-csearch_path=" + schema})
    engines = [create_engine(scoped) for _ in range(2)]
    try:
        Base.metadata.create_all(engines[0])
        exercise_slots(engines)
    finally:
        for engine in engines:
            engine.dispose()
        with root.begin() as conn:
            conn.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        root.dispose()


def exercise_slots(engines):
    cfg = settings(shared_cascade_max_sessions=1)
    sockets = []
    with Session(engines[0]) as db, db.begin():
        user = User(issuer=cfg.oidc_issuer, subject="test", name="test", status="active")
        db.add(user)
        db.flush()
        # Exercise the real resolver and selected YAML profile rather than a
        # synthetic binding with no matching provider/model records.
        db.add(ModelProvider(id="p", issuer=cfg.oidc_issuer, name="vLLM", preset_id="vllm",
                             base_url="http://fixture.invalid/v1"))
        db.flush()
        db.add(ProviderModel(id="m", provider_id="p", model_id="Qwen/Qwen3.5-9B",
                             alias="test", kind="llm"))
        db.flush()
        for name, model_id in (("local", None), ("api", "m")):
            db.add(Application(id=name, owner_id=user.id, name=name, model="cascade",
                               provider_model_id=model_id, description=""))
            db.flush()
            secret = "od_sk_" + uuid4().hex
            db.add(ApiKey(id=name, app_id=name, name=name, prefix=secret[:8], digest=digest(secret)))
            sockets.append(NS(query_params=QueryParams({"model": "cascade"}),
                              headers=Headers({"authorization": "Bearer " + secret}),
                              accept=AsyncMock(), close=AsyncMock()))

    barrier = Barrier(2)

    def race(i):
        barrier.wait(timeout=5)
        try:
            return gateway.authorize(engines[i], cfg, sockets[i])
        except gateway.CapacityExhausted:
            return None

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(race, range(2)))
    assert results.count(None) == 1
    loser = results.index(None)
    winner = results[1 - loser]
    with Session(engines[0]) as db:
        assert route_leases(db, cfg, cfg.cascade_upstream) == 1
    assert renew(engines[1], winner)
    with Session(engines[0]) as db, db.begin():
        db.execute(update(RealtimeSession).where(RealtimeSession.id == winner.id)
                   .values(lease_until=now() - timedelta(seconds=1)))
    assert not renew(engines[1], winner)
    replacement = gateway.authorize(engines[loser], cfg, sockets[loser])
    assert replacement.model == winner.model == "cascade"
    assert replacement.app_id != winner.app_id and replacement.binding != winner.binding
    hosted = replacement if replacement.app_id == "api" else winner
    assert hosted.llm_profile == model_profile("vllm", "Qwen/Qwen3.5-9B")
    assert (replacement if replacement.app_id == "local" else winner).llm_profile is None
    for _ in range(2):
        gateway.finish(engines[0], winner, "client_closed")
    with pytest.raises(gateway.CapacityExhausted):
        gateway.authorize(engines[0], cfg, sockets[0])
    gateway.finish(engines[1], replacement, "client_closed")

    # Fail after admission, before the upstream handshake completes.
    endpoint = gateway.gateway_router(cfg, engines[0]).routes[0].endpoint
    with patch.object(gateway, "FixedUpstream", side_effect=OSError("offline")):
        asyncio.run(endpoint(sockets[0]))
    sockets[0].close.assert_awaited_once_with(code=1011)
    final = gateway.authorize(engines[1], cfg, sockets[1])
    assert final.model == "cascade"
    gateway.finish(engines[0], final, "client_closed")
    with Session(engines[1]) as db:
        assert route_leases(db, cfg, cfg.cascade_upstream) == 0

    # A model changed after route resolution must not receive a stale grant.
    with Session(engines[0]) as db, db.begin():
        stale = gateway.resolve(db, cfg, db.get(Application, "api"))
        db.execute(update(ProviderModel).where(ProviderModel.id == "m").values(version=2))
    assert stale is not None
    with patch.object(gateway, "resolve", return_value=stale):
        assert gateway.authorize(engines[0], cfg, sockets[1]) is None
    with Session(engines[1]) as db:
        assert route_leases(db, cfg, cfg.cascade_upstream) == 0
