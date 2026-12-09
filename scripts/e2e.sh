#!/bin/sh
# Independent MiniCPM-o 4.5 deployment. Never stop/recreate AURA automatically.
set -eu
cd "$(dirname "$0")/.."
if [ ! -f .env.e2e ]; then
  echo "Missing .env.e2e. Run: cp .env.e2e.example .env.e2e" >&2
  exit 2
fi

e2e() { docker compose --env-file .env.e2e -p omniduplex-e2e -f docker-compose.e2e.yml "$@"; }

check_aura() {
  # Safe default: do not compete for GPU memory with a running AURA service.
  # Override ONLY when the deployments use separate GPUs and have enough VRAM.
  if [ "${E2E_ALLOW_CONCURRENT:-0}" = "1" ]; then
    return
  fi
  running="$(docker ps -q \
    --filter label=com.docker.compose.project=omniduplex-v2 \
    --filter label=com.docker.compose.service=aura)"
  if [ -n "$running" ]; then
    echo "AURA is running. No changes were made." >&2
    echo "Use a different GPU and run E2E_ALLOW_CONCURRENT=1 sh scripts/e2e.sh start" >&2
    echo "or stop AURA manually if you intentionally share one GPU." >&2
    exit 1
  fi
}

case "${1:-help}" in
  prepare)
    docker network inspect omniduplex-e2e-shared >/dev/null 2>&1 || docker network create omniduplex-e2e-shared >/dev/null
    e2e config --quiet
    e2e pull minicpm
    # Download into the shared persistent cache before offline serving.
    e2e run --rm --no-deps -T -e HF_HUB_OFFLINE=0 --entrypoint python minicpm - <<'PY'
from huggingface_hub import snapshot_download
print(snapshot_download(repo_id="openbmb/MiniCPM-o-4_5"), flush=True)
PY
    ;;
  start)
    e2e config --quiet
    check_aura
    docker network inspect omniduplex-e2e-shared >/dev/null 2>&1 || docker network create omniduplex-e2e-shared >/dev/null
    # prepare is explicit; no surprise image pull, model download or AURA restart.
    e2e up -d --no-deps --no-build --pull never minicpm
    e2e ps
    ;;
  webui-connect)
    docker network inspect omniduplex-e2e-shared >/dev/null 2>&1 || docker network create omniduplex-e2e-shared >/dev/null
    ui="$(docker ps -q --filter label=com.docker.compose.project=omniduplex-v2 --filter label=com.docker.compose.service=webui)"
    if [ -z "$ui" ]; then echo "Start the existing WebUI container first." >&2; exit 1; fi
    if [ "$(docker inspect -f '{{if index .NetworkSettings.Networks "omniduplex-e2e-shared"}}yes{{end}}' "$ui")" != yes ]; then docker network connect omniduplex-e2e-shared "$ui"; fi
    docker exec "$ui" nginx -t
    docker exec "$ui" nginx -s reload
    ;;
  stop)
    e2e stop minicpm
    ;;
  ps)
    e2e ps
    ;;
  logs)
    e2e logs -f minicpm
    ;;
  smoke)
    e2e exec -T minicpm python - <<'PY'
import json
import urllib.request

base = "http://127.0.0.1:8093"
with urllib.request.urlopen(base + "/health", timeout=20) as res:
    print("health:", res.status)
with urllib.request.urlopen(base + "/v1/models", timeout=20) as res:
    models = json.load(res)
    ids = [model["id"] for model in models.get("data", [])]
    print("models:", ids)
    assert "openbmb/MiniCPM-o-4_5" in ids, "Unexpected model listing"
body = json.dumps({
    "model": "openbmb/MiniCPM-o-4_5",
    "messages": [{"role": "user", "content": "Reply with one short Chinese greeting."}],
    "modalities": ["text"],
    "chat_template_kwargs": {"enable_thinking": False},
}).encode()
req = urllib.request.Request(
    base + "/v1/chat/completions",
    data=body,
    headers={"Content-Type": "application/json"},
)
with urllib.request.urlopen(req, timeout=180) as res:
    data = json.load(res)
    assert data.get("choices"), data
    print("chat text:", str(data["choices"][0].get("message", {}).get("content", ""))[:300])
print("HTTP smoke OK")
PY
    ;;
  realtime-check)
    e2e exec -T minicpm python - <<'PY'
import asyncio
from vllm_omni.clients.duplex import DuplexClient
from vllm_omni.clients.minicpmo_4_5 import create_duplex_session_config

async def main():
    config = create_duplex_session_config(instructions="Streaming Omni Conversation. Please respond in English.")
    async with DuplexClient(
        "ws://127.0.0.1:8093/v1/realtime?duplex=1&autostart=0",
        model="openbmb/MiniCPM-o-4_5",
        config=config,
        handshake_timeout_s=60,
    ) as client:
        capabilities = client.session_info.get("capabilities")
        if not isinstance(capabilities, dict):
            raise RuntimeError("Missing duplex session capabilities")
        if capabilities.get("implementation_level") != "model_native_duplex":
            raise RuntimeError(f"Unexpected duplex implementation: {capabilities}")
        if client.session_info.get("instructions") != config.instructions:
            raise RuntimeError("Custom initial instructions were not echoed by the server")
        print("Initial instructions:", client.session_info["instructions"])
        print("Native duplex session OK:", client.session_id)
        print("Capabilities:", capabilities)
    print("Realtime session closed OK")

asyncio.run(main())
PY
    ;;
  *)
    echo "Usage: sh scripts/e2e.sh {prepare|start|stop|ps|logs|smoke|realtime-check|webui-connect}" >&2
    exit 2
    ;;
esac
