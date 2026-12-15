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
