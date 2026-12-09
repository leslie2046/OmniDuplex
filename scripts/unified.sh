#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
[ -f .env.unified ] || { echo 'cp .env.unified.example .env.unified first'; exit 2; }
compose() { docker compose --env-file .env.unified -p omniduplex-unified -f docker-compose.unified.yml "$@"; }
case "${1:-}" in
  build)
    IMAGE_REPOSITORY=${IMAGE_REPOSITORY:-localhost:6000/leslie2046/omniduplex}
    IMAGE_TAG=${IMAGE_TAG:-0.34.0-native3}
    OMNI_BASE_IMAGE=${OMNI_BASE_IMAGE:-vllm/vllm-omni:v0.34.0}
    OMNI_SOURCE_COMMIT=${OMNI_SOURCE_COMMIT-01f5a2e29a4b5ee3717a152122e33ae645950a97}
    if [ -n "$OMNI_SOURCE_COMMIT" ] && ! printf '%s\n' "$OMNI_SOURCE_COMMIT" | grep -Eq '^[0-9a-f]{40}
    ;;
  start)
    case "${2:-minicpmo}" in
      minicpmo) OMNI_PROFILE=minicpmo; OMNI_MODEL=openbmb/MiniCPM-o-4_5 ;;
      cascade) OMNI_PROFILE=cascade; OMNI_MODEL=Qwen/Qwen3-ASR-1.7B ;;
      cascade_judge) OMNI_PROFILE=cascade_judge; OMNI_MODEL=Qwen/Qwen3-ASR-1.7B ;;
      *) echo 'Unknown profile' >&2; exit 2 ;;
    esac
    export OMNI_PROFILE OMNI_MODEL
    if [ "${OMNI_ALLOW_CONCURRENT:-0}" != 1 ]; then
      for p in omniduplex-v2:aura omniduplex-e2e:minicpm omniduplex-pipecat:asr omniduplex-pipecat:tts; do
        if [ -n "$(docker ps -q --filter label=com.docker.compose.project=${p%:*} --filter label=com.docker.compose.service=${p#*:})" ]; then
          echo "Stop legacy ${p%:*}/${p#*:} manually before using the same GPU." >&2; exit 1
        fi
      done
    fi
    compose config --quiet
    compose up -d --no-build
    ;;
  check) compose run --rm --no-deps --entrypoint python omni -m omniduplex_native.check ;;
  pull) compose pull ;;
  stop) compose down ;;
  ps) compose ps ;;
  logs) compose logs -f omni ;;
  *) echo 'Usage: sh scripts/unified.sh {build|pull|start minicpmo|start cascade|start cascade_judge|check|stop|ps|logs}'; exit 2 ;;
esac
; then
      echo 'OMNI_SOURCE_COMMIT must be a full 40-character Git SHA (or empty to keep the base package)' >&2
      exit 2
    fi
    docker build -f Dockerfile.unified --build-arg "OMNI_BASE_IMAGE=$OMNI_BASE_IMAGE" --build-arg "OMNI_SOURCE_COMMIT=$OMNI_SOURCE_COMMIT" -t "$IMAGE_REPOSITORY:$IMAGE_TAG" .
    docker run --rm --entrypoint python "$IMAGE_REPOSITORY:$IMAGE_TAG" -m omniduplex_native.check
    [ "${PUSH:-0}" != 1 ] || docker push "$IMAGE_REPOSITORY:$IMAGE_TAG"
    ;;
  start)
    case "${2:-minicpmo}" in
      minicpmo) OMNI_PROFILE=minicpmo; OMNI_MODEL=openbmb/MiniCPM-o-4_5 ;;
      cascade) OMNI_PROFILE=cascade; OMNI_MODEL=Qwen/Qwen3-ASR-1.7B ;;
      cascade_judge) OMNI_PROFILE=cascade_judge; OMNI_MODEL=Qwen/Qwen3-ASR-1.7B ;;
      *) echo 'Unknown profile' >&2; exit 2 ;;
    esac
    export OMNI_PROFILE OMNI_MODEL
    if [ "${OMNI_ALLOW_CONCURRENT:-0}" != 1 ]; then
      for p in omniduplex-v2:aura omniduplex-e2e:minicpm omniduplex-pipecat:asr omniduplex-pipecat:tts; do
        if [ -n "$(docker ps -q --filter label=com.docker.compose.project=${p%:*} --filter label=com.docker.compose.service=${p#*:})" ]; then
          echo "Stop legacy ${p%:*}/${p#*:} manually before using the same GPU." >&2; exit 1
        fi
      done
    fi
    compose config --quiet
    compose up -d --no-build
    ;;
  check) compose run --rm --no-deps --entrypoint python omni -m omniduplex_native.check ;;
  pull) compose pull ;;
  stop) compose down ;;
  ps) compose ps ;;
  logs) compose logs -f omni ;;
  *) echo 'Usage: sh scripts/unified.sh {build|pull|start minicpmo|start cascade|stop|ps|logs}'; exit 2 ;;
esac
