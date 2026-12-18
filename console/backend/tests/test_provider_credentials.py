"""Verify fixed provider management and credential isolation."""
import base64

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.api_binding import available, managed_route_config
from app.models import Audit, ModelProvider
from app.provider_credentials import CredentialError, decrypt, encrypt
from tests.test_access import setup, signin, change, profile

ROOT = "/api/admin/providers"
SECRET = "fixture-provider-key-not-for-public-response"
ROTATED = "fixture-rotated-key"


def test_hybrid_encryption_and_key_loss(tmp_path):
    issuer, provider = "issuer-a", "provider-a"
    ciphertext = encrypt(tmp_path, issuer, provider, SECRET, create=True)
    assert ciphertext != encrypt(tmp_path, issuer, provider, SECRET)
    assert SECRET not in ciphertext
    assert decrypt(tmp_path, issuer, provider, ciphertext) == SECRET
    with pytest.raises(CredentialError):
        decrypt(tmp_path, issuer, "provider-b", ciphertext)
    with pytest.raises(CredentialError):
        decrypt(tmp_path, "issuer-b", provider, ciphertext)
    payload = bytearray(base64.b64decode(ciphertext.removeprefix("v1:")))
    payload[-1] ^= 1
    with pytest.raises(CredentialError):
        decrypt(tmp_path, issuer, provider, "v1:" + base64.b64encode(payload).decode())
    pem = next(tmp_path.glob("*.pem"))
    assert pem.stat().st_mode & 0o777 == 0o600
    pem.unlink()
    with pytest.raises(CredentialError):
        decrypt(tmp_path, issuer, provider, ciphertext)
    with pytest.raises(CredentialError):
        encrypt(tmp_path, issuer, provider, ROTATED)
    assert not list(tmp_path.glob("*.pem"))


def test_provider_catalog_database_credentials_and_rotation(setup, tmp_path):
    from pydantic import SecretStr

    setup.provider_key_dir = str(tmp_path / "keys")
    setup.cascade_api_dynamic_upstream = "ws://api-head:8090/v1/realtime"
    setup.cascade_api_route_secret = SecretStr("fixture-route-signing-key-at-least-32-bytes")
    setup.api_llm_resolve_token = SecretStr("fixture_private_resolver_token_32bytes")
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    spec = {"name": "DeepSeek", "base_url": "https://api.deepseek.com", "enabled": True}
    assert member.post(ROOT, json={**spec, "api_key": SECRET}).status_code == 403
    assert admin.post(ROOT, json={**spec, "name": "Arbitrary"}).status_code == 422
    assert admin.post(ROOT, json={**spec, "base_url": "https://wrong.example"}).status_code == 422
    invalid = admin.post(ROOT, json={**spec, "api_key": {"value": SECRET}})
    assert invalid.status_code == 422 and SECRET not in invalid.text
    response = admin.post(ROOT, json={**spec, "api_key": SECRET})
    assert response.status_code == 201, response.text
    assert SECRET not in response.text and "api_key" not in response.json()
    row = response.json()
    assert row["has_api_key"] and row["configured"]
    assert row["api_key_preview"] == "********" + SECRET[-4:]
    assert admin.patch(ROOT + "/" + row["id"], json={**spec, "version": row["version"],
        "api_key": row["api_key_preview"]}).status_code == 422
    path = ROOT + "/" + row["id"]
    assert admin.post(ROOT, json={**spec, "name": "deepseek"}).status_code == 409
    assert admin.delete(path, params={"version": row["version"]}).status_code == 409
    assert admin.patch(path, json={**spec, "name": "vLLM", "version": row["version"]}).status_code == 422
    response = admin.post(path + "/models", json={"model_id": "test-model", "kind": "llm"})
    assert response.status_code == 201
    model_id = response.json()["id"]
    engine = create_engine(setup.database_url.get_secret_value())

    def snapshot():
        with Session(engine) as db:
            record = db.get(ModelProvider, row["id"])
            binding = next(available(db, setup, model_id), None)
            descriptor = ({"route": binding.worker_route, "connection_ref": binding.connection_ref,
                           "model_id": binding.model_id} if binding else None)
            return record.credential_ciphertext, descriptor

    def resolve(descriptor):
        with Session(engine) as db:
            return managed_route_config(db, setup, descriptor)

    try:
        cipher, descriptor = snapshot()
        assert cipher and cipher.startswith("v1:") and SECRET not in cipher
        assert descriptor is not None and SECRET not in str(descriptor)
        assert resolve(descriptor)["api_key"] == SECRET
        response = admin.patch(path, json={**spec, "version": row["version"]})
        assert response.is_success and response.json()["has_api_key"]
        assert snapshot()[0] == cipher  # omitted key preserves the stored ciphertext
        row = response.json()
        assert admin.patch(path, json={**spec, "base_url": "https://api.deepseek.com/v1",
                                       "version": row["version"]}).status_code == 422
        _, old_descriptor = snapshot()
        response = admin.patch(path, json={**spec, "version": row["version"], "api_key": ROTATED})
        assert response.is_success and ROTATED not in response.text
        row = response.json()
        new_cipher, new_descriptor = snapshot()
        assert new_cipher != cipher and resolve(old_descriptor) is None
        assert resolve(new_descriptor)["api_key"] == ROTATED
        assert ROTATED not in admin.get(ROOT).text and ROTATED not in member.get("/api/me/apps/available-api-models").text
        with Session(engine) as db:
            audits = db.scalars(select(Audit)).all()
            assert all(SECRET not in str((event.before, event.after)) and
                       ROTATED not in str((event.before, event.after)) for event in audits)
        # Loss of the persistent key must fail closed rather than regenerate it.
        next((tmp_path / "keys").glob("*.pem")).unlink()
        assert resolve(new_descriptor) is None
        response = admin.patch(path, json={**spec, "version": row["version"], "api_key": SECRET})
        assert response.status_code == 503 and SECRET not in response.text
        assert snapshot()[0] == new_cipher
        response = admin.patch(path, json={**spec, "version": row["version"], "api_key": ""})
        assert response.is_success and not response.json()["has_api_key"]
        assert not response.json()["configured"] and snapshot() == (None, None)
    finally:
        engine.dispose()


