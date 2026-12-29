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


def test_runtime_probe_does_not_follow_redirects_or_expose_credentials():
    import asyncio
    from pydantic import ValidationError
    from app.config import InferenceMonitor
    from app.inference_runtime import probe
    token = "test-only-"+"x"*32
    settings = dict(service="cascade",profile="cascade_judge_9b",
                    endpoint="https://monitor.internal/v1/monitor/snapshot",token=token)
    monitor = InferenceMonitor(**settings)
    for changes in ({"endpoint":"http://monitor.internal/v1/monitor/snapshot"},
                    {"endpoint":"https://user:password@monitor.internal/v1/monitor/snapshot"},
                    {"endpoint":"https://monitor.internal/other"},
                    {"profile":"aura"},{"service":"aura"},{"token":"short"}):
        with pytest.raises(ValidationError):
            InferenceMonitor(**{**settings,**changes})
    seen = []
    async def handler(request):
        seen.append(str(request.url))
        assert request.headers["authorization"] == "Bearer "+token
        return httpx.Response(302,headers={"Location":"https://other.invalid/"})
    async def check():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler),follow_redirects=False,trust_env=False) as client:
            result = await probe("host-a",monitor,client)
            assert result.status == "unreachable"
            assert result.snapshot is None and token not in result.model_dump_json()
    asyncio.run(check())
    assert seen == [settings["endpoint"]]
