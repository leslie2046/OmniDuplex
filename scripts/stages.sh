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
EXTERNAL=${OMNI_EXTERNAL_RUNTIME:-0}
case "$EXTERNAL" in 0|1) ;; *) echo 'OMNI_EXTERNAL_RUNTIME must be 0 or 1' >&2; exit 2 ;; esac
compose() {
  if [ "$JUDGED" = 1 ]; then set -- --profile judged "$@"; fi
  if [ "$EXTERNAL" = 1 ]; then set -- -f docker-compose.stages.external.yml "$@"; fi
  docker compose --env-file .env.unified -p "$PROJECT" -f docker-compose.stages.yml "$@"
}
validate_service() {
  case "$1" in
    head|asr|llm|talker|code2wav|webui) ;;
    frontend) [ "$EXTERNAL" = 1 ] || { echo "Frontend requires OMNI_EXTERNAL_RUNTIME=1" >&2; exit 2; } ;;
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
check_external_mode() {
  id=$(compose ps -a -q head)
  [ -n "$id" ] || return 0
  actual=$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.external-runtime" }}' "$id")
  case "$actual" in 1) actual=1 ;; *) actual=0 ;; esac
  if [ "$actual" != "$EXTERNAL" ]; then
    echo "Existing head uses OMNI_EXTERNAL_RUNTIME=$actual; stop with that mode before switching." >&2
    exit 2
  fi
}
wait_health() {
  health_target=$1
  elapsed=0
  timeout=${OMNI_STAGE_WAIT_SECONDS:-1200}
  while [ "$elapsed" -lt "$timeout" ]; do
    health_id=$(compose ps -a -q "$health_target")
    if [ -n "$health_id" ]; then
      health_state=$(docker inspect --format '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' "$health_id")
      case "$health_state" in
        'running healthy') return 0 ;;
        exited*|dead*|*unhealthy)
          compose logs --tail 100 "$health_target" >&2
          return 1 ;;
      esac
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo "Timed out waiting for $health_target health" >&2
  return 1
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
# Serialize maintenance operations on this host. Never hold a GPU worker's
# initialization lock across its whole lifetime.
maintenance_lock() {
  command -v flock >/dev/null 2>&1 || { echo 'flock (util-linux) is required' >&2; exit 2; }
  exec 9> "${OMNI_STAGE_LOCK_FILE:-.omniduplex-stage.lock}"
  flock -n 9 || { echo 'Another stage maintenance operation is running' >&2; exit 2; }
}
stage_id_for() {
  case "$1" in
    asr) echo 0 ;;
    judge) echo 1 ;;
    llm) echo "$OMNI_LLM_STAGE_ID" ;;
    talker) echo "$OMNI_TALKER_STAGE_ID" ;;
    code2wav) echo "$OMNI_CODEC_STAGE_ID" ;;
  esac
}
restart_worker() {
  target=$1
  sid=$(stage_id_for "$target")
  head_id=$(compose ps -q head)
  [ -n "$head_id" ] || { echo 'Head is not running' >&2; return 1; }
  # Fresh log boundary: replica IDs are auto-assigned by the native master and
  # are NOT necessarily zero after a worker restart.
  since=$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)
  echo "Restarting only $target (stage $sid); disconnect active sessions first."
  compose up -d --no-build --no-deps --force-recreate "$target"
  elapsed=0
  timeout=${OMNI_STAGE_WAIT_SECONDS:-1200}
  while [ "$elapsed" -lt "$timeout" ]; do
    if [ "$(compose ps -q head)" != "$head_id" ]; then
      echo 'Head generation changed during worker restart' >&2
      return 1
    fi
    worker_id=$(compose ps -a -q "$target")
    if [ -n "$worker_id" ]; then
      state=$(docker inspect --format '{{.State.Status}}' "$worker_id")
      case "$state" in
        exited|dead)
          echo "Stage $target failed ($state)" >&2
          compose logs --tail 100 "$target" >&2
          return 1 ;;
        running)
          if docker logs --since "$since" "$head_id" 2>&1 | grep -Eq "\\[MembershipController\\] attached remote replica stage=$sid replica=[0-9]+ addr="; then
            echo "Stage $target dynamically attached; other containers were not recreated."
            return 0
          fi ;;
      esac
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo "Timed out waiting for a fresh native membership attachment for $target" >&2
  compose logs --tail 100 "$target" >&2
  return 1
}
case "${2:-}" in
  config) compose config ;;
  start)
    maintenance_lock
    check_profile
    check_external_mode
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
    if [ "$EXTERNAL" = 1 ]; then
      wait_health head
      compose up -d --no-build --no-recreate --no-deps frontend
      wait_health frontend
    fi
    compose up -d --no-build --no-recreate --no-deps webui
    ;;
  restart)
    maintenance_lock
    check_profile
    check_external_mode
    service=${3:-}; validate_service "$service"
    if [ "$service" = head ]; then
      echo 'Native master owns deployment generation and stage sockets. Restarting head requires a coordinated stop/start; model retention across head restarts is not supported.' >&2
      exit 2
    fi
    if [ "$service" != webui ] && ! head_running; then
      echo 'Head must be running before restarting a stage.' >&2; exit 2
    fi
    if [ "$service" = webui ]; then
      compose up -d --no-build --no-deps --force-recreate webui
    elif [ "$service" = frontend ]; then
      wait_health head
      compose up -d --no-build --no-deps --force-recreate frontend
      wait_health frontend
    else
      restart_worker "$service"
    fi
    ;;
  pull)
    check_profile
    if [ -n "${3:-}" ]; then validate_service "$3"; compose pull "$3"; else compose pull; fi
    ;;
  stop) maintenance_lock; check_profile; check_external_mode; compose down ;;
  ps) check_profile; compose ps -a ;;
  logs) check_profile; if [ -n "${3:-}" ]; then validate_service "$3"; compose logs -f "$3"; else compose logs -f head; fi ;;
  verify)
    check_profile
    compose exec -T head python - < plugins/omniduplex_native/verify_listen_only.py
    api_service=head
    if [ "$EXTERNAL" = 1 ]; then api_service=frontend; fi
    compose exec -T "$api_service" python -c 'import os, urllib.request; print(urllib.request.urlopen("http://127.0.0.1:"+os.environ["OMNI_PORT"]+"/health",timeout=10).status)'
    ;;
  *) usage ;;
esac
