from datetime import datetime,timedelta,timezone
import asyncio
import json
import os

import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine,func,select
from sqlalchemy.orm import Session
from app.access import now
from app.gpu_history import digest,minute,monitor_ref
from app.host_network import NetworkSnapshot,network_history,persist_network,probe_network
from app.host_resources import persist
from app.models import HostNetworkLatest,HostNetworkSample,HostResourceSample
from tests.test_access import setup,signin
from tests.test_host_resources import config,sample
from tests.test_monitor_agent import TOKEN

REF="e"*64
REF2="f"*64

def snapshot(stamp,ref="a"*64,rx=8,tx=4):
    return dict(version=1,host_ref=ref,sampled_at=stamp.isoformat(),truncated=False,
        current=[dict(interface_ref=REF,name="eth0",rx_mbps=rx,tx_mbps=tx),
                 dict(interface_ref=REF2,name="eth1",rx_mbps=None,tx_mbps=None)],
        minutes=[dict(bucket=minute(stamp).isoformat(),sampled_at=stamp.isoformat(),
            interfaces=[dict(interface_ref=REF,name="eth0",rx_peak_mbps=rx,tx_peak_mbps=tx)])])


def test_validation_rejects_inconsistent_or_unbounded_snapshot():
    stamp=datetime.now(timezone.utc)
    good=snapshot(stamp)
    NetworkSnapshot.model_validate_json(json.dumps(good))
    bad=[{**good,"current":good["current"]*2},
         {**good,"current":[{**good["current"][0],"rx_mbps":-1}]},
         {**good,"current":[{**good["current"][0],"tx_mbps":None}]},
         {**good,"current":[{**good["current"][0],"name":"lo"}]},
         {**good,"current":[{**good["current"][0],"tx_mbps":float("inf")}]},
         {**good,"minutes":good["minutes"]*2},
         {**good,"sampled_at":"2026-01-01T00:00"},
         {**good,"minutes":[{**good["minutes"][0],"bucket":(minute(stamp)-timedelta(minutes=9)).isoformat()}]}]
    for value in bad:
        with pytest.raises(ValidationError):NetworkSnapshot.model_validate_json(json.dumps(value))


def test_network_probe_old_agent_unavailable_and_token_isolated():
    target=config("one")
    good=snapshot(datetime.now(timezone.utc))
    cases=[(200,good,True),(404,{},False),(401,{},False),
           (200,snapshot(datetime.now(timezone.utc)-timedelta(minutes=10)),False),
           (200,{**good,"unexpected":"z"*70000},False)]
    async def run():
        for status,payload,expected in cases:
            def reply(req):
                assert req.url.path=="/v1/monitor/host-network"
                assert req.headers["authorization"]=="Bearer "+TOKEN
                return httpx.Response(status,json=payload)
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
                assert (await probe_network(target,client) is not None)==expected
    asyncio.run(run())


@pytest.mark.skipif(not os.getenv("OD_TEST_DATABASE_URL"),reason="PostgreSQL test database not configured")
def test_network_alias_isolation_retention_and_real_admin_api(setup):
    setup.inference_monitors={n:config(n) for n in ("one","two","other","legacy")}
    engine=create_engine(setup.database_url.get_secret_value())
    # Use a stable previous UTC minute so all snapshots have the same bucket.
    stamp=minute(now())-timedelta(minutes=1)+timedelta(seconds=20)
    a,b,c="a"*64,"b"*64,"c"*64
    def bind(name,host):
        persist(engine,setup,[(name,monitor_ref(name,setup.inference_monitors[name]),sample(host,stamp))])
    def value(name,host,at=stamp,rx=8,tx=4):
        return (name,monitor_ref(name,setup.inference_monitors[name]),NetworkSnapshot.model_validate_json(json.dumps(snapshot(at,host,rx,tx))))
    try:
        for name,host in (("one",a),("two",a),("other",b),("legacy",c)):bind(name,host)
        persist_network(engine,setup,[value("one",a),value("two",a),value("other",b,rx=3,tx=1),value("legacy",b)])
        # Lower post-restart sample does not erase observed peaks in a minute.
        persist_network(engine,setup,[value("two",a,stamp+timedelta(seconds=1),rx=1,tx=6)])
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(HostNetworkSample))==2
            assert db.scalar(select(func.count()).select_from(HostNetworkLatest))==2
            h=network_history(db,setup,setup.oidc_issuer,"one",1)
            assert len(h.points)==1 and h.latest.rx_mbps==1
            assert h.points[0].rx_peak_mbps==8 and h.points[0].tx_peak_mbps==6
            assert network_history(db,setup,setup.oidc_issuer,"two",1).points==h.points
            assert network_history(db,setup,setup.oidc_issuer,"other",1).points[0].rx_peak_mbps==3
            assert network_history(db,setup,setup.oidc_issuer,"legacy",1).points==[]
            assert network_history(db,setup,"foreign","one",1).points==[]
            assert network_history(db,setup,setup.oidc_issuer,"one",1,REF2).latest.rx_mbps is None
            assert db.scalar(select(func.count()).select_from(HostResourceSample))==3
        with Session(engine) as db,db.begin():
            db.add(HostNetworkSample(issuer_ref=digest(setup.oidc_issuer),host_ref=digest(digest(setup.oidc_issuer)+":"+a),
                interface_ref=REF,bucket=minute(now())-timedelta(days=8),sampled_at=minute(now())-timedelta(days=8),
                name="eth0",rx_peak_mbps=10,tx_peak_mbps=20))
        persist_network(engine,setup,[])
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(HostNetworkSample))==2
        admin,member=signin(setup,"owner"),signin(setup,"member")
        path="/api/admin/inference/host-network"
        assert admin.get(path,params={"monitor_id":"one","hours":1}).is_success
        assert member.get(path,params={"monitor_id":"one","hours":1}).status_code==403
        assert admin.get(path,params={"monitor_id":"missing","hours":1}).status_code==404
        setup.inference_monitors["one"]=config("replacement")
        with Session(engine) as db:
            assert network_history(db,setup,setup.oidc_issuer,"one",1).points==[]
    finally:engine.dispose()
