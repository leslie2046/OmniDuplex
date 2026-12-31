"""Signed proof of a successfully resolved route, not a credential or authorization cache."""
import base64
import hashlib
import hmac
import json
import re
from functools import lru_cache
from pathlib import Path
from time import time
from types import SimpleNamespace

from .api_binding import monitor_rows, validation_digest
from .provider_credentials import key_fingerprint
from omniduplex_native.api_resolver_cache_policy import cache_ttl_from_env, MAX_TTL_SECONDS

CACHE_HEADER = "X-OD-Resolver-Cache"
PROOF_HEADER = "X-OD-Resolver-Proof"
VALIDATED_HEADER = "X-OD-Resolver-Validated"
_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,2048}\.[0-9a-f]{64}")


def _canonical(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _request_digest(kind, descriptor, compact, voice):
    return hashlib.sha256(_canonical([kind, descriptor, compact, voice])).hexdigest()


def _signature(cfg, raw):
    context = _canonical([cfg.oidc_issuer, cfg.cascade_managed_upstream])
    return hmac.new(cfg.cascade_route_secret.get_secret_value().encode(),
                    b"omniduplex-private-resolver-cache-v1\0" + context + b"\0" + raw,
                    hashlib.sha256).hexdigest()


@lru_cache(maxsize=1)
def policy_revision():
    """Content-bound deployment policy; identical replicas accept the proof.

    Changes to shipped resolver code or model declarations force a full
    resolution. If a packaging layout cannot establish the revision, do
    not issue cache proofs. No environment data or key directory is read.
    """
    from omniduplex_native import api_tts_profile, asr_model_profiles
    app = Path(__file__).resolve().parent
    native = Path(api_tts_profile.__file__).resolve().parent
    try:
        files = [("app/"+p.name, p) for p in app.glob("*.py")]
        files += [("providers/"+str(p.relative_to(app/"providers")), p)
                  for p in (app/"providers").rglob("*.yaml")]
        files += [("native/"+name, native/name) for name in
                  ("api_tts.py", "api_tts_profile.py", "tts_providers.yaml", "tts_route_parameters.py",
                   "asr_model_profiles.py", "qianwen_api.py", "api_resolver_cache_policy.py")]
        declarations = asr_model_profiles.model_root()
        files += [("declarations/"+str(p.relative_to(declarations)),p)
                  for p in declarations.rglob("*.yaml")]
        digest = hashlib.sha256()
        for label, path in sorted(files):
            digest.update(label.encode()+b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
        return digest.hexdigest()
    except (OSError, ValueError, RuntimeError):
        return None


def issue(cfg, kind, descriptor, compact, voice, binding, evidence, *, ttl=None):
    ttl = cache_ttl_from_env() if ttl is None else ttl
    policy = policy_revision()
    if policy is None or not ttl:
        return None
    issued = int(time())
    claims = {"v": 1, "policy": policy, "kind": kind, "request": _request_digest(kind, descriptor, compact, voice),
              "id": binding.id, "pid": binding.provider_id, "mv": binding.model_version,
              "pv": binding.provider_version, "meta": evidence.metadata_digest.hex(),
              "key": evidence.key_digest.hex() if evidence.key_digest is not None else None,
              "iat": issued, "exp": issued + ttl}
    raw = base64.urlsafe_b64encode(_canonical(claims)).rstrip(b"=")
    return raw.decode() + "." + _signature(cfg, raw)


def validate(db, cfg, kind, descriptor, compact, voice, proof, *, ttl=None):
    """Return hit/refresh/denied. Every hit uses a new authoritative scalar read.

    The signature binds the exact previously validated request and issuer,
    route versions, credential/key-file state and deployment. The proof is
    useless without the cache's private resolved configuration.
    """
    ttl = cache_ttl_from_env() if ttl is None else ttl
    try:
        if not isinstance(proof, str) or not _PATTERN.fullmatch(proof):
            return "denied"
        encoded, signature = proof.split(".")
        raw = encoded.encode()
        if not hmac.compare_digest(_signature(cfg, raw), signature):
            return "denied"
        claims = json.loads(base64.urlsafe_b64decode(raw + b"=" * (-len(raw) % 4)))
        fields = {"v","policy","kind","request","id","pid","mv","pv","meta","key","exp"}
        if (set(claims) not in (fields, fields | {"iat"})
                or claims["v"] != 1 or claims["kind"] != kind
                or not re.fullmatch(r"[0-9a-f]{64}", claims["policy"])
                or claims["request"] != _request_digest(kind, descriptor, compact, voice)
                or not all(isinstance(claims[x], str) and 1 <= len(claims[x]) <= 36 for x in ("id","pid"))
                or not all(type(claims[x]) is int for x in ("mv","pv","exp"))
                or not re.fullmatch(r"[0-9a-f]{64}", claims["meta"])
                or (claims["key"] is not None and not re.fullmatch(r"[0-9a-f]{64}", claims["key"]))):
            return "denied"
    except (ValueError, TypeError, KeyError, RecursionError, UnicodeError):
        return "denied"
    # Old 60s proofs have no signed issuance time; never extend one. A
    # changed Console TTL also requires a fresh full resolution, so a replica
    # with a shorter policy cannot approve a longer outstanding lease.
    issued = claims.get("iat")
    now = int(time())
    if (not ttl or type(issued) is not int or issued > now
            or not 0 < claims["exp"] - issued <= MAX_TTL_SECONDS
            or claims["exp"] - issued != ttl or claims["exp"] <= now
            or claims["policy"] != policy_revision()):
        return "refresh"
    binding = SimpleNamespace(id=claims["id"], provider_id=claims["pid"],
                              provider_version=claims["pv"], model_version=claims["mv"])
    rows = monitor_rows(db, cfg, binding, kind)
    if rows is None:
        return "denied"
    m, p = rows
    if validation_digest(m, p).hex() != claims["meta"] or p.connection_ref is not None:
        return "refresh"
    # Verify key bytes and permissions afresh; no RSA decrypt on unchanged
    # bytes. Missing key/changed bytes must use the complete resolver.
    ciphertext = m.credential_ciphertext or p.credential_ciphertext
    if ciphertext:
        current = key_fingerprint(cfg.provider_key_dir, p.issuer)
        if current is None or claims["key"] != current.hex():
            return "refresh"
    elif claims["key"] is not None:
        return "refresh"
    return "hit"
