"""Fresh file authorization and bounded public-only Stage IO key reuse."""
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import json
import os
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app import provider_credentials as keys, stage_io


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch):
    monkeypatch.setattr(keys, "_STAGE_PUBLIC", OrderedDict())


def test_real_stage_persist_and_read_reuses_only_public_key(tmp_path, monkeypatch):
    cfg = SimpleNamespace(provider_key_dir=str(tmp_path))

    class Database:
        def __init__(self):
            self.rows = []
            self.scalars = iter((0, 0, None))
            self.lookups = iter((SimpleNamespace(issuer="issuer", trace_enabled=True), None, None))

        def execute(self, stmt, params=None):
            if hasattr(stmt, "is_insert") and stmt.is_insert:
                self.rows.append(SimpleNamespace(**stmt.compile().params))
            elif hasattr(stmt, "is_select") and stmt.is_select:
                value = next(self.lookups)
                return SimpleNamespace(one_or_none=lambda: value)

        def scalar(self, stmt):
            return next(self.scalars)

    original = keys.serialization.load_pem_private_key
    parsed = []

    def parse(*args, **kwargs):
        parsed.append(True)
        return original(*args, **kwargs)

    monkeypatch.setattr(keys.serialization, "load_pem_private_key", parse)
    db = Database()
    engine = SimpleNamespace(begin=lambda: nullcontext(db))
    body = {"status": "recorded", "fields": [{"label": "输出", "value": "fixture"}]}
    raw = json.dumps(body)
    stage_io.persist(engine, cfg, "session", [
        ("a"*64, "2", body, raw), ("b"*64, "5", body, raw)])
    assert len(db.rows) == 2
    assert len(parsed) == 1
    assert len(keys._STAGE_PUBLIC) == 1
    digest, public = next(iter(keys._STAGE_PUBLIC.values()))
    assert isinstance(digest, bytes) and len(digest) == 32
    assert isinstance(public, rsa.RSAPublicKey)
    for row in db.rows:
        assert row.ciphertext.startswith("v1:")
        assert "fixture" not in row.ciphertext
        assert stage_io.read(cfg, "issuer", row) == body
    # Decryption still validates and loads the private key every time.
    assert len(parsed) == 3
    assert db.rows[0].ciphertext != db.rows[1].ciphertext


def test_rotate_fail_closed_and_legacy_compatibility(tmp_path):
    path = keys._path(tmp_path, "issuer")
    previous = keys.encrypt_stage_io(tmp_path, "issuer", "row", "old", create=True)
    assert keys.decrypt(tmp_path, "issuer", "row", previous) == "old"
    with pytest.raises(keys.CredentialError):
        keys.decrypt(tmp_path, "issuer", "other-row", previous)
    path.chmod(0o644)
    with pytest.raises(keys.CredentialError):
        keys.encrypt_stage_io(tmp_path, "issuer", "row", "reject")
    assert not keys._STAGE_PUBLIC
    path.chmod(0o600)
    old = path.read_bytes()
    other = tmp_path / "replacement"
    keys._publish_key(other)
    os.replace(other, path)
    new = keys.encrypt_stage_io(tmp_path, "issuer", "row", "new")
    assert keys.decrypt(tmp_path, "issuer", "row", new) == "new"
    with pytest.raises(keys.CredentialError):
        keys.decrypt(tmp_path, "issuer", "row", previous)
    path.write_bytes(old)
    assert keys.decrypt(tmp_path, "issuer", "row", previous) == "old"
    new_again = keys.encrypt_stage_io(tmp_path, "issuer", "row", "back")
    assert keys.decrypt(tmp_path, "issuer", "row", new_again) == "back"
    path.unlink()
    with pytest.raises(keys.CredentialError):
        keys.encrypt_stage_io(tmp_path, "issuer", "row", "reject")
    assert not path.exists()
    assert not keys._STAGE_PUBLIC


def test_replacement_during_encryption_is_rejected(tmp_path, monkeypatch):
    path = keys._path(tmp_path, "issuer")
    keys.encrypt_stage_io(tmp_path, "issuer", "one", "value", create=True)
    replacement = tmp_path / "replacement"
    keys._publish_key(replacement)
    original = keys._encrypt_public

    def replace_during(*args):
        result = original(*args)
        os.replace(replacement, path)
        return result

    monkeypatch.setattr(keys, "_encrypt_public", replace_during)
    with pytest.raises(keys.CredentialError):
        keys.encrypt_stage_io(tmp_path, "issuer", "two", "value")
    assert not keys._STAGE_PUBLIC
    monkeypatch.setattr(keys, "_encrypt_public", original)
    value = keys.encrypt_stage_io(tmp_path, "issuer", "two", "value")
    assert keys.decrypt(tmp_path, "issuer", "two", value) == "value"


def test_invalid_pem_symlink_fifo_are_never_cache_hits(tmp_path):
    path = keys._path(tmp_path, "issuer")
    keys.encrypt_stage_io(tmp_path, "issuer", "row", "value", create=True)
    path.write_bytes(b"not a private key")
    with pytest.raises(keys.CredentialError):
        keys.encrypt_stage_io(tmp_path, "issuer", "row", "value")
    assert not keys._STAGE_PUBLIC
    path.unlink()
    target = tmp_path / "target"
    keys._publish_key(target)
    path.symlink_to(target)
    with pytest.raises(keys.CredentialError):
        keys.encrypt_stage_io(tmp_path, "issuer", "row", "value", create=True)
    path.unlink()
    os.mkfifo(path, 0o600)
    with pytest.raises(keys.CredentialError):
        keys.encrypt_stage_io(tmp_path, "issuer", "row", "value")
    assert not keys._STAGE_PUBLIC


def test_concurrent_per_directory_and_issuer_bounded_lru(tmp_path, monkeypatch):
    monkeypatch.setattr(keys, "_STAGE_PUBLIC_LIMIT", 2)
    paths = [(tmp_path / "a", "issuer"), (tmp_path / "b", "issuer"), (tmp_path / "a", "other-issuer")]
    with ThreadPoolExecutor(max_workers=8) as pool:
        jobs = [(directory, issuer, str(i), pool.submit(
            keys.encrypt_stage_io, directory, issuer, str(i), str(i), create=True))
            for i in range(15) for directory, issuer in [paths[i % len(paths)]]]
        results = [(directory, issuer, identity, job.result()) for directory, issuer, identity, job in jobs]
    assert len(keys._STAGE_PUBLIC) == 2
    for directory, issuer, identity, ciphertext in results:
        assert keys.decrypt(directory, issuer, identity, ciphertext) == identity
        other_dir, other_issuer = next(item for item in paths if item != (directory, issuer))
        with pytest.raises(keys.CredentialError):
            keys.decrypt(other_dir, other_issuer, identity, ciphertext)
