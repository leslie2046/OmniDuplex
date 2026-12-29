"""Regression for the public Cascade rename and production migration."""
import json
import os
from uuid import uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.protocol import NATIVE_MODEL, to_native, to_public


def test_same_model_keeps_local_and_hosted_parameter_rules():
    frame = {"type": "session.update", "session": {
        "model": "cascade", "extra_body": {"top_k": 20}}}
    result = json.loads(to_native(json.dumps(frame)))
    assert result["session"]["model"] == NATIVE_MODEL
    assert result["session"]["extra_body"]["top_k"] == 20
    with pytest.raises(ValueError, match="unsupported_options"):
        to_native(json.dumps(frame), hosted_llm=True)
    assert json.loads(to_public('{"type":"session.updated","session":{"model":"native"}}'))["session"]["model"] == "cascade"


def test_migration_preserves_apps_credentials_routes_and_a_paused_gate(monkeypatch):
    url = make_url(os.environ["OD_TEST_DATABASE_URL"])
    root = create_engine(url)
    schema = "cascade_" + uuid4().hex
    with root.begin() as db:
        db.execute(text("CREATE SCHEMA " + schema))
    scope = create_engine(url.update_query_dict({"options": "-csearch_path=" + schema}))
    for key, value in {
        "OD_DATABASE_URL": scope.url.render_as_string(hide_password=False),
        "OD_ORIGIN": "https://console.example.test",
        "OD_OIDC_ISSUER": "https://issuer.example.test",
        "OD_OIDC_CLIENT_ID": "fixture",
        "OD_OIDC_CLIENT_SECRET": "fixture",
    }.items():
        monkeypatch.setenv(key, value)
    cfg = Config("alembic.ini")
    try:
        command.upgrade(cfg, "0039")
        with scope.begin() as db:
            db.execute(text("""
                INSERT INTO users(id,issuer,subject,name,status,role,version)
                VALUES(1,'issuer','s','fixture','active','admin',1)
            """))
            db.execute(text("""
                INSERT INTO apps(id,owner_id,name,description,model,enabled,version,provider_model_id,asr_model_id)
                VALUES
                  ('local',1,'local','','cascade-local',true,1,NULL,NULL),
                  ('api',1,'api','','cascade-api',true,5,'llm_id','asr_id'),
                  ('unbound',1,'unbound','','cascade-api',true,4,NULL,NULL),
                  ('aura',1,'aura','','aura',true,2,NULL,NULL)
            """))
            db.execute(text("""
                INSERT INTO api_keys(id,app_id,name,prefix,digest)
                VALUES('key','api','fixture','od_test','fixture_digest')
            """))
            db.execute(text("""
                INSERT INTO realtime_sessions(id,user_id,app_id,app_version,source,model,lease_until)
                VALUES('s',1,'api',5,'browser','cascade-api',clock_timestamp()+interval '5 minutes')
            """))
            db.execute(text("""
                INSERT INTO service_maintenance(issuer_ref,service,paused,version,updated_at)
                VALUES('issuer','cascade-local',false,1,now()),('issuer','cascade-api',true,3,now())
            """))
            db.execute(text("""
                INSERT INTO inference_alert_policies(issuer_ref,service,version,gpu_percent,ttfa_ms,
                                                     failure_percent,min_samples,consecutive)
                VALUES('issuer','cascade-local',1,95,500,30,10,2),
                      ('issuer','cascade-api',3,85,1000,50,12,3)
            """))
        with pytest.raises(Exception, match="Drain cascade session leases"):
            command.upgrade(cfg, "head")
        with scope.begin() as db:
            db.execute(text("UPDATE realtime_sessions SET ended_at=clock_timestamp(),lease_until=NULL"))
        command.upgrade(cfg, "0040")
        with scope.begin() as db:
            assert db.execute(text("SELECT id,model,enabled,version,provider_model_id,asr_model_id FROM apps ORDER BY id")).all() == [
                ("api", "cascade", True, 6, "llm_id", "asr_id"),
                ("aura", "aura", True, 2, None, None),
                ("local", "cascade", True, 2, None, None),
                ("unbound", "cascade", False, 5, None, None),
            ]
            assert db.execute(text("SELECT app_id,digest FROM api_keys")).one() == ("api", "fixture_digest")
            assert db.execute(text("SELECT app_id,model FROM realtime_sessions")).one() == ("api", "cascade")
            assert db.execute(text("SELECT service,paused,version FROM service_maintenance")).one() == ("cascade", True, 4)
            assert db.execute(text("SELECT service,gpu_percent,ttfa_ms FROM inference_alert_policies")).one() == ("cascade", 85, 500)
        with pytest.raises(Exception, match="Unsupported legacy applications exist"):
            command.upgrade(cfg, "head")
        with scope.begin() as db:
            assert db.execute(text("SELECT model FROM apps WHERE id='aura'")).scalar_one() == "aura"
            assert db.execute(text("SELECT app_id,digest FROM api_keys")).one() == ("api", "fixture_digest")
            # Remove only the deliberately seeded test row, never real data.
            db.execute(text("DELETE FROM apps WHERE id='aura'"))
            # A session may outlive its deleted application. Verify that
            # upgrading never silently drops or reattributes such history.
            db.execute(text("""
                INSERT INTO realtime_sessions(id,user_id,app_id,app_version,source,model,ended_at)
                VALUES('retired_session',1,'aura',2,'browser','aura',now())
            """))
        with pytest.raises(Exception, match="Unsupported legacy session records exist"):
            command.upgrade(cfg, "head")
        with scope.begin() as db:
            assert db.execute(text("SELECT app_id,model FROM realtime_sessions WHERE id='retired_session'")).one() == ("aura", "aura")
            assert db.execute(text("SELECT app_id,digest FROM api_keys")).one() == ("api", "fixture_digest")
            db.execute(text("DELETE FROM realtime_sessions WHERE id='retired_session'"))
        command.upgrade(cfg, "head")
        with scope.begin() as db:
            assert db.execute(text("SELECT count(*) FROM apps")).scalar_one() == 3
            assert db.execute(text("SELECT app_id,digest FROM api_keys")).one() == ("api", "fixture_digest")
        with pytest.raises(Exception, match="apps_model_check"):
            with scope.begin() as db:
                db.execute(text("UPDATE apps SET model='aura' WHERE id='local'"))
    finally:
        scope.dispose()
        with root.begin() as db:
            db.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        root.dispose()


