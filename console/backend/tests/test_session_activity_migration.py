"""Upgrade/downgrade checks against the actual migration, not create_all."""
import os
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def test_activity_migration_keeps_legacy_data_and_refuses_privacy_losing_downgrade(monkeypatch):
    url = make_url(os.environ["OD_TEST_DATABASE_URL"])
    schema = "activity_" + uuid4().hex
    root = create_engine(url)
    scoped = create_engine(url.update_query_dict({"options": "-csearch_path=" + schema}))
    with root.begin() as db:
        db.execute(text("CREATE SCHEMA " + schema))
    for var, value in {"OD_DATABASE_URL": scoped.url.render_as_string(hide_password=False),
        "OD_ORIGIN": "https://console.example.test", "OD_OIDC_ISSUER": "https://issuer.example.test",
        "OD_OIDC_CLIENT_ID": "fixture", "OD_OIDC_CLIENT_SECRET": "fixture"}.items():
        monkeypatch.setenv(var, value)
    cfg = Config("alembic.ini")
    try:
        command.upgrade(cfg, "0045")
        with scoped.begin() as db:
            db.execute(text("INSERT INTO users(id,issuer,subject,name,status,role,version) VALUES"
                            "(1,'issuer','owner','owner','active','admin',1),"
                            "(2,'issuer','viewer','viewer','active','user',1)"))
            db.execute(text("INSERT INTO realtime_sessions(id,user_id,app_id,app_version,source,key_id)"
                            " VALUES ('old',1,'app',1,'sdk','legacy-key')"))
        command.upgrade(cfg, "head")
        command.check(cfg)
        with scoped.begin() as db:
            assert db.execute(text("SELECT user_id,browser_user_id,sdk_user_ref FROM realtime_sessions "
                                   "WHERE id='old'")).one() == (1, None, None)
        command.downgrade(cfg, "0045")
        command.upgrade(cfg, "head")
        with scoped.begin() as db:
            db.execute(text("INSERT INTO realtime_sessions(id,user_id,browser_user_id,app_id,app_version,source)"
                            " VALUES ('shared',1,2,'app',1,'browser')"))
            db.execute(text("INSERT INTO realtime_shared_messages(id,session_id,role,observed_at,content)"
                            " VALUES ('one','shared','user',now(),'synthetic-private')"))
            assert db.execute(text("SELECT count(*) FROM realtime_messages")).scalar() == 0
        with pytest.raises(RuntimeError, match="Downgrade would lose session identity"):
            command.downgrade(cfg, "0045")
        with scoped.begin() as db:
            assert db.execute(text("SELECT content FROM realtime_shared_messages")).scalar() == "synthetic-private"
            db.execute(text("DELETE FROM realtime_sessions WHERE id='shared'"))
            assert db.execute(text("SELECT count(*) FROM realtime_shared_messages")).scalar() == 0
    finally:
        scoped.dispose()
        with root.begin() as db:
            db.execute(text("DROP SCHEMA " + schema + " CASCADE"))
        root.dispose()
