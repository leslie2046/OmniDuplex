"""Provider catalog discovery and atomic bulk import regression tests."""
import httpx
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app import provider_discovery, providers
from app.models import ModelProvider
from tests.test_access import setup, signin, change, profile


def make_provider(admin):
    response = admin.post("/api/admin/providers", json={
        "name": "vLLM", "base_url": "http://router:8099/v1"})
    assert response.status_code == 201, response.text
    return "/api/admin/providers/" + response.json()["id"], response.json()


def test_discover_rejects_stale_configuration(setup, monkeypatch):
    admin = signin(setup, "owner")
    path, p = make_provider(admin)
    engine = create_engine(setup.database_url.get_secret_value())
    original = httpx.AsyncClient
    rotate = False

    def handler(request):
        assert str(request.url) == "http://router:8099/v1/models"
        assert request.method == "GET"
        if rotate:
            with Session(engine) as db, db.begin():
                row = db.get(ModelProvider, p["id"])
                row.version += 1
        return httpx.Response(200, json={"data": [
            {"id": "beta", "model_type": "ASR"}, {"id": "alpha"}, {"id": "alpha"},
            {"id": " invalid"}, {"id": "bad" + chr(10) + "name"}, {"id": ""}, {"id": 123}]})

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False and kwargs["trust_env"] is False
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(provider_discovery.httpx, "AsyncClient", client)
    monkeypatch.setattr(providers, "discover_models", provider_discovery.discover_models)
    try:
        response = admin.post(path + "/discover")
        assert response.is_success, response.text
        assert response.json() == {"model_ids": ["beta"], "kinds": {"beta": "asr"}}
        rotate = True
        response = admin.post(path + "/discover")
        assert response.status_code == 409, response.text
    finally:
        engine.dispose()


def test_bulk_import_atomic_and_idempotent(setup):
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    path, p = make_provider(admin)
    spec = {"kind": "llm", "model_ids": ["alpha", " alpha ", "beta"]}
    assert member.post(path + "/import", json=spec).status_code == 403
    first = admin.post(path + "/import", json=spec)
    assert first.is_success, first.text
    models = first.json()["models"]
    assert {m["model_id"] for m in models if m["kind"] == "llm"} == {"alpha", "beta"}
    assert [m for m in models if m["kind"] != "llm"] == p["models"]
    for invalid_kind in ({"models": [{"model_id": "alpha", "kind": "asr"}]},
                         {"models": [{"model_id": "unknown", "kind": "llm"}]}):
        assert admin.post(path + "/import", json=invalid_kind).status_code == 422
    assert admin.post(path + "/models", json={"model_id": "unknown", "kind": "llm"}).status_code == 422
    again = admin.post(path + "/import", json=spec)
    assert again.is_success and again.json()["models"] == models
    invalid = admin.post(path + "/import", json={
        "kind": "llm", "model_ids": ["gamma", " "]})
    assert invalid.status_code == 422
    catalog = admin.get("/api/admin/providers").json()
    assert catalog["providers"][0]["models"] == models
    disabled = admin.patch(path, json={"name": p["name"], "base_url": p["base_url"],
        "enabled": False, "version": p["version"]})
    assert disabled.is_success, disabled.text
    assert admin.post(path + "/import", json=spec).status_code == 409
    assert admin.post(path + "/discover").status_code == 409


def test_mixed_import_and_atomic_removal(setup):
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    path, provider = make_provider(admin)
    items = [{"model_id": "chat", "kind": "llm"}, {"model_id": "speech", "kind": "asr"}]
    assert admin.post(path + "/import", json={"models": items * 51}).status_code == 422
    models = admin.post(path + "/import", json={"models": items}).json()["models"]
    added = [m for m in models if m["kind"] in {"asr", "llm"}]
    assert {m["kind"] for m in added} == {"asr", "llm"}
    batch = path + "/models/remove-batch"
    refs = [{"id": m["id"], "version": m["version"]} for m in added]
    assert member.post(batch, json={"models": refs}).status_code == 403
    assert admin.post(batch, json={"models": refs * 2}).status_code == 422
    stale = [refs[0], dict(refs[1], version=99)]
    assert admin.post(batch, json={"models": stale}).status_code == 409
    assert admin.get("/api/admin/providers").json()["providers"][0]["models"] == models
    assert admin.post(batch, json={"models": refs}).status_code == 204
    assert admin.get("/api/admin/providers").json()["providers"][0]["models"] == provider["models"]
    assert len(admin.post(path + "/import", json={"models": items}).json()["models"]) == len(models)
