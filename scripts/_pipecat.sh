#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
[ -f .env.pipeline ] || { echo 'cp .env.pipeline.example .env.pipeline first'; exit 2; }
pc() { docker compose --env-file .env.pipeline -p omniduplex-pipecat -f docker-compose.pipecat.yml "$@"; }
guard() {
  [ "${PIPECAT_ALLOW_CONCURRENT:-0}" = 1 ] && return
  if [ -n "$(docker ps -q --filter label=com.docker.compose.project=omniduplex-v2)" ]; then
    echo "Stop the retired omniduplex-v2 project or use separate GPUs." >&2; exit 1
  fi
  for p in omniduplex-stages:head omniduplex-unified:omni omniduplex-e2e:minicpm; do
    if [ -n "$(docker ps -q --filter label=com.docker.compose.project=${p%:*} --filter label=com.docker.compose.service=${p#*:})" ]; then
      echo "Stop ${p#*:} manually or use separate GPUs with PIPECAT_ALLOW_CONCURRENT=1." >&2; exit 1
    fi
  done
}
case "${1:-}" in
 prepare)
  pc config --quiet; pc pull
  pc run --rm --no-deps -T -e HF_HUB_OFFLINE=0 --entrypoint python asr -c 'from huggingface_hub import snapshot_download; snapshot_download("Qwen/Qwen3-ASR-1.7B"); snapshot_download("Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice")'
  ;;
 prepare-gateway) pc config --quiet; pc pull gateway webui ;;
 prepare-tts) pc config --quiet; pc pull tts ;;
 start) guard; pc up -d --no-build --pull never asr tts gateway webui; pc ps ;;
 gateway-only) pc up -d --no-deps --no-build --pull never gateway webui ;;
 stop) pc stop ;;
 ps) pc ps ;;
 logs) pc logs -f "${2:-gateway}" ;;
 smoke) pc exec -T gateway python -c 'import httpx; r=httpx.get("http://127.0.0.1:8094/ready",timeout=20); print(r.text); r.raise_for_status()' ;;
 *) echo 'Usage: sh scripts/_pipecat.sh {prepare|prepare-gateway|prepare-tts|start|gateway-only|stop|ps|logs|smoke}'; exit 2 ;;
esac
