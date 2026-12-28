"""Dify-style hybrid encryption, with issuer private keys outside PostgreSQL.

Database values are authenticated ciphertext, never a reversible base64-only
encoding. A missing private key cannot be silently replaced for existing data.
"""
import base64
from collections import OrderedDict
import hashlib
import os
from pathlib import Path
import tempfile
import stat
from threading import RLock

from cryptography.exceptions import UnsupportedAlgorithm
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


def _publish_key(path):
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


def _key(directory, issuer, *, create=False, observe_key=None):
    path = _path(directory, issuer)
    try:
        if create and not path.exists():
            _publish_key(path)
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


def _encrypt_public(public, issuer, provider_id, secret):
    aes_key = AESGCM.generate_key(bit_length=256)
    nonce = os.urandom(NONCE_BYTES)
    wrapped = public.encrypt(aes_key, _padding())
    payload = AESGCM(aes_key).encrypt(nonce, secret.encode(), _aad(issuer, provider_id))
    return PREFIX + base64.b64encode(wrapped + nonce + payload).decode("ascii")


def encrypt(directory, issuer, provider_id, secret, *, create=False):
    private = _key(directory, issuer, create=create)
    return _encrypt_public(private.public_key(), issuer, provider_id, secret)


# Stage IO is a write-heavy path. Keep only the derived public key and digest
# of the exact *validated* PEM in a small process-local cache. The provider
# credential and read/decrypt paths do not use it.
_STAGE_PUBLIC_LIMIT = 64
_STAGE_PUBLIC = OrderedDict()
_STAGE_PUBLIC_LOCK = RLock()


def _file_version(info):
    if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise ValueError("Unsafe key file")
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
            info.st_mtime_ns, info.st_ctime_ns)


def _read_stage_key(path):
    # Validate the opened object itself, not merely a check of the path
    # before opening it. Do not follow a final-component symlink or block on
    # a special file. Reject replacement or modification during the read.
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        version = _file_version(os.fstat(stream.fileno()))
        raw = stream.read()
        if version != _file_version(os.fstat(stream.fileno())):
            raise ValueError("Key changed")
    if version != _file_version(path.lstat()):
        raise ValueError("Key changed")
    return raw, version


def encrypt_stage_io(directory, issuer, provider_id, secret, *, create=False):
    """Encrypt Stage IO using the current safe PEM, never a cached private key.

    Even on a hit, open/read/validate/hash the file again. Serialize cache
    reads/fills so concurrent threads cannot publish stale entries. Recheck
    the path version after encryption; a concurrent file change during this
    operation fails closed rather than returning ciphertext for an old key.
    External rotation still requires existing storage/rotation coordination.
    """
    path = Path(os.path.abspath(_path(directory, issuer)))
    with _STAGE_PUBLIC_LOCK:
        try:
            if create and not os.path.lexists(path):
                _publish_key(path)
            raw, version = _read_stage_key(path)
            fingerprint = hashlib.sha256(raw).digest()
            cached = _STAGE_PUBLIC.get(path)
            if cached is None or cached[0] != fingerprint:
                # Full OpenSSL private key validation on a miss only.
                # Neither the private object nor its raw bytes enters cache.
                private = serialization.load_pem_private_key(raw, password=None)
                if not isinstance(private, rsa.RSAPrivateKey) or private.key_size != 2048:
                    raise ValueError("Invalid private key")
                public = private.public_key()
                del private
            else:
                public = cached[1]
            del raw
            result = _encrypt_public(public, issuer, provider_id, secret)
            if version != _file_version(path.lstat()):
                raise ValueError("Key changed")
            _STAGE_PUBLIC[path] = (fingerprint, public)
            _STAGE_PUBLIC.move_to_end(path)
            while len(_STAGE_PUBLIC) > _STAGE_PUBLIC_LIMIT:
                _STAGE_PUBLIC.popitem(last=False)
            return result
        except (OSError, ValueError, TypeError, UnsupportedAlgorithm):
            _STAGE_PUBLIC.pop(path, None)
            raise CredentialError("Provider credential key unavailable") from None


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
