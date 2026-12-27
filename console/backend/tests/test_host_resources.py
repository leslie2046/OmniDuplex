from datetime import timedelta
import json
from sqlalchemy import create_engine,select,func
from sqlalchemy.orm import Session
from app.access import now
from app.config import InferenceMonitor
from app.gpu_history import monitor_ref,minute,digest
from app.host_resources import HostSample,persist,history
from app.models import HostResourceSample
from tests.test_access import setup,signin
from tests.test_monitor_agent import TOKEN,PROFILE

def config(name):
    return InferenceMonitor(service="cascade",profile=PROFILE,endpoint=f"https://{name}.internal/v1/monitor/snapshot",token=TOKEN)

def sample(ref,stamp):
    return HostSample.model_validate_json(json.dumps(dict(version=1,host_ref=ref,sampled_at=stamp.isoformat(),
        cpu_percent=20,cpu_threads=32,cpu_cores=16,memory_total_bytes=1000,memory_used_bytes=600,
        storage_total_bytes=5000,storage_used_bytes=2000)))

def test_scoped_host_history(setup):
    setup.inference_monitors={n:config(n) for n in ("one","two","other")}
    engine=create_engine(setup.database_url.get_secret_value())
    stamp=minute(now())-timedelta(minutes=1)+timedelta(seconds=15)
    a,b="a"*64,"b"*64
    def save(name,ref,at=stamp):
        persist(engine,setup,[(name,monitor_ref(name,setup.inference_monitors[name]),sample(ref,at))])
    try:
        save("one",a);save("two",a);save("other",b)
        with Session(engine) as db:
            assert db.scalar(select(func.count()).select_from(HostResourceSample))==2
            first=history(db,setup,setup.oidc_issuer,"one",1)
            assert first.bindings[0].host_ref==first.bindings[1].host_ref
            assert first.bindings[0].host_ref!=first.bindings[2].host_ref
            assert len(first.points)==1 and first.latest.memory_used_bytes==600
            assert history(db,setup,"foreign","one",1).points==[]
        save("one",b,stamp-timedelta(seconds=1))
        with Session(engine) as db:
            changed=history(db,setup,setup.oidc_issuer,"one",1)
            assert changed.bindings[0].host_ref==changed.bindings[2].host_ref
            assert changed.bindings[0].host_ref!=changed.bindings[1].host_ref
        admin,member=signin(setup,"owner"),signin(setup,"member")
        path="/api/admin/inference/host-resources"
        assert admin.get(path,params={"monitor_id":"one","hours":1}).is_success
        assert member.get(path,params={"monitor_id":"one","hours":1}).status_code==403
        assert admin.get(path,params={"monitor_id":"missing","hours":1}).status_code==404
        setup.inference_monitors["one"]=config("replacement")
        with Session(engine) as db:
            assert history(db,setup,setup.oidc_issuer,"one",1).points==[]
    finally:engine.dispose()

def test_host_migration(monkeypatch):
    import os
    from uuid import uuid4
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import text,inspect
    from sqlalchemy.engine import make_url
    url=make_url(os.environ["OD_TEST_DATABASE_URL"])
    schema="host_"+uuid4().hex
    root=create_engine(url)
    scoped=create_engine(url.update_query_dict({"options":"-csearch_path="+schema}))
    with root.begin() as db:
        db.execute(text("CREATE SCHEMA "+schema))
    for var,val in {"OD_DATABASE_URL":scoped.url.render_as_string(hide_password=False),
        "OD_ORIGIN":"https://console.example.test","OD_OIDC_ISSUER":"https://issuer.example.test",
        "OD_OIDC_CLIENT_ID":"fixture","OD_OIDC_CLIENT_SECRET":"fixture"}.items():
        monkeypatch.setenv(var,val)
    cfg=Config("alembic.ini")
    try:
        command.upgrade(cfg,"0049")
        command.upgrade(cfg,"0050")
        assert "host_resource_samples" in inspect(scoped).get_table_names()
        assert "realtime_stage_io" not in inspect(scoped).get_table_names()
        command.upgrade(cfg,"0051")
        assert "host_resource_samples" in inspect(scoped).get_table_names()
        assert "realtime_stage_io" in inspect(scoped).get_table_names()
        command.upgrade(cfg,"head")
        assert "realtime_tool_io" in inspect(scoped).get_table_names()
        assert "host_network_samples" in inspect(scoped).get_table_names()
        assert "host_network_latest" in inspect(scoped).get_table_names()
        command.check(cfg)
        command.downgrade(cfg,"0050")
        assert "realtime_tool_io" not in inspect(scoped).get_table_names()
        assert "host_network_samples" not in inspect(scoped).get_table_names()
        assert "host_network_latest" not in inspect(scoped).get_table_names()
        assert "realtime_stage_io" not in inspect(scoped).get_table_names()
        assert "host_resource_samples" in inspect(scoped).get_table_names()
        command.downgrade(cfg,"0049")
        assert "host_resource_samples" not in inspect(scoped).get_table_names()
        assert "gpu_history_samples" in inspect(scoped).get_table_names()
        command.upgrade(cfg,"0050")
        assert "host_resource_samples" in inspect(scoped).get_table_names()
        command.upgrade(cfg,"head")
        command.check(cfg)
    finally:
        scoped.dispose()
        with root.begin() as db:db.execute(text("DROP SCHEMA "+schema+" CASCADE"))
        root.dispose()

def test_probe_rejects_invalid_stale_and_oversize():
    import asyncio
    import httpx
    from app.host_resources import probe_host
    from datetime import datetime,timezone
    target=config("one")
    valid=sample("a"*64,datetime.now(timezone.utc)).model_dump(mode="json")
    async def run():
        cases=[(200,valid,True),(404,{},False),
               (200,{**valid,"sampled_at":(now()-timedelta(minutes=5)).isoformat()},False),
               (200,{**valid,"cpu_percent":101},False),(200,{**valid,"unexpected":"x"*9000},False)]
        for status,payload,good in cases:
            def reply(request):
                assert request.url.path=="/v1/monitor/host-resources"
                assert request.headers["authorization"]=="Bearer "+TOKEN
                return httpx.Response(status,json=payload)
            async with httpx.AsyncClient(transport=httpx.MockTransport(reply),follow_redirects=False) as client:
                assert (await probe_host(target,client) is not None)==good
    asyncio.run(run())
