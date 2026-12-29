"""Private capture validation, encrypted persistence and Gateway boundaries."""
import asyncio
import hashlib
import hmac
import json
from base64 import urlsafe_b64decode
from threading import Thread
from types import SimpleNamespace

import pytest
from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session
from websockets.sync.server import serve

from app.main import create_app
from app.models import Audit, RealtimeSession, RealtimeStageIO, User
from app.performance import Collector
from app.protocol import native_event, to_public
from app.stage_io import (CONTENT_FIELD, PROOF_FIELD, STAGE_LIMIT, SESSION_LIMIT,
                          Writer, extract_private, has_private, persist, project, proof)
from tests.test_access import change, profile, setup, signin, legacy_app

REF = 'a' * 64
KEY = 'stage-io-test-only-signing-secret-32+bytes'


def sample(ref=REF, stage="2", status="recorded", fields=None):
    return {"request_ref": ref, "stage_id": stage, "status": status, "fields": fields if fields is not None else [
        {"label": "系统提示词", "value": "系统提示词测试"},
        {"label": "Final Answer", "value": "真实输出"},
    ]}


def prepared(session, value):
    ref, stage, payload, raw = project(value)
    return Collector(session, lambda _: None).ref("native_request", ref), stage, payload, raw


def test_private_protocol_projection_and_client_rejection():
    token = proof(KEY, clock=lambda: 1000)
    prefix, signature = token.rsplit(".", 1)
    assert prefix.startswith("odr1_")
    encoded = prefix[5:]
    claims = json.loads(urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
    assert claims["exp"] == 1060 and len(claims["nonce"]) == 32
    assert hmac.new(KEY.encode(), b"omniduplex-stage-io-v1\0" + encoded.encode(),
                    hashlib.sha256).hexdigest() == signature
    marker = {CONTENT_FIELD: [sample()]}
    event = {"type": "response.done", "response": {"id": "r", "metadata": {"vllm_omni": marker}},
             "unexpected": {"x": [{CONTENT_FIELD: [{"bad": "private"}]}]},
             "other": "public"}
    clone = json.loads(json.dumps(event))
    assert extract_private(clone) == [sample()]
    assert not has_private(clone)
    assert "系统提示词测试" not in json.dumps(clone, ensure_ascii=False)
    assert clone["other"] == "public"
    assert CONTENT_FIELD not in to_public(json.dumps(event))
    ack = {"type": "session.updated", "session": {"extra_body": {PROOF_FIELD: token}, "model": "native"}}
    assert PROOF_FIELD not in to_public(json.dumps(ack))
    assert token not in to_public(json.dumps(ack))
    with pytest.raises(ValueError):
        native_event({"type": "session.update", "session": {"extra_body": {PROOF_FIELD: token}}})
    with pytest.raises(ValueError):
        native_event({"type": "conversation.item.create", "item": {CONTENT_FIELD: [sample()]}})


@pytest.mark.parametrize("stage,label,value", [
    ("0", "输入", "AAAAAQ=="),
    ("0", "系统提示词", "wrong stage"),
    ("3", "输出", "AAAA"),
    ("5", "输出", "data:audio/wav;base64,AABB"),
    ("4", "输入", "codec tokens"),
    ("2", "hidden reasoning", "private"),
])
def test_never_admit_unrecognized_fields_or_raw_audio(stage, label, value):
    assert project(sample(stage=stage, fields=[{"label": label, "value": value}])) is None


def test_strict_shape_redaction_byte_bound_and_partial():
    value = sample(fields=[
        {"label": "输入", "value": "真实输入\n<analysis>hidden</analysis>\nAuthorization: Bearer test-secret"},
        {"label": "上下文", "value": "https://user:secret@example.test/?token=private\nsk-private0123456789"},
        {"label": "Final Answer", "value": "回答" * 20000},
    ])
    _, _, data, raw = project(value)
    assert data["status"] == "partial" and len(raw.encode()) <= STAGE_LIMIT
    assert data["fields"][-1]["truncated"]
    for secret in ("hidden", "test-secret", "user:secret", "token=private", "sk-private"):
        assert secret not in raw
    assert "真实输入" in raw
    assert project(sample(ref="not a hash")) is None
    assert project(sample(fields=[{"label": "输入", "value": []}])) is None
    assert project(sample(fields=[{"label": "输入", "value": "a", "truncated": 1}])) is None
    assert project(sample(fields=[{"label": "输入", "value": "a"}, {"label": "输入", "value": "b"}])) is None
    assert project(sample(stage="0", fields=[{"label": "输入", "value": "[音频]"}])) is not None


def test_storage_issuer_permissions_retention_and_encryption(setup):
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    owner_id, member_id = profile(admin)["id"], profile(member)["id"]
    app = admin.post("/api/me/apps", json={"name": "private", "model": "cascade"}).json()
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.add_all([RealtimeSession(id="ses_private", user_id=owner_id, browser_user_id=member_id,
                        app_id=app["id"], app_version=1, source="browser", trace_enabled=True),
                       RealtimeSession(id="ses_other", user_id=owner_id, browser_user_id=owner_id,
                        app_id=app["id"], app_version=1, source="browser", trace_enabled=True)])
        row = prepared("ses_private", sample())
        persist(engine, setup, "ses_private", [row])
        url = f"/api/me/sessions/ses_private/stage-io/{row[0]}/2"
        # Same-issuer active users may inspect recorded Stage IO.
        assert admin.get("/api/me/sessions/ses_private/responses").is_success
        assert admin.get(url).status_code == 200
        output = member.get(url)
        assert output.status_code == 200 and output.headers["cache-control"] == "no-store"
        assert output.json()["fields"][0]["value"] == "系统提示词测试"
        assert member.get(url.replace("ses_private", "ses_other")).json() == {"status":"unavailable","fields":[]}
        assert member.get(url.replace(row[0], "b"*64)).json() == {"status": "unavailable", "fields": []}
        with Session(engine) as db:
            saved = db.get(RealtimeStageIO, ("ses_private", row[0], "2"))
            assert saved.ciphertext.startswith("v1:") and "真实输出" not in saved.ciphertext
            events = db.scalars(select(Audit).where(Audit.action == "stage_io.read")).all()
            assert len(events) == 2 and all("真实输出" not in e.after for e in events)
            assert {e.actor_id for e in events} == {owner_id, member_id}
        # Stage content must never appear in ordinary performance or message routes.
        assert "系统提示词测试" not in member.get("/api/me/sessions/ses_private/responses").text
        assert "系统提示词测试" not in member.get("/api/me/sessions/ses_private/messages").text
        with Session(engine) as db, db.begin():
            db.execute(delete(RealtimeSession).where(RealtimeSession.id == "ses_private"))
        with Session(engine) as db:
            assert db.get(RealtimeStageIO, ("ses_private", row[0], "2")) is None
        assert member.get(url).status_code == 404
    finally:
        engine.dispose()


def test_database_bound_and_terminal_snapshot(setup):
    admin = signin(setup, "owner")
    uid = profile(admin)["id"]
    app = admin.post("/api/me/apps", json={"name": "bound", "model": "cascade"}).json()
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            db.add(RealtimeSession(id="ses_bound", user_id=uid, app_id=app["id"], app_version=1,
                                   source="browser", trace_enabled=True))
        first = prepared("ses_bound", sample(status="partial"))
        persist(engine, setup, "ses_bound", [first])
        final = prepared("ses_bound", sample(fields=[{"label":"Final Answer","value":"done"}]))
        persist(engine, setup, "ses_bound", [final, first])
        with Session(engine) as db:
            saved = db.get(RealtimeStageIO, ("ses_bound", first[0], "2"))
            assert saved.status == "recorded"
        assert admin.get(f"/api/me/sessions/ses_bound/stage-io/{first[0]}/2").json()["fields"][0]["value"] == "done"
        rows = [prepared("ses_bound", sample(ref=f"{i:064x}", fields=[{"label":"输入", "value":"文" * 40000}]))
                for i in range(1, 21)]
        persist(engine, setup, "ses_bound", rows)
        with Session(engine) as db:
            records = db.scalars(select(RealtimeStageIO).where(RealtimeStageIO.session_id == "ses_bound")).all()
            assert sum(r.size_bytes for r in records) <= SESSION_LIMIT
            assert len(records) < len(rows) + 1
    finally:
        engine.dispose()


def test_writer_is_bounded_and_failures_do_not_escape(monkeypatch):
    async def run():
        def fail(*args):
            raise RuntimeError("private content should never be logged")
        monkeypatch.setattr("app.stage_io.persist", fail)
        writer = Writer(None, None, "session", lambda kind, ref: ref)
        writer.observe([sample(ref=f"{i:064x}") for i in range(200)])
        assert writer.queue.qsize() == writer.queue.maxsize == 8
        assert writer.bytes <= SESSION_LIMIT
        await writer.close()
    asyncio.run(run())


@pytest.mark.parametrize("enabled,mcp_enabled", [(True,True), (True,False), (False,True), (False,False)])
def test_gateway_private_markers_not_forwarded_and_unproofed_dropped(setup, enabled, mcp_enabled):
    setup.cascade_route_secret = SecretStr(KEY if enabled else "")
    setup.mcp_executor_enabled = mcp_enabled

    def upstream(ws):
        event = json.loads(ws.recv())
        assert event["type"] == "session.update"
        if enabled:
            assert event["session"]["extra_body"][PROOF_FIELD].startswith("odr1_")
        else:
            assert PROOF_FIELD not in event["session"].get("extra_body", {})
        ws.send(json.dumps({"type":"session.updated", "session":event["session"]}))
        response = {"type": "response.done", "response": {"id":"r", "status":"completed",
            "metadata": {"vllm_omni": {CONTENT_FIELD: [sample()]}}}}
        ws.send(json.dumps(response))
        # Keep the connection alive until the Gateway releases it.
        for raw in ws:
            assert CONTENT_FIELD not in raw and PROOF_FIELD not in raw

    with serve(upstream, "127.0.0.1", 0) as server:
        setup.cascade_upstream = f"ws://127.0.0.1:{server.socket.getsockname()[1]}/v1/realtime"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            client = signin(setup, "owner")
            app = legacy_app(setup, client, {"name":"gateway", "model":"cascade"}).json()
            assert client.post("/v1/realtime/tickets", json={"app_id":app["id"]}).status_code == 204
            headers = {"origin": setup.origin, "cookie": "; ".join(f"{k}={v}" for k,v in client.cookies.items())}
            with TestClient(create_app(setup)) as proxy, proxy.websocket_connect("/v1/realtime", headers=headers) as ws:
                ws.send_json({"type":"session.update", "session":{"model":"cascade"}})
                echo = ws.receive_text()
                assert PROOF_FIELD not in echo and "odr1_" not in echo
                result = ws.receive_text()
                assert CONTENT_FIELD not in result and "系统提示词测试" not in result
                ws.send_json({"type":"conversation.item.create", "item":{CONTENT_FIELD:[sample()]}})
                with pytest.raises(WebSocketDisconnect):
                    # Existing queued timing events, if any, are also content-free.
                    while True:
                        assert CONTENT_FIELD not in ws.receive_text()
            engine = create_engine(setup.database_url.get_secret_value())
            try:
                with Session(engine) as db:
                    row = db.scalars(select(RealtimeStageIO)).one_or_none()
                    if not enabled:
                        assert row is None
                        return
                    assert row is not None
                    sid, ref = row.session_id, row.request_ref
                assert client.get(f"/api/me/sessions/{sid}/stage-io/{ref}/2").json()["fields"][0]["value"] == "系统提示词测试"
            finally:
                engine.dispose()
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_four_native_references_for_tool_continuation_remain_distinct(setup):
    owner = signin(setup, "owner")
    owner_id = profile(owner)["id"]
    app = owner.post("/api/me/apps", json={"name": "tool trace", "model": "cascade"}).json()
    engine = create_engine(setup.database_url.get_secret_value())
    sid = "ses_four_requests"
    request_ids = [c * 64 for c in "abcd"]
    observations = [
        sample(request_ids[0], "0", fields=[{"label":"输入","value":"[音频]"},{"label":"输出","value":"weather"}]),
        sample(request_ids[1], "1", fields=[{"label":"输入","value":"weather"},{"label":"输出 · 判定结果","value":"YES"}]),
        sample(request_ids[2], "2", fields=[{"label":"输入","value":"weather"},{"label":"输出 · 工具调用","value":"get_weather"}]),
        sample(request_ids[3], "2", fields=[{"label":"输入","value":"weather"},{"label":"Final Answer","value":"sunny"}]),
        sample(request_ids[3], "3", fields=[{"label":"输入","value":"sunny"},{"label":"输出","value":"[音频]"}]),
    ]
    try:
        with Session(engine) as db, db.begin():
            db.add(RealtimeSession(id=sid, user_id=owner_id, browser_user_id=owner_id,
                                   app_id=app["id"], app_version=1, source="browser", trace_enabled=True))
        rows = [prepared(sid, observation) for observation in observations]
        persist(engine, setup, sid, rows)
        for row, original in zip(rows, observations, strict=True):
            response = owner.get(f"/api/me/sessions/{sid}/stage-io/{row[0]}/{row[1]}")
            assert response.is_success
            assert [(field["label"], field["value"]) for field in response.json()["fields"]] == [
                (field["label"], field["value"]) for field in original["fields"]]
        assert rows[-1][0] == rows[-2][0] and rows[-1][1] != rows[-2][1]
        assert owner.get(f"/api/me/sessions/{sid}/stage-io/{rows[-1][0]}/4").json()["status"] == "unavailable"
    finally:
        engine.dispose()