def test_fresh_migration_accepts_exactly_two_application_modes(monkeypatch):
    url = make_url(os.environ["OD_TEST_DATABASE_URL"])
    root = create_engine(url)
    schema = "fresh_" + uuid4().hex
    with root.begin() as db:
        db.execute(text("CREATE SCHEMA " + schema))
    scope = create_engine(url.update_query_dict({"options": "-csearch_path=" + schema}))
    for key, value in {
        "OD_DATABASE_URL": scope.url.render_as_string(hide_password=False),
        "OD_ORIGIN": "https://console.example.test",
        "OD_OIDC_ISSUER": "https://issuer.example.test",
        "OD_OIDC_CLIENT_ID": "fixture",
        "OD_OIDC_CLIENT_SECRET": "fixture",
    }.items():
        monkeypatch.setenv(key, value)
    try:
        cfg = Config("alembic.ini")
        command.upgrade(cfg, "head")
        with scope.begin() as db:
            db.execute(text("""
                INSERT INTO users(id,issuer,subject,name,status,role,version)
                VALUES(1,'issuer','s','fixture','active','admin',1)
            """))
            db.execute(text("""
                INSERT INTO apps(id,owner_id,name,description,model,enabled,version)
                VALUES ('local',1,'Cascade','','cascade',true,1),
                       ('end',1,'End-to-end','','minicpm-o',true,1)
            """))
        for retired in ("aura", "hybrid", "cascade-api", "cascade-local"):
            with pytest.raises(Exception, match="apps_model_check"):
                with scope.begin() as db:
                    db.execute(text("UPDATE apps SET model=:model WHERE id='local'"), {"model": retired})
        with scope.begin() as db:
            assert db.execute(text("SELECT model FROM apps ORDER BY id")).scalars().all() == ["minicpm-o", "cascade"]
    finally:
        scope.dispose()
        with root.begin() as db:
            db.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        root.dispose()