def test_model_credentials_override_inheritance_references_and_key_loss(setup):
    from pathlib import Path
    from pydantic import SecretStr
    from app.models import ProviderModel
    from app.provider_credentials import model_identity

    setup.cascade_api_dynamic_upstream = "ws://api-head:8090/v1/realtime"
    setup.cascade_api_route_secret = SecretStr("fixture-route-signing-key-at-least-32-bytes")
    setup.api_llm_resolve_token = SecretStr("fixture_private_resolver_token_32bytes")
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    spec = {"name": "DeepSeek", "base_url": "https://api.deepseek.com", "enabled": True}
    response = admin.post(ROOT, json=spec)
    assert response.status_code == 201, response.text
    provider = response.json()
    assert not provider["configured"]
    path = ROOT + "/" + provider["id"]
    models = path + "/models"
    first_spec = {"model_id": "first", "kind": "llm", "alias": "First", "enabled": True}
    second_spec = {"model_id": "second", "kind": "llm", "alias": "Second", "enabled": True}
    override = "fixture-model-only-credential"
    assert member.post(models, json={**first_spec, "api_key": override}).status_code == 403
    invalid = admin.post(models, json={**first_spec, "api_key": {"raw": override}})
    assert invalid.status_code == 422 and override not in invalid.text
    response = admin.post(models, json={**first_spec, "api_key": override})
    assert response.status_code == 201, response.text
    first = response.json()
    assert "api_key" not in first and override not in response.text
    assert first["credential_source"] == "model" and first["app_count"] == 0
    # A new credentialless model cannot be classified. Preserve coverage of
    # existing credentialless registrations by seeding a pre-upgrade row.
    assert admin.post(models, json=second_spec).status_code == 409
    engine = create_engine(setup.database_url.get_secret_value())
    with Session(engine) as db, db.begin():
        db.add(ProviderModel(id="pm_legacy_second", provider_id=provider["id"], **second_spec))
    engine.dispose()
    second = next(m for m in admin.get(ROOT).json()["providers"][0]["models"] if m["model_id"] == "second")
    assert second["credential_source"] == "none"
    first_path = models + "/" + first["id"]
    second_path = models + "/" + second["id"]
    assert {m["id"] for m in member.get("/api/me/apps/available-api-models").json()} == {first["id"], "local-llm"}
    assert admin.post(path + "/discover").status_code == 409  # no provider-wide key

    engine = create_engine(setup.database_url.get_secret_value())

    def snapshot(mid):
        with Session(engine) as db:
            m = db.get(ProviderModel, mid)
            b = next(available(db, setup, mid), None)
            descriptor = {"route": b.worker_route, "connection_ref": b.connection_ref,
                          "model_id": b.model_id} if b else None
            return m.credential_ciphertext, descriptor

    def resolve(descriptor):
        with Session(engine) as db:
            return managed_route_config(db, setup, descriptor)

    try:
        ciphertext, first_descriptor = snapshot(first["id"])
        assert ciphertext.startswith("v1:") and override not in ciphertext
        assert resolve(first_descriptor)["api_key"] == override
        with pytest.raises(CredentialError):
            decrypt(setup.provider_key_dir, setup.oidc_issuer,
                    model_identity(provider["id"], second["id"]), ciphertext)
        # Provider-wide credentials are optional for model-specific routing.
        assert snapshot(second["id"]) == (None, None)
        response = admin.patch(path, json={**spec, "version": provider["version"], "api_key": SECRET})
        assert response.is_success, response.text
        provider = response.json()
        assert provider["configured"]
        assert {m["credential_source"] for m in provider["models"]} == {"provider", "model"}
        assert resolve(first_descriptor) is None
        _, first_descriptor = snapshot(first["id"])
        _, second_descriptor = snapshot(second["id"])
        assert resolve(first_descriptor)["api_key"] == override
        assert resolve(second_descriptor)["api_key"] == SECRET
        assert admin.patch(path, json={**spec, "base_url": "https://api.deepseek.com/v1",
                                      "version": provider["version"], "api_key": SECRET}).status_code == 422
        assert admin.patch(first_path, json={**first_spec, "model_id": "different",
                                           "version": first["version"]}).status_code == 422
        response = admin.patch(first_path, json={**first_spec, "version": first["version"]})
        assert response.is_success
        first = response.json()
        assert snapshot(first["id"])[0] == ciphertext
        _, old = snapshot(first["id"])
        response = admin.patch(first_path, json={**first_spec, "version": first["version"], "api_key": ROTATED})
        assert response.is_success and ROTATED not in response.text
        first = response.json()
        rotated_cipher, new_descriptor = snapshot(first["id"])
        assert rotated_cipher != ciphertext and resolve(old) is None
        assert resolve(new_descriptor)["api_key"] == ROTATED
        assert snapshot(second["id"])[1] == second_descriptor
        assert resolve(second_descriptor)["api_key"] == SECRET
        # An authenticated internal worker lookup must fail closed, not fall back
        # to the provider credential if an override is corrupt or from a sibling.
        with Session(engine) as db, db.begin():
            db.get(ProviderModel, first["id"]).credential_ciphertext = "v1:invalid"
        _, invalid_descriptor = snapshot(first["id"])
        assert resolve(invalid_descriptor) is None
        with Session(engine) as db, db.begin():
            db.get(ProviderModel, first["id"]).credential_ciphertext = rotated_cipher
        response = admin.patch(first_path, json={**first_spec, "version": first["version"], "api_key": ""})
        assert response.is_success and response.json()["credential_source"] == "provider"
        first = response.json()
        assert snapshot(first["id"])[0] is None
        assert resolve(new_descriptor) is None
        assert resolve(snapshot(first["id"])[1])["api_key"] == SECRET

        # App references are scoped to the issuer and prevent orphan bindings.
        app_root = "/api/me/apps"
        response = member.post(app_root, json={"name": "Consumer", "model": "cascade-api",
                                              "provider_model_id": first["id"]})
        assert response.status_code == 201, response.text
        app = response.json()
        catalog = admin.get(ROOT).json()["providers"][0]
        assert catalog["app_count"] == 1
        assert next(m for m in catalog["models"] if m["id"] == first["id"])["app_count"] == 1
        assert admin.delete(first_path, params={"version": first["version"]}).status_code == 409
        assert member.delete(app_root + "/" + app["id"], params={"version": app["version"]}).status_code == 204
        assert admin.delete(first_path, params={"version": first["version"]}).status_code == 204
        assert admin.get(ROOT).json()["providers"][0]["app_count"] == 0

        # Leave only a model ciphertext, then lose the shared issuer key.
        response = admin.patch(second_path, json={**second_spec, "version": second["version"],
                                                "api_key": override})
        assert response.is_success, response.text
        second = response.json()
        response = admin.patch(path, json={**spec, "version": provider["version"], "api_key": ""})
        assert response.is_success
        provider = response.json()
        assert not provider["has_api_key"] and not provider["configured"]
        _, second_descriptor = snapshot(second["id"])
        assert resolve(second_descriptor)["api_key"] == override
        next(Path(setup.provider_key_dir).glob("*.pem")).unlink()
        assert resolve(second_descriptor) is None
        assert admin.patch(path, json={**spec, "version": provider["version"], "api_key": SECRET}).status_code == 503
        assert admin.post("/api/admin/mcp", json={"name": "Test", "label": "test",
            "endpoint": "https://mcp.test/mcp"}).status_code == 503
        assert admin.patch(second_path, json={**second_spec, "version": second["version"],
                                            "api_key": ROTATED}).status_code == 503
        assert not list(Path(setup.provider_key_dir).glob("*.pem"))
        public = admin.get(ROOT).text + admin.get("/api/admin/audit-events").text
        assert all(secret not in public for secret in (SECRET, override, ROTATED))
    finally:
        engine.dispose()


