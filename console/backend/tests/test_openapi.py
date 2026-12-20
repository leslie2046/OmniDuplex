"""The generated HTTP contract must be concrete and independent of deployment."""
import json

from sqlalchemy.engine import Engine

from app.export_openapi import schema


def test_offline_http_contract(monkeypatch):
    monkeypatch.setenv("OD_DATABASE_URL", "not-a-valid-database")
    monkeypatch.setenv("OD_ORIGIN", "not-a-valid-origin")
    monkeypatch.setenv("OD_OIDC_CLIENT_SECRET", "never-include-this-in-openapi")
    def no_connection(*args, **kwargs):
        raise AssertionError("OpenAPI export must not connect to a database")
    monkeypatch.setattr(Engine, "connect", no_connection)
    document = schema()
    assert document == schema()
    serialized = json.dumps(document)
    assert "never-include-this-in-openapi" not in serialized
    assert "schema-export" not in serialized
    assert "issuer.invalid" not in serialized
    paths = document["paths"]
    voice_preview = "/api/admin/providers/{provider_id}/models/{model_id}/voices/preview"
    for path, operations in paths.items():
        for method, operation in operations.items():
            if method not in {"get", "post", "patch", "delete", "put"}:
                continue
            for code, response in operation["responses"].items():
                if code in {"200", "201"} and path.startswith(("/api/", "/auth/local/")):
                    media = "audio/wav" if path == voice_preview else "application/json"
                    assert response["content"][media]["schema"], (path, method, code)
                if code in {"204", "303"}:
                    assert not response.get("content"), (path, method, code)
    for path in ("/auth/login", "/auth/callback"):
        assert "303" in paths[path]["get"]["responses"]
    login = paths["/auth/local/login"]["post"]["requestBody"]
    assert login["required"]
    body = login["content"]["application/json"]["schema"]
    assert set(body["required"]) == {"username", "password"}
    assert body["additionalProperties"] is False
    assert body["properties"]["password"]["writeOnly"] is True
    models = document["components"]["schemas"]
    assert "provider_model_id" in models["AppView"]["properties"]
    assert "asr_model_id" in models["AppInput"]["properties"]
    assert "asr_model_id" in models["AppView"]["properties"]
    assert "/api/me/apps/available-api-asr-models" in paths
    assert "/internal/omniduplex/api-asr/resolve" not in paths
    assert "/api/me/apps/available-api-tts-models" in paths
    assert "/internal/omniduplex/api-tts/resolve" not in paths
    assert paths[voice_preview]["post"]["responses"]["200"]["content"]["audio/wav"]["schema"] == {
        "type": "string", "format": "binary",
    }
    assert "auth_source" in models["Profile"]["properties"]
    assert "username" in models["Profile"]["properties"]
    assert "username" not in models["Profile"]["required"]
    assert "mcp_trace_enabled" in models["TracePage"]["properties"]
    assert "browser_packet_to_playback_ms" in models["ResponseTrace"]["properties"]
    assert "trace_detail" in models["ResponseTrace"]["properties"]
    assert "LocalTraceDetail" in models
    assert any(p["name"] == "response_ref" for p in paths["/api/me/sessions/{session_id}/mcp-calls"]["get"]["parameters"])
    assert "/api/admin/mcp/{sid}/tools/{tid}/inspect" in paths
    assert "connection_ref" not in models["ServerInput"]["properties"]
    assert "owner_id" in models["ServerInput"]["properties"]
    assert "api_key" in models["ModelInput"]["properties"]
    assert "api_key" not in models["ModelView"]["properties"]
    assert "credential_source" in models["ModelView"]["properties"]
    assert "enable_thinking" in models["ModelInput"]["properties"]
    assert "enable_thinking" in models["ModelView"]["properties"]
    probe = paths["/api/admin/providers/{provider_id}/models/{model_id}/probes"]
    assert {"get", "post"} <= probe.keys()
    assert set(models["ProviderProbeRequest"]["properties"]) == {"id", "mode", "confirm", "audio_pcm16", "expected_text"}
    assert set(models["ProviderProbeRequest"]["properties"]["mode"]["enum"]) == {"text", "function", "tool_loop", "thinking", "asr"}
    assert "api_key" not in models["ProviderProbeView"]["properties"]
    assert "app_count" in models["ProviderView"]["properties"]
    assert "/api/admin/providers/{provider_id}/usage" in paths
    assert "/api/admin/providers/{provider_id}/models/{model_id}/apps" in paths
    assert "/api/admin/providers/referenced-apps/{app_id}" in paths
    assert set(models["ProviderAppReference"]["properties"]) == {"id", "name", "model", "enabled"}
    assert set(models["ReferencedAppDetail"]["properties"]) == {
        "id", "name", "model", "enabled", "version", "llm_model", "asr_model", "tts_model",
    }
    assert "tts_model" not in models["ReferencedAppDetail"]["required"]
    assert "/api/admin/providers/{provider_id}/asr-usage" in paths
    assert "/api/me/sessions/{session_id}/asr-calls" in paths
    assert {"audio_pcm16", "expected_text"}.isdisjoint(models["ProviderProbeView"]["properties"])
    assert set(models["ProviderProbeRequest"]["required"]) == {"id", "mode", "confirm"}
    assert "response_trace_observed" in models["AsrCallTrace"]["properties"]
    assert "/api/admin/providers/{provider_id}/balance" in paths
    assert "missing_usage_requests" in models["ProviderUsageView"]["properties"]
    assert "api_key" not in models["ProviderBalanceView"]["properties"]
    assert "mcp_tool_count" in models["AppView"]["properties"]
    assert "app_count" in models["ToolView"]["properties"]
    assert {"description", "schema_json"} <= models["ToolView"]["properties"].keys()
    assert {"icon_data", "discovered_at", "endpoint_preview", "authorization_preview"} <= models["ServerView"]["properties"].keys()
    assert "api_key_preview" in models["ProviderView"]["properties"]
    assert "/api/admin/inference/runtime" in paths
    assert {"api_llm_worker", "api_asr_worker", "api_tts_worker"} <= models["Snapshot"]["properties"].keys()
    assert "asr-api" in models["RestartRequest"]["properties"]["service"]["enum"]
    assert "asr-api" in models["LogRequest"]["properties"]["service"]["enum"]
    assert "asr-api" not in models["RollingRequest"]["properties"]["stage"]["enum"]
    assert "/api/admin/inference/gpu-history" in paths
    assert "device_ref" in models["GPU"]["properties"]
    assert "GpuHistory" in models
    assert "/api/me/sessions/{session_id}/mcp-calls" in paths
    assert "/v1/realtime" not in paths  # WebSocket events are a separate contract.
