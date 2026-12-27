"""Dify-style hybrid encryption, with issuer private keys outside PostgreSQL.

Database values are authenticated ciphertext, never a reversible base64-only
encoding. A missing private key cannot be silently replaced for existing data.
"""
import base64
import hashlib
import os
from pathlib import Path
import tempfile

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "v1:"
NONCE_BYTES = 12


class CredentialError(Exception):
    """Do not attach secret data to errors."""


def _path(directory, issuer):
    return Path(directory) / (hashlib.sha256(issuer.encode()).hexdigest() + ".pem")


def _read_key_bytes(path):
    if path.stat().st_mode & 0o077:
        raise ValueError("Unsafe key file permissions")
    return path.read_bytes()


def key_fingerprint(directory, issuer):
    """Fresh equality proof for the exact key bytes validated at admission.

    Never returns key material. Missing, unreadable or unsafe files cannot
    satisfy the lightweight path and must be checked by the normal resolver.
    """
    try:
        return hashlib.sha256(_read_key_bytes(_path(directory, issuer))).digest()
    except (OSError, ValueError, TypeError):
        return None


def _key(directory, issuer, *, create=False, observe_key=None):
    path = _path(directory, issuer)
    try:
        if create and not path.exists():
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            raw = private.private_bytes(serialization.Encoding.PEM,
                                        serialization.PrivateFormat.PKCS8,
                                        serialization.NoEncryption())
            # Publish a fully written private key without overwriting a winner
            # if another API process has already initialized this issuer.
            with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
                temporary = Path(tmp.name)
                try:
                    os.fchmod(tmp.fileno(), 0o600)
                    tmp.write(raw)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                    try:
                        os.link(temporary, path)
                    except FileExistsError:
                        pass
                finally:
                    temporary.unlink(missing_ok=True)
        raw = _read_key_bytes(path)
        private = serialization.load_pem_private_key(raw, password=None)
        if not isinstance(private, rsa.RSAPrivateKey) or private.key_size != 2048:
            raise ValueError("Invalid private key")
        if observe_key is not None:
            observe_key(hashlib.sha256(raw).digest())
        return private
    except (OSError, ValueError, TypeError):
        raise CredentialError("Provider credential key unavailable") from None


def _padding():
    return padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None)


def _aad(issuer, provider_id):
    return ("omniduplex-provider-v1\0" + issuer + "\0" + provider_id).encode()


def encrypt(directory, issuer, provider_id, secret, *, create=False):
    private = _key(directory, issuer, create=create)
    aes_key = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(NONCE_BYTES)
    wrapped = private.public_key().encrypt(aes_key, _padding())
    payload = AESGCM(aes_key).encrypt(nonce, secret.encode(), _aad(issuer, provider_id))
    return PREFIX + base64.b64encode(wrapped + nonce + payload).decode("ascii")


def decrypt(directory, issuer, provider_id, ciphertext, *, observe_key=None):
    if not ciphertext:
        return ""
    try:
        if not ciphertext.startswith(PREFIX):
            raise ValueError
        private = _key(directory, issuer, observe_key=observe_key)
        data = base64.b64decode(ciphertext[len(PREFIX):], validate=True)
        offset = private.key_size // 8
        if len(data) < offset + NONCE_BYTES + 16:
            raise ValueError
        aes_key = private.decrypt(data[:offset], _padding())
        nonce = data[offset:offset + NONCE_BYTES]
        return AESGCM(aes_key).decrypt(nonce, data[offset + NONCE_BYTES:],
                                     _aad(issuer, provider_id)).decode()
    except Exception:
        raise CredentialError("Provider credential unavailable") from None



def model_identity(provider_id, model_id):
    """A model ciphertext cannot be replayed as a provider or sibling key."""
    return "model:" + provider_id + ":" + model_id


def existing_credentials(db, issuer):
    """All encrypted credential families share the issuer private key.

    Call under the access transaction lock before initializing a key. Never
    replace a missing private key while any ciphertext still references it.
    """
    from sqlalchemy import select, func
    from .models import McpServer, ModelProvider, ProviderModel, ManagedAlertWebhook

    return (
        db.scalar(select(func.count()).select_from(ModelProvider).where(
            ModelProvider.issuer == issuer, ModelProvider.credential_ciphertext.is_not(None)))
        + db.scalar(select(func.count()).select_from(ModelProvider).where(
            ModelProvider.issuer == issuer, ModelProvider.voice_catalog_ciphertext.is_not(None)))
        + db.scalar(select(func.count()).select_from(ProviderModel).join(
            ModelProvider, ModelProvider.id == ProviderModel.provider_id).where(
            ModelProvider.issuer == issuer, ProviderModel.credential_ciphertext.is_not(None)))
        + db.scalar(select(func.count()).select_from(ManagedAlertWebhook).where(
            ManagedAlertWebhook.issuer_ref == hashlib.sha256(issuer.encode()).hexdigest()))
        + db.scalar(select(func.count()).select_from(McpServer).where(
            McpServer.issuer == issuer, McpServer.connection_ciphertext.is_not(None)))
    )
