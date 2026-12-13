"""OIDC code flow. Network calls only use discovery from the configured issuer."""
import secrets
import time
from urllib.parse import urlsplit

import httpx
import jwt
from authlib.integrations.httpx_client import OAuth2Client

from .config import Settings, trusted_url


class IdentityProvider:
    def __init__(self, config: Settings, transport=None):
        self.config = config
        self.transport = transport

    def metadata(self):
        issuer = self.config.oidc_issuer
        with httpx.Client(timeout=8, transport=self.transport) as client:
            response = client.get(issuer.rstrip("/") + "/.well-known/openid-configuration")
            response.raise_for_status()
            data = response.json()
        if data["issuer"] != issuer:
            raise ValueError("Wrong issuer")
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            trusted_url(data[key], self.config.allow_local_http)
            if urlsplit(issuer).scheme == "https" and urlsplit(data[key]).scheme != "https":
                raise ValueError("Unexpected insecure endpoint")
        return data

    def client(self, data):
        methods = data.get("token_endpoint_auth_methods_supported", ["client_secret_basic"])
        method = next((x for x in ("client_secret_basic", "client_secret_post") if x in methods), None)
        if not method:
            raise ValueError("Unsupported authentication method")
        return OAuth2Client(
            self.config.oidc_client_id,
            self.config.oidc_client_secret.get_secret_value(),
            redirect_uri=self.config.callback, scope="openid profile email",
            token_endpoint_auth_method=method, code_challenge_method="S256",
            transport=self.transport, timeout=8, follow_redirects=False,
        )

    def authorize(self, state, nonce, verifier):
        metadata = self.metadata()
        with self.client(metadata) as client:
            return client.create_authorization_url(
                metadata["authorization_endpoint"], state=state, nonce=nonce, code_verifier=verifier
            )[0]

    def exchange(self, code, nonce, verifier):
        metadata = self.metadata()
        with self.client(metadata) as client:
            tokens = client.fetch_token(metadata["token_endpoint"], grant_type="authorization_code",
                                        code=code, code_verifier=verifier)
        raw = tokens["id_token"]
        header = jwt.get_unverified_header(raw)
        alg = header["alg"]
        if alg not in ("RS256", "ES256") or alg not in metadata["id_token_signing_alg_values_supported"]:
            raise ValueError("Unsupported ID token algorithm")
        with httpx.Client(timeout=8, transport=self.transport) as http:
            response = http.get(metadata["jwks_uri"])
            response.raise_for_status()
            keys = jwt.PyJWKSet.from_dict(response.json()).keys
        candidates = [k for k in keys if k.public_key_use in (None, "sig")
                      and k.algorithm_name == alg and ("kid" not in header or k.key_id == header["kid"])]
        if len(candidates) != 1:
            raise ValueError("No unambiguous signing key")
        audience = self.config.oidc_client_id
        claims = jwt.decode(
            raw, candidates[0].key, algorithms=[alg], audience=audience,
            issuer=self.config.oidc_issuer,
            options={"require": ["iss", "sub", "aud", "exp", "iat", "nonce"]},
        )
        if claims["aud"] not in (audience, [audience]) or claims.get("azp", audience) != audience:
            raise ValueError("Unexpected audience")
        if not secrets.compare_digest(claims["nonce"], nonce) or claims["iat"] < time.time() - 600:
            raise ValueError("Expired or unrelated response")
        if not claims["sub"] or len(claims["sub"]) > 255 or not claims["sub"].isascii():
            raise ValueError("Invalid subject")
        return claims
