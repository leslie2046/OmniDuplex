from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.access import now
from app.main import create_app
from app.models import Application, ProviderAsrSample, RealtimeMcpCall, RealtimeResponse, RealtimeSession, User
from tests.test_access import change, profile, setup, signin


def test_platform_rollup_and_read_only_trace_are_filterable_within_issuer(setup):
    admin = signin(setup, "owner", claims={"nickname": "admin"})
    first = signin(setup, "first", claims={"nickname": "first"})
    second = signin(setup, "second", claims={"nickname": "other-owner-private"})
    empty = signin(setup, "empty", claims={"nickname": "empty"})
    pending = signin(setup, "pending")
    disabled = signin(setup, "disabled")
    for client in (first, second, empty, disabled):
        assert change(admin, profile(client), "approve").is_success
    assert change(admin, profile(disabled), "disable").is_success
    a = first.post("/api/me/apps", json={"name": "Browser", "model": "cascade-local"}).json()
    b = second.post("/api/me/apps", json={"name": "SDK", "model": "cascade-local"}).json()
    key = second.post("/api/me/apps/" + b["id"] + "/keys", json={"name": "private-sdk-name"}).json()
    uid_a, uid_b = (profile(c)["id"] for c in (first, second))
    stamp = now()
    engine = create_engine(setup.database_url.get_secret_value())
    try:
        with Session(engine) as db, db.begin():
            outsider = User(issuer="https://other.test", subject="outside", name="Outside Private",
                            role="user", status="active")
            db.add(outsider)
            db.flush()
            db.add(Application(id="outside-app", owner_id=outsider.id, name="Outside App Private",
                               description="", model="cascade-local"))
            db.add_all([
                RealtimeSession(id="own-browser-sess", user_id=uid_a, app_id=a["id"],
                                app_version=1, source="browser", started_at=stamp,
                                ended_at=stamp + timedelta(seconds=5), end_reason="client_closed"),
                RealtimeSession(id="other-sdk-private-sess", user_id=uid_b, app_id=b["id"],
                                app_version=1, source="sdk", key_id=key["key"]["id"],
                                started_at=stamp, ended_at=stamp + timedelta(seconds=8),
                                end_reason="client_closed"),
                RealtimeSession(id="outside-private-sess", user_id=outsider.id, app_id="outside-app",
                                app_version=1, source="browser", started_at=stamp),
            ])
            db.flush()
            for index, sid in enumerate(("own-browser-sess", "other-sdk-private-sess", "outside-private-sess"), 1):
                ref = f"{index:064x}"
                db.add(RealtimeResponse(id=ref, session_id=sid, started_at=stamp, ended_at=stamp,
                                        status="completed", ttfa_ms=150,
                                        stages={"0": {"omni_observed_first_ms": 17, "credential-like-key": 1},
                                                "stage-leak-marker": {"omni_observed_first_ms": 99}}))
                db.add(ProviderAsrSample(id=ref, session_id=sid, observed_at=stamp, status="succeeded", total_ms=66))
                db.add(RealtimeMcpCall(id=f"{index:032x}", session_id=sid, response_ref=ref, tool_name="lookup",
                                       tool_id="tool1", server_id="server1", started_at=stamp, ended_at=stamp,
                                       status="completed", total_ms=25))
    finally:
        engine.dispose()

    endpoint = "/api/me/dashboard"
    metrics = ("sessions", "browser_sessions", "sdk_sessions", "closed_duration_seconds", "hours",
               "responses", "linked_inputs", "avg_ttfa_ms", "input_tokens", "output_tokens")
    expected_catalog = [{"id": a["id"], "name": "Browser"}, {"id": b["id"], "name": "SDK"}]
    views = {role: c.get(endpoint).json() for role, c in [("admin", admin), ("first", first),
                                                        ("second", second), ("empty", empty)]}
    for role, result in views.items():
        assert (result["sessions"], result["browser_sessions"], result["sdk_sessions"]) == (2, 1, 1)
        assert result["closed_duration_seconds"] == 13
        assert result["platform_apps"] == expected_catalog
        assert all(result[k] == views["admin"][k] for k in metrics)
        assert "outside-" not in str(result).lower()
        assert key["key"]["id"] not in str(result)
        assert "private-sdk-name" not in str(result)
    for result in views.values():
        assert result["session_history_scope"] == "issuer"
        assert result["total"] == 2
        assert {row["id"] for row in result["rows"]} == {"own-browser-sess", "other-sdk-private-sess"}
    # The existing personal application list remains personal for the first-use CTA.
    assert [a0["id"] for a0 in views["first"]["apps"]] == [a["id"]]
    assert views["empty"]["apps"] == []
    assert all(not row["owner"] for row in views["empty"]["rows"])
    assert first.get(endpoint, params={"q": "other-owner-private"}).json()["total"] == 0
    for client in (admin, first, second, empty):
        filtered = client.get(endpoint, params={"app_id": b["id"]}).json()
        assert (filtered["sessions"], filtered["browser_sessions"], filtered["sdk_sessions"]) == (1, 0, 1)
        assert filtered["platform_apps"] == expected_catalog
        forbidden = client.get(endpoint, params={"app_id": "outside-app"}).json()
        unknown = client.get(endpoint, params={"app_id": "not-real"}).json()
        assert {k: forbidden[k] for k in metrics} == {k: unknown[k] for k in metrics}
        assert forbidden["sessions"] == 0
        assert forbidden["platform_apps"] == expected_catalog
    a_viewing_b = first.get(endpoint, params={"app_id": b["id"], "detail_app_id": a["id"]}).json()
    assert a_viewing_b["sessions"] == a_viewing_b["total"] == 1
    assert a_viewing_b["rows"][0]["id"] == "own-browser-sess"
    other_detail = first.get(endpoint, params={"detail_app_id": b["id"]}).json()
    assert other_detail["sessions"] == 2
    assert [row["id"] for row in other_detail["rows"]] == ["other-sdk-private-sess"]
    assert first.get(endpoint, params={"detail_app_id": "outside-app"}).json()["rows"] == []
    assert first.get(endpoint, params={"q": "outside-private-sess"}).json()["rows"] == []

    other_root = "/api/me/sessions/other-sdk-private-sess/"
    foreign_root = "/api/me/sessions/outside-private-sess/"
    unknown_root = "/api/me/sessions/unknown-sess/"
    app_root = "/api/me/apps/" + b["id"]
    foreign_app = "/api/me/apps/outside-app/sessions"
    stranger = TestClient(create_app(setup), base_url=setup.origin)
    for suffix in ("responses", "asr-calls", "mcp-calls"):
        for client in (admin, first, second, empty):
            page = client.get(other_root + suffix)
            assert page.status_code == 200 and page.json()["total"] == 1
            assert client.get(foreign_root + suffix).json() == client.get(unknown_root + suffix).json()
            assert client.get(foreign_root + suffix).status_code == 404
            for marker in ("credential-like-key", "stage-leak-marker", "private-sdk-name", key["secret"]):
                assert marker not in page.text
        assert pending.get(other_root + suffix).status_code == 403
        assert disabled.get(other_root + suffix).status_code == 401
        assert stranger.get(other_root + suffix).status_code == 401
    assert first.get(other_root + "responses").json()["items"][0]["stages"] == {"0": {"omni_observed_first_ms": 17}}
    assert first.get(other_root + "mcp-calls", params={"response_ref": f"{2:064x}"}).json()["total"] == 1
    for ref in (f"{1:064x}", f"{3:064x}", "f"*64):
        mismatch = first.get(other_root + "mcp-calls", params={"response_ref": ref})
        assert mismatch.status_code == 404 and mismatch.json() == {"detail": "response_missing"}
    assert first.get(foreign_app).status_code == 404
    assert first.get(app_root + "/sessions").json()["items"][0]["key_name"] is None
    assert first.get(app_root + "/sessions", params={"q": "private-sdk-name"}).json()["total"] == 0
    assert second.get(app_root + "/sessions").json()["items"][0]["key_name"] == "private-sdk-name"
    assert first.get(app_root + "/keys").status_code == 404
    assert first.post("/v1/realtime/tickets", json={"app_id": b["id"]}).status_code == 404
    assert first.delete(app_root + "?version=1").status_code == 404
    assert first.delete(other_root + "responses").status_code == 405
    assert first.get("/api/admin/audit-events").status_code == 403
    assert pending.get(endpoint).status_code == 403
    assert disabled.get(endpoint).status_code == stranger.get(endpoint).status_code == 401
