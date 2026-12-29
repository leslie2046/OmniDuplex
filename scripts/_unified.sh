#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ "${1:-}" != build ]; then
  [ -f .env.pipeline ] || { echo 'cp .env.pipeline.example .env.pipeline first'; exit 2; }
fi
compose() { docker compose --env-file .env.pipeline -p "${OMNI_PROJECT:-omniduplex-unified}" -f docker-compose.unified.yml "$@"; }
case "${1:-}" in
  build)
    # Daily builds reuse the locally prepared, pinned runtime.
    registry=${BUILD_REGISTRY-testdify.njueai.cn:6000/leslie2046}
    registry=${registry%/}
    IMAGE_REPOSITORY=${IMAGE_REPOSITORY:-${registry:+$registry/}omniduplex}
    IMAGE_TAG=${IMAGE_TAG:-0.34.0-native}
    OMNI_BASE_IMAGE=${OMNI_BASE_IMAGE:-omniduplex-base:native}
    OMNI_SOURCE_COMMIT=${OMNI_SOURCE_COMMIT-}
    PUSH=${PUSH:-1}
    if [ "$OMNI_BASE_IMAGE" = omniduplex-base:native ] && ! docker image inspect "$OMNI_BASE_IMAGE" >/dev/null 2>&1; then
      echo "Local runtime base $OMNI_BASE_IMAGE is missing. Prepare it first or explicitly set OMNI_BASE_IMAGE and OMNI_SOURCE_COMMIT for an upstream build." >&2
      exit 2
    fi
    printf 'Building %s:%s from %s (source commit: %s, push: %s)\n' "$IMAGE_REPOSITORY" "$IMAGE_TAG" "$OMNI_BASE_IMAGE" "${OMNI_SOURCE_COMMIT:-keep base}" "$PUSH"
    if [ -n "$OMNI_SOURCE_COMMIT" ] && ! printf '%s\n' "$OMNI_SOURCE_COMMIT" | grep -Eq '^[0-9a-f]{40}$'; then
      echo 'OMNI_SOURCE_COMMIT must be a full 40-character Git SHA (or empty to keep the base package)' >&2
      exit 2
    fi
    OMNI_PACKAGE_SOURCE=online
    OMNI_WHEEL_FILE=""
    if [ -n "${OMNI_WHEEL:-}" ]; then
      case "$OMNI_WHEEL" in
        wheels/vllm_omni-*.whl) ;;
        *) echo 'OMNI_WHEEL must be a vllm_omni wheel directly under wheels/' >&2; exit 2 ;;
      esac
      OMNI_WHEEL_FILE=${OMNI_WHEEL#wheels/}
      case "$OMNI_WHEEL_FILE" in */*) echo 'Nested wheel paths are not supported' >&2; exit 2 ;; esac
      [ -f "$OMNI_WHEEL" ] || { echo "Wheel not found: $OMNI_WHEEL" >&2; exit 2; }
      OMNI_PACKAGE_SOURCE=wheel
      # Do not assert an upstream SHA for a user-provided wheel.
      OMNI_SOURCE_COMMIT=""
    elif [ -z "$OMNI_SOURCE_COMMIT" ]; then
      OMNI_PACKAGE_SOURCE=base
    fi
    BUILD_REVISION=$(git rev-parse HEAD 2>/dev/null || printf unknown)
    DOCKER_BUILDKIT=1 docker build --build-arg "OMNI_BUILD_REVISION=$BUILD_REVISION" -f Dockerfile.unified --build-arg "OMNI_BASE_IMAGE=$OMNI_BASE_IMAGE" --build-arg "OMNI_SOURCE_COMMIT=$OMNI_SOURCE_COMMIT" --build-arg "OMNI_WHEEL_FILE=$OMNI_WHEEL_FILE" --build-arg "OMNI_PACKAGE_SOURCE=$OMNI_PACKAGE_SOURCE" -t "$IMAGE_REPOSITORY:$IMAGE_TAG" .
    docker run --rm --entrypoint python "$IMAGE_REPOSITORY:$IMAGE_TAG" -m omniduplex_native.check
    [ "${PUSH:-0}" != 1 ] || docker push "$IMAGE_REPOSITORY:$IMAGE_TAG"
    ;;
  start)
    case "${2:-minicpmo}" in
      minicpmo) OMNI_PROFILE=minicpmo; OMNI_MODEL=openbmb/MiniCPM-o-4_5 ;;
      cascade_judge_9b) OMNI_PROFILE=cascade_judge_9b; OMNI_MODEL=Qwen/Qwen3-ASR-0.6B ;;
      *) echo 'Unknown profile' >&2; exit 2 ;;
    esac
    export OMNI_PROFILE OMNI_MODEL
    if [ "${OMNI_ALLOW_CONCURRENT:-0}" != 1 ]; then
      if [ -n "$(docker ps -q --filter label=com.docker.compose.project=omniduplex-v2)" ]; then
        echo "Stop the retired omniduplex-v2 project manually before using the same GPU." >&2; exit 1
      fi
      for p in omniduplex-stages:head omniduplex-stages:asr omniduplex-stages:judge omniduplex-stages:llm omniduplex-stages:llm-api omniduplex-stages:talker omniduplex-stages:code2wav omniduplex-stages:webui omniduplex-e2e:minicpm omniduplex-pipecat:asr omniduplex-pipecat:tts; do
        if [ -n "$(docker ps -q --filter label=com.docker.compose.project=${p%:*} --filter label=com.docker.compose.service=${p#*:})" ]; then
          echo "Stop legacy ${p%:*}/${p#*:} manually before using the same GPU." >&2; exit 1
        fi
      done
    fi
    compose config --quiet
    compose up -d --no-build --force-recreate
    ;;
  config) compose config ;;
  check) compose run --rm --no-deps --entrypoint python omni -m omniduplex_native.check ;;
  verify)
    compose exec -T omni python - < plugins/omniduplex_native/verify_listen_only.py
    compose exec -T omni python -c 'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8090/health",timeout=10).status)'
    ;;
  pull) compose pull --ignore-buildable ;;
  upgrade)
    config=$(compose config --format json)
    compose pull --ignore-buildable
    updated=$(printf '%s\n' "$config" | python3 scripts/image_upgrade.py)
    [ "$updated" = yes ] || exit 0
    compose down
    exec sh "$0" start "${2:-minicpmo}"
    ;;
  stop) compose down ;;
  ps) compose ps ;;
  logs) compose logs -f omni ;;
  *) echo 'Usage: sh scripts/_unified.sh {build|config|pull|upgrade|start minicpmo|start cascade_judge_9b|stop|ps|logs|verify}'; exit 2 ;;
esac
