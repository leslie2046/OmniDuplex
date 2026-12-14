import httpx
import pytest

from app import inference


@pytest.mark.parametrize("status,expected", [(200, "healthy"), (302, "unknown"), (404, "unknown"), (503, "unknown")])
def test_probe_uses_fixed_health_endpoint(monkeypatch, status, expected):
    original = httpx.Client
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status, headers={"Location": "https://redirect.invalid/"})

    def client(**kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        assert kwargs["timeout"] == 2.0
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(inference.httpx, "Client", client)
    assert inference.probe_health("wss://inference.internal:8090/v1/realtime") == expected
    assert len(seen) == 1
    assert str(seen[0].url) == "https://inference.internal:8090/health"
    assert "authorization" not in seen[0].headers


def test_probe_network_failure(monkeypatch):
    original = httpx.Client

    def handler(request):
        raise httpx.ConnectError("offline", request=request)

    monkeypatch.setattr(inference.httpx, "Client",
                        lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    assert inference.probe_health("ws://inference.internal/v1/realtime") == "unreachable"