def test_thinking_policy_is_model_owned_and_version_pinned(setup):
    from pydantic import SecretStr

    setup.cascade_api_dynamic_upstream = "ws://api-head:8090/v1/realtime"
    setup.cascade_api_route_secret = SecretStr("fixture-route-signing-key-at-least-32-bytes")
    setup.api_llm_resolve_token = SecretStr("fixture_private_resolver_token_32bytes")
    admin = signin(setup, "owner")
    member = signin(setup, "member")
    assert change(admin, profile(member), "approve").is_success
    p = admin.post(ROOT, json={"name": "DeepSeek", "base_url": "https://api.deepseek.com",
                              "api_key": SECRET}).json()
    models = ROOT + "/" + p["id"] + "/models"
    spec = {"model_id": "thinking-model", "kind": "llm", "alias": "Thinking", "enabled": True}
    assert admin.post(models, json={**spec, "kind": "asr", "enable_thinking": True}).status_code == 422
    assert admin.post(models, json={**spec, "enable_thinking": "true"}).status_code == 422
    response = admin.post(models, json=spec)
    assert response.status_code == 201, response.text
    m = response.json()
    assert m["enable_thinking"] is None
    path = models + "/" + m["id"]
    engine = create_engine(setup.database_url.get_secret_value())

    def descriptor():
        with Session(engine) as db:
            b = next(available(db, setup, m["id"]))
            return {"route": b.worker_route, "connection_ref": b.connection_ref, "model_id": b.model_id}

    def resolve(d):
        with Session(engine) as db:
            return managed_route_config(db, setup, d)

    try:
        old = descriptor()
        assert resolve(old)["enable_thinking"] is None
        assert member.patch(path, json={**spec, "version": m["version"], "enable_thinking": True}).status_code == 403
        response = admin.patch(path, json={**spec, "version": m["version"], "enable_thinking": True})
        assert response.is_success and response.json()["enable_thinking"] is True
        m = response.json()
        assert resolve(old) is None
        assert resolve(descriptor())["enable_thinking"] is True
        assert admin.patch(path, json={**spec, "version": m["version"], "kind": "asr"}).status_code == 422
        # Existing frontend clients omit this field, so their edits must preserve it.
        response = admin.patch(path, json={**spec, "version": m["version"]})
        assert response.is_success and response.json()["enable_thinking"] is True
        m = response.json()
        assert resolve(descriptor())["enable_thinking"] is True
        response = admin.patch(path, json={**spec, "version": m["version"], "enable_thinking": False})
        assert response.is_success and response.json()["enable_thinking"] is False
        m = response.json()
        assert resolve(descriptor())["enable_thinking"] is False
        response = admin.patch(path, json={**spec, "version": m["version"], "enable_thinking": None})
        assert response.is_success and response.json()["enable_thinking"] is None
        assert resolve(descriptor())["enable_thinking"] is None
        assert "enable_thinking" not in member.get("/api/me/apps/available-api-models").json()[0]
    finally:
        engine.dispose()
