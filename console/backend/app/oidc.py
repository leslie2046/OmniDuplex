"""OIDC code flow. Network calls only use discovery from the configured issuer."""
import logging
import secrets
import time
from urllib.parse import urlsplit

import httpx
import jwt
from authlib.integrations.httpx_client import OAuth2Client

from .config import Settings, trusted_url

logger = logging.getLogger(__name__)


def preferred_username(value):
    """Display-only verified OIDC login name; never use it as an identity key."""
    if not isinstance(value, str) or not value or len(value) > 255:
        return None
    if value != value.strip() or not value.isprintable():
        return None
    return value


def username_from_claims(claims):
    # GitLab Self-Managed releases may advertise nickname instead of
    # preferred_username. Both are display-only, never authorization keys.
    return preferred_username(claims.get("preferred_username")) or preferred_username(claims.get("nickname"))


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

    def userinfo_profile(self, metadata, tokens, subject):
        """Read optional profile claims only for the already verified OIDC subject.

        Never send the bearer token across origins or redirects. Diagnostic
        messages contain only fixed reason codes / HTTP status, not PII,
        tokens, response bodies, or endpoint URLs.
        """
        endpoint = metadata.get("userinfo_endpoint")
        token = tokens.get("access_token")
        if not isinstance(endpoint, str) or not isinstance(token, str) or not token:
            logger.warning("OIDC UserInfo unavailable: missing_endpoint_or_token")
            return {}
        if len(token) > 16384 or not token.isascii() or not token.isprintable() or any(c.isspace() for c in token):
            logger.warning("OIDC UserInfo unavailable: invalid_token_format")
            return {}
        try:
            trusted_url(endpoint, self.config.allow_local_http)
            def origin(url):
                parsed = urlsplit(url)
                return parsed.scheme, parsed.hostname, parsed.port or (443 if parsed.scheme == "https" else 80)
            if origin(endpoint) != origin(self.config.oidc_issuer):
                logger.warning("OIDC UserInfo unavailable: issuer_origin_mismatch")
                return {}
            with httpx.Client(timeout=8, transport=self.transport, follow_redirects=False) as http:
                response = http.get(endpoint, headers={"Authorization": "Bearer " + token, "Accept": "application/json"})
                response.raise_for_status()
                data = response.json()
            if not isinstance(data, dict):
                logger.warning("OIDC UserInfo unavailable: invalid_response")
                return {}
            if data.get("sub") != subject:
                logger.warning("OIDC UserInfo unavailable: subject_mismatch")
                return {}
            result = {}
            username = username_from_claims(data)
            if username is not None:
                result["preferred_username"] = username
            name = data.get("name")
            if isinstance(name, str) and name.strip() and name.isprintable():
                result["name"] = name[:255]
            return result
        except httpx.HTTPStatusError as exc:
            logger.warning("OIDC UserInfo unavailable: http_status=%s", exc.response.status_code)
        except httpx.HTTPError:
            logger.warning("OIDC UserInfo unavailable: transport_error")
        except (TypeError, ValueError):
            logger.warning("OIDC UserInfo unavailable: invalid_endpoint_or_response")
        return {}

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
        username = username_from_claims(claims)
        name = claims.get("name")
        missing_name = not isinstance(name, str) or not name.strip()
        if username is None or missing_name:
            profile = self.userinfo_profile(metadata, tokens, claims["sub"])
            username = username or profile.get("preferred_username")
            if missing_name and "name" in profile:
                claims["name"] = profile["name"]
        if username is None:
            logger.warning("OIDC username unavailable: no_valid_preferred_username_or_nickname")
        claims["preferred_username"] = username
        return claims
