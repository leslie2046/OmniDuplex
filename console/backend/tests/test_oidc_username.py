"""Optional OIDC username enrichment does not alter the verified identity."""
import httpx
import pytest

from app.config import Settings
from app.oidc import IdentityProvider, preferred_username, username_from_claims


def config():
    return Settings(_env_file=None, database_url="postgresql+psycopg://test:test@127.0.0.1/test",
                    origin="https://console.test", oidc_issuer="https://gitlab.test:8443",
                    oidc_client_id="test", oidc_client_secret="fixture-only")


@pytest.mark.parametrize("value", [None, "", " ", " leading", "trailing ", "a\nb", "a\x00b",
                                  "a"*256, {"name": "demo"}, 1])
def test_invalid_username(value):
    assert preferred_username(value) is None


@pytest.mark.parametrize("value", ["demo.user-1", "用户名"])
def test_valid_username(value):
    assert preferred_username(value) == value


@pytest.mark.parametrize("endpoint", ["https://other.test/oauth/userinfo",
                                     "https://gitlab.test/oauth/userinfo",
                                     "http://gitlab.test:8443/oauth/userinfo",
                                     "https://user@gitlab.test:8443/oauth/userinfo",
                                     "https://gitlab.test:8443/oauth/userinfo#fragment",
                                     None])
def test_untrusted_userinfo_never_receives_bearer(endpoint):
    def no_request(request):
        raise AssertionError("Bearer must not leave configured issuer origin")
    provider = IdentityProvider(config(), transport=httpx.MockTransport(no_request))
    assert provider.userinfo_profile({"userinfo_endpoint": endpoint}, {"access_token": "fixture"}, "owner") == {}


@pytest.mark.parametrize(("status", "body", "expected"), [
    (200, {"sub": "owner", "preferred_username": "demo_user"}, "demo_user"),
    (200, {"sub": "owner", "nickname": "legacy_gitlab"}, "legacy_gitlab"),
    (200, {"sub": "owner", "preferred_username": "modern", "nickname": "legacy"}, "modern"),
    (200, {"sub": "owner", "preferred_username": " ", "nickname": "legacy"}, "legacy"),
    (200, {"sub": "other", "nickname": "not_owner"}, None),
    (200, {"nickname": "missing_sub"}, None),
    (200, {"sub": "other", "preferred_username": "other_user"}, None),
    (200, {"preferred_username": "missing_sub"}, None),
    (200, {"sub": "owner", "name": "Full Name", "email": "name@example.org"}, None),
    (200, ["unexpected"], None),
    (302, {}, None),
    (403, {}, None),
    (500, {}, None),
])
def test_userinfo_is_optional_and_subject_bound(status, body, expected):
    requests = []
    def handle(request):
        requests.append(request)
        assert request.headers["authorization"] == "Bearer fixture"
        return httpx.Response(status, json=body, headers={"location": "https://other.test/"})
    provider = IdentityProvider(config(), transport=httpx.MockTransport(handle))
    assert provider.userinfo_profile(
        {"userinfo_endpoint": "https://gitlab.test:8443/oauth/userinfo"},
        {"access_token": "fixture"}, "owner").get("preferred_username") == expected
    assert len(requests) == 1


@pytest.mark.parametrize(("claims", "expected"), [
    ({"nickname": "legacy_gitlab"}, "legacy_gitlab"),
    ({"preferred_username": "modern", "nickname": "legacy"}, "modern"),
    ({"preferred_username": " ", "nickname": "legacy"}, "legacy"),
    ({"nickname": "invalid\nname"}, None),
    ({"name": "Full Name", "email": "name@example.org", "sub": "123"}, None),
])
def test_username_claim_precedence(claims, expected):
    assert username_from_claims(claims) == expected


def test_userinfo_profile_only_enriches_allowed_fields():
    def handle(request):
        return httpx.Response(200, json={"sub": "owner", "nickname": "legacy_gitlab",
            "name": "Display Name", "email": "ignored@example.org", "role": "admin"})
    provider = IdentityProvider(config(), transport=httpx.MockTransport(handle))
    assert provider.userinfo_profile(
        {"userinfo_endpoint": "https://gitlab.test:8443/oauth/userinfo"},
        {"access_token": "fixture"}, "owner") == {
            "preferred_username": "legacy_gitlab", "name": "Display Name"}


def test_userinfo_diagnostics_do_not_log_secrets(caplog):
    def handle(request):
        return httpx.Response(403, json={"detail": "private-response"})
    provider = IdentityProvider(config(), transport=httpx.MockTransport(handle))
    assert provider.userinfo_profile(
        {"userinfo_endpoint": "https://gitlab.test:8443/oauth/userinfo"},
        {"access_token": "private-token"}, "owner") == {}
    assert "http_status=403" in caplog.text
    assert "private-token" not in caplog.text
    assert "private-response" not in caplog.text
