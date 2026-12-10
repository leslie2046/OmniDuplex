#!/bin/sh
# Native headless stages, with explicit service-level lifecycle operations.
set -eu
cd "$(dirname "$0")/.."
[ -f .env.unified ] || { echo 'cp .env.unified.example .env.unified first' >&2; exit 2; }
usage() {
  echo 'Usage: sh scripts/stages.sh {cascade|cascade_judge|cascade_judge_9b} {config|start|stop|ps|logs [service]|pull [service]|restart service|verify}' >&2
  exit 2
}
OMNI_STAGE_PROFILE=${1:-}
case "$OMNI_STAGE_PROFILE" in
  cascade) OMNI_LLM_STAGE_ID=1; OMNI_TALKER_STAGE_ID=2; OMNI_CODEC_STAGE_ID=3; JUDGED=0 ;;
  cascade_judge|cascade_judge_9b) OMNI_LLM_STAGE_ID=2; OMNI_TALKER_STAGE_ID=3; OMNI_CODEC_STAGE_ID=4; JUDGED=1 ;;
  *) usage ;;
esac
export OMNI_STAGE_PROFILE OMNI_LLM_STAGE_ID OMNI_TALKER_STAGE_ID OMNI_CODEC_STAGE_ID
PROJECT=omniduplex-stages
compose() {
  if [ "$JUDGED" = 1 ]; then
    docker compose --env-file .env.unified -p "$PROJECT" -f docker-compose.stages.yml --profile judged "$@"
  else
    docker compose --env-file .env.unified -p "$PROJECT" -f docker-compose.stages.yml "$@"
  fi
}
validate_service() {
  case "$1" in
    head|asr|llm|talker|code2wav|webui) ;;
    judge) [ "$JUDGED" = 1 ] || { echo 'This profile has no judge' >&2; exit 2; } ;;
    *) usage ;;
  esac
}
check_profile() {
  for id in $(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT"); do
    actual=$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.stage-profile" }}' "$id")
    if [ "$actual" != "$OMNI_STAGE_PROFILE" ]; then
      echo "Existing stage deployment uses $actual; stop that profile before switching." >&2
      exit 2
    fi
  done
}
head_running() {
  [ -n "$(docker ps -q --filter "label=com.docker.compose.project=$PROJECT" --filter label=com.docker.compose.service=head)" ]
}
check_head_generation() {
  if ! head_running && [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT")" ]; then
    echo 'Head is stopped but stage containers still exist. Run stop then start to reset the native deployment generation.' >&2
    exit 2
  fi
}
# Wait for the head to attach the native engine, not merely for Docker to start.
# Each stage must finish GPU profiling before the next begins.
wait_stage() {
  service=$1
  stage_id=$2
  timeout=${OMNI_STAGE_WAIT_SECONDS:-1200}
  elapsed=0
  while [ "$elapsed" -lt "$timeout" ]; do
    id=$(compose ps -a -q "$service")
    if [ -n "$id" ]; then
      state=$(docker inspect --format '{{.State.Status}}' "$id")
      case "$state" in
        exited|dead)
          echo "Stage $service failed during initialization ($state)" >&2
          compose logs --tail 100 "$service" >&2
          return 1 ;;
        running)
          if compose logs --no-color head 2>&1 | grep -Eq "Remote LLM replica attached stage=$stage_id replica=0([^0-9]|$)"; then
            return 0
          fi ;;
      esac
    fi
    if ! head_running; then
      echo 'Head exited while waiting for stage attachment' >&2
      return 1
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo "Timed out waiting for $service (stage $stage_id)" >&2
  compose logs --tail 100 "$service" >&2
  return 1
}
start_stage() {
  compose up -d --no-build --no-recreate --no-deps "$1"
  wait_stage "$1" "$2"
}
case "${2:-}" in
  config) compose config ;;
  start)
    check_profile
    check_head_generation
    if [ "${OMNI_ALLOW_CONCURRENT:-0}" != 1 ]; then
      for p in omniduplex-unified omniduplex-v2 omniduplex-e2e omniduplex-pipecat; do
        if [ -n "$(docker ps -q --filter "label=com.docker.compose.project=$p")" ]; then
          echo "Stop $p before starting the separate stage deployment on the same GPU/ports." >&2
          exit 1
        fi
      done
    fi
    compose config --quiet
    # Do not wait for head HTTP health: the head waits for stage registration.
    compose up -d --no-build --no-recreate head
    start_stage asr 0
    if [ "$JUDGED" = 1 ]; then start_stage judge 1; fi
    start_stage llm "$OMNI_LLM_STAGE_ID"
    start_stage talker "$OMNI_TALKER_STAGE_ID"
    start_stage code2wav "$OMNI_CODEC_STAGE_ID"
    compose up -d --no-build --no-recreate --no-deps webui
    ;;
  restart)
    check_profile
    service=${3:-}; validate_service "$service"
    if [ "$service" = head ]; then
      echo 'Native master owns deployment generation and stage sockets. Restarting head requires a coordinated stop/start; model retention across head restarts is not supported.' >&2
      exit 2
    fi
    if [ "$service" != webui ] && ! head_running; then
      echo 'Head must be running before restarting a stage.' >&2; exit 2
    fi
    # Recreate only the target so a newly pulled fixed tag is actually used.
    # Do not run this while a conversation is active.
    compose up -d --no-build --no-deps --force-recreate "$service"
    ;;
  pull)
    check_profile
    if [ -n "${3:-}" ]; then validate_service "$3"; compose pull "$3"; else compose pull; fi
    ;;
  stop) check_profile; compose down ;;
  ps) check_profile; compose ps -a ;;
  logs) check_profile; if [ -n "${3:-}" ]; then validate_service "$3"; compose logs -f "$3"; else compose logs -f head; fi ;;
  verify)
    check_profile
    compose exec -T head python - < plugins/omniduplex_native/verify_listen_only.py
    compose exec -T head python -c 'import os, urllib.request; print(urllib.request.urlopen("http://127.0.0.1:"+os.environ["OMNI_PORT"]+"/health",timeout=10).status)'
    ;;
  *) usage ;;
esac
