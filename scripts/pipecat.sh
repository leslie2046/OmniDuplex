#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
[ -f .env.pipecat ] || { echo 'cp .env.pipecat.example .env.pipecat first'; exit 2; }
pc() { docker compose --env-file .env.pipecat -p omniduplex-pipecat -f docker-compose.pipecat.yml "$@"; }
network() { docker network inspect omniduplex-e2e-shared >/dev/null 2>&1 || docker network create omniduplex-e2e-shared >/dev/null; }
guard() {
  [ "${PIPECAT_ALLOW_CONCURRENT:-0}" = 1 ] && return
  for p in omniduplex-v2:aura omniduplex-e2e:minicpm; do
    if [ -n "$(docker ps -q --filter label=com.docker.compose.project=${p%:*} --filter label=com.docker.compose.service=${p#*:})" ]; then
      echo "Stop ${p#*:} manually or use separate GPUs with PIPECAT_ALLOW_CONCURRENT=1." >&2; exit 1
    fi
  done
}
case "${1:-}" in
 prepare)
  network; pc config --quiet; pc pull
  pc run --rm --no-deps -T -e HF_HUB_OFFLINE=0 --entrypoint python asr -c 'from huggingface_hub import snapshot_download; snapshot_download("Qwen/Qwen3-ASR-1.7B"); snapshot_download("Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice")'
  ;;
 prepare-gateway) network; pc config --quiet; pc pull gateway ;;
 prepare-tts) network; pc config --quiet; pc pull tts ;;
 start) guard; network; pc up -d --no-build --pull never asr tts gateway; pc ps ;;
 gateway-only) network; pc up -d --no-deps --no-build --pull never gateway ;;
 stop) pc stop ;;
 ps) pc ps ;;
 logs) pc logs -f "${2:-gateway}" ;;
 smoke) pc exec -T gateway python -c 'import httpx; r=httpx.get("http://127.0.0.1:8094/ready",timeout=20); print(r.text); r.raise_for_status()' ;;
 webui-connect)
  network
  ui="$(docker ps -q --filter label=com.docker.compose.project=omniduplex-v2 --filter label=com.docker.compose.service=webui)"
  [ -n "$ui" ] || { echo "Start WebUI first"; exit 1; }
  if [ "$(docker inspect -f '{{if index .NetworkSettings.Networks "omniduplex-e2e-shared"}}yes{{end}}' "$ui")" != yes ]; then docker network connect omniduplex-e2e-shared "$ui"; fi
  docker exec "$ui" nginx -t; docker exec "$ui" nginx -s reload
  ;;
 *) echo 'Usage: sh scripts/pipecat.sh {prepare|prepare-gateway|prepare-tts|start|gateway-only|stop|ps|logs|smoke|webui-connect}'; exit 2 ;;
esac
