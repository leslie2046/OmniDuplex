#!/bin/sh
# Native headless stages, with explicit service-level lifecycle operations.
set -eu
cd "$(dirname "$0")/.."
[ -f .env.unified ] || { echo 'cp .env.unified.example .env.unified first' >&2; exit 2; }
usage() {
  echo 'Usage: sh scripts/stages.sh {cascade_judge_9b|cascade_judge_api|aura} {config|start|stop|ps|logs [service]|pull [service]|restart service|upgrade|verify}' >&2
  exit 2
}
OMNI_STAGE_PROFILE=${1:-}
case "$OMNI_STAGE_PROFILE" in
  cascade_judge_9b|cascade_judge_api|aura) ;;
  *) usage ;;
esac
OMNI_LLM_STAGE_ID=2
OMNI_TALKER_STAGE_ID=3
OMNI_CODEC_STAGE_ID=4
API_LLM=0
OMNI_STAGE_MODEL=Qwen/Qwen3-ASR-1.7B
if [ "$OMNI_STAGE_PROFILE" = aura ]; then
  OMNI_STAGE_MODEL=aurateam/AURA_2
  OMNI_LLM_STAGE_ID=1
  OMNI_TALKER_STAGE_ID=2
  OMNI_CODEC_STAGE_ID=3
fi
if [ "$OMNI_STAGE_PROFILE" = cascade_judge_api ]; then API_LLM=1; fi
OMNI_SPLIT_API_WORKER=$API_LLM
export OMNI_SPLIT_API_WORKER
export OMNI_STAGE_PROFILE OMNI_STAGE_MODEL OMNI_LLM_STAGE_ID OMNI_TALKER_STAGE_ID OMNI_CODEC_STAGE_ID
PROJECT=omniduplex-stages
if [ "${OMNI_EXTERNAL_RUNTIME:-0}" != 0 ]; then
  echo 'Experimental external runtime was removed; use native headless deployment.' >&2
  exit 2
fi
compose() {
  if [ "$API_LLM" = 1 ]; then set -- --profile api-llm "$@"
  else set -- --profile local-llm "$@"
  fi
  if [ "$OMNI_STAGE_PROFILE" != aura ]; then set -- --profile judged "$@"; fi
  docker compose --env-file .env.unified -p "$PROJECT" -f docker-compose.stages.yml "$@"
}
validate_service() {
  case "$1" in
    head|asr|llm|talker|code2wav|webui) ;;
    judge) [ "$OMNI_STAGE_PROFILE" != aura ] || { echo "AURA has no separate Judge stage." >&2; exit 2; } ;;
    llm-api) [ "$API_LLM" = 1 ] || { echo 'The llm-api worker requires cascade_judge_api.' >&2; exit 2; } ;;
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
check_native_mode() {
  for id in $(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT" --filter label=io.omniduplex.external-runtime=1); do
    echo "Legacy external runtime container $id exists. Stop the old deployment using its original Compose files before migration." >&2
    exit 2
  done
}
check_head_generation() {
  if ! head_running && [ -n "$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT")" ]; then
    echo 'Head is stopped but stage containers still exist. Run stop then start to reset the native deployment generation.' >&2
    exit 2
  fi
  if [ "$API_LLM" = 1 ] && head_running; then
    current_head=$(compose ps -q head)
    if [ "$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.api-worker" }}' "$current_head")" != 1 ]; then
      echo 'Head still uses the previous in-process API stage. Run stop then start with the updated image.' >&2
      exit 2
    fi
  fi
}
api_worker_ready() {
  [ "$(docker inspect --format '{{.State.Health.Status}}' "$1")" = healthy ]
}
# Wait for the native stage attachment or for the API socket to accept requests.
# Serial fallback waits for each initial attachment before launching the next.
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
          if [ "$service" = llm-api ]; then
            if api_worker_ready "$id"; then return 0; fi
          elif compose logs --no-color head 2>&1 | grep -Eq "Remote LLM replica attached stage=$stage_id replica=0([^0-9]|$)"; then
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

# All containers start together; upstream phase locks serialize only profiling.
# Poll every worker in one pass so an early exit in any stage fails promptly.
start_parallel() {
  workers="asr judge llm talker code2wav"
  if [ "$API_LLM" = 1 ]; then workers="asr judge llm-api talker code2wav"; fi
  if [ "$OMNI_STAGE_PROFILE" = aura ]; then workers="asr llm talker code2wav"; fi
  # Intentional word splitting: workers contains only fixed service names.
  echo "Starting model stages in parallel: $workers"
  started_at=$(date +%s)
  if [ "${1:-}" = upgrade ]; then
    compose up -d --no-build --pull never --force-recreate head $workers
  else
    compose up -d --no-build --no-recreate head $workers
  fi
  head_id=$(compose ps -q head)
  # Start and maintenance operations hold the same lock; collect stable worker IDs once.
  worker_containers=$(docker ps -a --filter "label=com.docker.compose.project=$PROJECT" \
    --format '{{.ID}} {{.Label "com.docker.compose.service"}}')
  worker_ids=""
  for worker in $workers; do
    id=$(printf '%s\n' "$worker_containers" | awk -v service="$worker" '$2 == service {print $1}')
    [ -n "$id" ] || { echo "Stage $worker has no container" >&2; return 1; }
    worker_ids="$worker_ids $id"
  done
  pending=$workers
  reported=""
  elapsed=0
  timeout=${OMNI_STAGE_WAIT_SECONDS:-1200}
  while [ "$elapsed" -lt "$timeout" ]; do
    if ! head_running; then
      echo 'Head exited while waiting for stage attachments' >&2
      return 1
    fi
    head_log=$(docker logs "$head_id" 2>&1)
    # Each line contains the service, process state and Docker health status.
    states=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}} {{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{end}}' $worker_ids)
    remaining=""
    for worker in $workers; do
      row=$(printf '%s\n' "$states" | awk -v service="$worker" '$1 == service {print $2, $3}')
      ready=0
      state=${row%% *}
      case "$state" in
        exited|dead)
          echo "Stage $worker failed during initialization ($state)" >&2
          compose logs --tail 100 "$worker" >&2
          return 1 ;;
        running)
          if [ "$worker" = llm-api ]; then
            if [ "${row#* }" = healthy ]; then ready=1; fi
          else
            sid=$(stage_id_for "$worker")
            if printf '%s\n' "$head_log" | grep -Eq "Remote LLM replica attached stage=$sid replica=[0-9]+([^0-9]|$)"; then
              ready=1
            fi
          fi ;;
      esac
      if [ "$ready" = 0 ]; then
        remaining="$remaining $worker"
      else
        case " $reported " in
          *" $worker "*) ;;
          *) echo "Stage $worker ready after $(($(date +%s) - started_at))s"; reported="$reported $worker" ;;
        esac
      fi
    done
    pending=$remaining
    if [ -z "$pending" ]; then
      echo 'All model stages ready'
      return 0
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo "Timed out waiting for stages:$pending" >&2
  for worker in $pending; do compose logs --tail 100 "$worker" >&2; done
  return 1
}
# Report actual available VRAM. An optional operator-provided minimum is a
# free-memory guard, not a proof of total model/activation/graph memory demand.
gpu_preflight() {
  minimum=${OMNI_MIN_FREE_GPU_MIB:-0}
  case "$minimum" in ''|*[!0-9]*) echo 'OMNI_MIN_FREE_GPU_MIB must be a nonnegative integer' >&2; return 2 ;; esac
  if ! command -v nvidia-smi >/dev/null 2>&1; then
    if [ "$minimum" -ne 0 ]; then echo 'nvidia-smi required for configured VRAM guard' >&2; return 1; fi
    echo 'Warning: nvidia-smi unavailable; GPU capacity not checked' >&2
    return 0
  fi
  report=$(nvidia-smi --query-gpu=index,memory.total,memory.free --format=csv,noheader,nounits) || return 1
  printf 'GPU index, total MiB, free MiB:\n%s\n' "$report"
  if [ "$minimum" -gt 0 ]; then
    # Explicitly select GPUs for the optional guard; default is GPU 0.
    ids=${OMNI_PREFLIGHT_GPU_IDS:-0}
    printf '%s\n' "$report" | awk -F, -v ids="$ids" -v min="$minimum" '
      BEGIN { n=split(ids, a, ","); for(i=1;i<=n;i++) wanted[a[i]+0]=1 }
      { gsub(/ /,"",$1); if ($1 in wanted) { seen[$1]=1; if ($3+0<min) bad=1 } }
      END { for (i in wanted) if (!(i in seen)) bad=1; exit bad ? 1 : 0 }
    ' || { echo "Configured minimum free GPU memory not met ($minimum MiB on GPUs $ids)" >&2; return 1; }
  fi
}

# Serialize maintenance operations on this host. Never hold a GPU worker's
# initialization lock across its whole lifetime.
maintenance_lock() {
  command -v flock >/dev/null 2>&1 || { echo 'flock (util-linux) is required' >&2; exit 2; }
  lock_file=${OMNI_STAGE_LOCK_FILE:-"$PWD/.omniduplex-stage.lock"}
  [ ! -L "$lock_file" ] || { echo "Refusing symlinked maintenance lock" >&2; exit 2; }
  (umask 022; touch "$lock_file")
  [ -f "$lock_file" ] && [ ! -L "$lock_file" ] || { echo "Invalid maintenance lock file" >&2; exit 2; }
  # This file carries no data. The capability-dropped control container must
  # be able to open the same inode read-only even when the deployer is nonroot.
  chmod a+r "$lock_file"
  exec 9>> "$lock_file"
  flock -n 9 || { echo 'Another stage maintenance operation is running' >&2; exit 2; }
}
stage_id_for() {
  case "$1" in
    asr) echo 0 ;;
    judge) echo 1 ;;
    llm|llm-api) echo "$OMNI_LLM_STAGE_ID" ;;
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
# Whole-instance release upgrade for a drained native route. Persist the
# deployment image in .env.unified; mutable tags and conflicting overrides
# are intentionally rejected.
upgrade_instance() {
  [ "$API_LLM" = 0 ] || { echo 'API cascade upgrade is not supported by this command' >&2; return 2; }
  [ "${OMNI_CONFIRM_DRAINED:-0}" = 1 ] || { echo 'Pause and drain this instance in Console first; confirm direct clients are disconnected' >&2; return 2; }
  [ "$(grep -c '^OMNI_IMAGE=' .env.unified || true)" = 1 ] || { echo 'Set exactly one OMNI_IMAGE=repository@sha256:digest line in .env.unified' >&2; return 2; }
  release=$(sed -n 's/^OMNI_IMAGE=//p' .env.unified)
  printf '%s\n' "$release" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}if [ "$OMNI_STAGE_PROFILE" = aura ] && [ "$service" = aura ]; then service=llm; fi
if [ "$API_LLM" = 1 ] && [ "$service" = llm ]; then service=llm-api; fi
case "${2:-}" in
  config) compose config ;;
  start)
    maintenance_lock
    check_profile
    check_native_mode
    check_head_generation
    if [ "${OMNI_ALLOW_CONCURRENT:-0}" != 1 ]; then
      for p in omniduplex-unified omniduplex-v2 omniduplex-e2e omniduplex-pipecat; do
        if [ -n "$(docker ps -q --filter "label=com.docker.compose.project=$p")" ]; then
          echo "Stop $p before starting the separate stage deployment on the same GPU/ports." >&2
          exit 1
        fi
      done
    fi
    case "${OMNI_PARALLEL_STAGE_INIT:-1}" in 0|1) ;; *) echo 'OMNI_PARALLEL_STAGE_INIT must be 0 or 1' >&2; exit 2 ;; esac
    compose config --quiet
    if ! head_running; then gpu_preflight; fi
    if [ "${OMNI_PARALLEL_STAGE_INIT:-1}" = 1 ]; then
      start_parallel
    else
      # Do not wait for head HTTP health: the head waits for stage registration.
      compose up -d --no-build --no-recreate head
      start_stage asr 0
      if [ "$OMNI_STAGE_PROFILE" != aura ]; then start_stage judge 1; fi
      if [ "$API_LLM" = 1 ]; then start_stage llm-api "$OMNI_LLM_STAGE_ID"; else start_stage llm "$OMNI_LLM_STAGE_ID"; fi
      start_stage talker "$OMNI_TALKER_STAGE_ID"
      start_stage code2wav "$OMNI_CODEC_STAGE_ID"
    fi
    compose up -d --no-build --no-recreate --no-deps webui
    ;;
  restart)
    maintenance_lock
    check_profile
    check_native_mode
    validate_service "$service"
    if [ "$service" = head ]; then
      echo 'Native master owns deployment generation and stage sockets. Restarting head requires a coordinated stop/start; model retention across head restarts is not supported.' >&2
      exit 2
    fi
    if [ "$service" != webui ] && ! head_running; then
      echo 'Head must be running before restarting a stage.' >&2; exit 2
    fi
    if [ "$service" = webui ]; then
      compose up -d --no-build --no-deps --force-recreate webui
    elif [ "$service" = llm-api ]; then
      compose up -d --no-build --no-deps --force-recreate llm-api
      wait_stage llm-api "$OMNI_LLM_STAGE_ID"
    else
      restart_worker "$service"
    fi
    ;;
  upgrade)
    [ "$#" -eq 2 ] || usage
    upgrade_instance ;;
  pull)
    check_profile
    if [ -n "$service" ]; then validate_service "$service"; compose pull "$service"; else compose pull --ignore-buildable; fi
    ;;
  stop) maintenance_lock; check_profile; check_native_mode; compose down ;;
  ps) check_profile; compose ps -a ;;
  logs) check_profile; if [ -n "$service" ]; then validate_service "$service"; compose logs -f "$service"; else compose logs -f head; fi ;;
  verify)
    check_profile
    if [ "$API_LLM" = 1 ]; then compose exec -T head python -m omniduplex_native.api_worker --check; fi
    compose exec -T head python - < plugins/omniduplex_native/verify_listen_only.py
    compose exec -T head python -c 'import os, urllib.request; print(urllib.request.urlopen("http://127.0.0.1:"+os.environ["OMNI_PORT"]+"/health",timeout=10).status)'
    ;;
  *) usage ;;
esac
 || { echo 'Upgrade requires an immutable image digest in .env.unified' >&2; return 2; }
  [ "${OMNI_IMAGE:-$release}" = "$release" ] || { echo 'OMNI_IMAGE override differs from the persisted release; unset it' >&2; return 2; }
  export OMNI_IMAGE="$release"
  maintenance_lock
  check_profile
  check_native_mode
  check_head_generation
  head_running || { echo 'Upgrade requires a running baseline; recover stopped deployment manually' >&2; return 2; }
  compose config --quiet
  native_services="head asr judge llm talker code2wav"
  if [ "$OMNI_STAGE_PROFILE" = aura ]; then native_services="head asr llm talker code2wav"; fi
  old_head=$(compose ps -q head)
  for stage in $native_services; do
    cid=$(compose ps -a -q "$stage")
    [ -n "$cid" ] && [ "$(printf '%s\n' "$cid" | wc -l)" -eq 1 ] || { echo "Missing or ambiguous container for $stage" >&2; return 1; }
    [ "$(docker inspect --format '{{.State.Status}}' "$cid")" = running ] || { echo "Baseline $stage is not running" >&2; return 1; }
  done
  # Native services share OMNI_IMAGE. Pull by digest before stopping anything.
  compose pull head
  image_id=$(docker image inspect --format '{{.Id}}' "$release")
  printf '%s\n' "$image_id" | grep -Eq '^sha256:[0-9a-f]{64}if [ "$OMNI_STAGE_PROFILE" = aura ] && [ "$service" = aura ]; then service=llm; fi
if [ "$API_LLM" = 1 ] && [ "$service" = llm ]; then service=llm-api; fi
case "${2:-}" in
  config) compose config ;;
  start)
    maintenance_lock
    check_profile
    check_native_mode
    check_head_generation
    if [ "${OMNI_ALLOW_CONCURRENT:-0}" != 1 ]; then
      for p in omniduplex-unified omniduplex-v2 omniduplex-e2e omniduplex-pipecat; do
        if [ -n "$(docker ps -q --filter "label=com.docker.compose.project=$p")" ]; then
          echo "Stop $p before starting the separate stage deployment on the same GPU/ports." >&2
          exit 1
        fi
      done
    fi
    case "${OMNI_PARALLEL_STAGE_INIT:-1}" in 0|1) ;; *) echo 'OMNI_PARALLEL_STAGE_INIT must be 0 or 1' >&2; exit 2 ;; esac
    compose config --quiet
    if ! head_running; then gpu_preflight; fi
    if [ "${OMNI_PARALLEL_STAGE_INIT:-1}" = 1 ]; then
      start_parallel
    else
      # Do not wait for head HTTP health: the head waits for stage registration.
      compose up -d --no-build --no-recreate head
      start_stage asr 0
      if [ "$OMNI_STAGE_PROFILE" != aura ]; then start_stage judge 1; fi
      if [ "$API_LLM" = 1 ]; then start_stage llm-api "$OMNI_LLM_STAGE_ID"; else start_stage llm "$OMNI_LLM_STAGE_ID"; fi
      start_stage talker "$OMNI_TALKER_STAGE_ID"
      start_stage code2wav "$OMNI_CODEC_STAGE_ID"
    fi
    compose up -d --no-build --no-recreate --no-deps webui
    ;;
  restart)
    maintenance_lock
    check_profile
    check_native_mode
    validate_service "$service"
    if [ "$service" = head ]; then
      echo 'Native master owns deployment generation and stage sockets. Restarting head requires a coordinated stop/start; model retention across head restarts is not supported.' >&2
      exit 2
    fi
    if [ "$service" != webui ] && ! head_running; then
      echo 'Head must be running before restarting a stage.' >&2; exit 2
    fi
    if [ "$service" = webui ]; then
      compose up -d --no-build --no-deps --force-recreate webui
    elif [ "$service" = llm-api ]; then
      compose up -d --no-build --no-deps --force-recreate llm-api
      wait_stage llm-api "$OMNI_LLM_STAGE_ID"
    else
      restart_worker "$service"
    fi
    ;;
  pull)
    check_profile
    if [ -n "$service" ]; then validate_service "$service"; compose pull "$service"; else compose pull --ignore-buildable; fi
    ;;
  stop) maintenance_lock; check_profile; check_native_mode; compose down ;;
  ps) check_profile; compose ps -a ;;
  logs) check_profile; if [ -n "$service" ]; then validate_service "$service"; compose logs -f "$service"; else compose logs -f head; fi ;;
  verify)
    check_profile
    if [ "$API_LLM" = 1 ]; then compose exec -T head python -m omniduplex_native.api_worker --check; fi
    compose exec -T head python - < plugins/omniduplex_native/verify_listen_only.py
    compose exec -T head python -c 'import os, urllib.request; print(urllib.request.urlopen("http://127.0.0.1:"+os.environ["OMNI_PORT"]+"/health",timeout=10).status)'
    ;;
  *) usage ;;
esac
 || { echo 'Release image identity unavailable' >&2; return 1; }
  echo 'Release pre-pulled. Stopping the drained native instance; volumes are retained.'
  compose stop $native_services
  for stage in $native_services; do
    cid=$(compose ps -a -q "$stage")
    [ -n "$cid" ] && [ "$(docker inspect --format '{{.State.Running}}' "$cid")" = false ] || { echo "Unable to verify stopped $stage" >&2; return 1; }
  done
  gpu_preflight
  start_parallel upgrade
  new_head=$(compose ps -q head)
  [ -n "$new_head" ] && [ "$new_head" != "$old_head" ] || { echo 'Head generation did not change' >&2; return 1; }
  for stage in $native_services; do
    cid=$(compose ps -a -q "$stage")
    [ -n "$cid" ] && [ "$(printf '%s\n' "$cid" | wc -l)" -eq 1 ] || { echo "Ambiguous recreated $stage" >&2; return 1; }
    [ "$(docker inspect --format '{{.Image}}' "$cid")" = "$image_id" ] || { echo "Release image mismatch for $stage" >&2; return 1; }
    [ "$(docker inspect --format '{{.State.Status}}' "$cid")" = running ] || { echo "$stage not running after upgrade" >&2; return 1; }
  done
  expected=5
  if [ "$OMNI_STAGE_PROFILE" = aura ]; then expected=4; fi
  elapsed=0
  while [ "$elapsed" -lt 120 ]; do
    [ "$(compose ps -q head)" = "$new_head" ] || { echo 'Head generation changed during release verification' >&2; return 1; }
    if compose exec -T head python -c 'import json, os, sys, time, urllib.request
with urllib.request.urlopen("http://127.0.0.1:"+os.environ["OMNI_PORT"]+"/internal/omniduplex/stage-readiness",timeout=3) as r:
    raw=r.read(8193)
assert len(raw)<=8192
d=json.loads(raw)
assert d["version"]==1 and d["warmup_pending"] is False
assert -5<=time.time()-d["sampled_at"]<=15
stages=d["stages"]
assert len(stages)==int(sys.argv[1])
assert all(s["stage_id"]==i and s["mode"]=="coordinator" and 0<s["routable"]<=s["attached"] for i,s in enumerate(stages))' "$expected"; then
      echo 'All native containers use the pinned release and the new Head reports routable stages.'
      echo 'Keep the instance paused; run Console text+audio generation probe before restoring traffic.'
      return 0
    fi
    sleep 2
    elapsed=$((elapsed + 2))
  done
  echo 'Release readiness unverified. Keep maintenance closed and inspect the host; no automatic rollback.' >&2
  return 1
}
service=${3:-}
if [ "$OMNI_STAGE_PROFILE" = aura ] && [ "$service" = aura ]; then service=llm; fi
if [ "$API_LLM" = 1 ] && [ "$service" = llm ]; then service=llm-api; fi
case "${2:-}" in
  config) compose config ;;
  start)
    maintenance_lock
    check_profile
    check_native_mode
    check_head_generation
    if [ "${OMNI_ALLOW_CONCURRENT:-0}" != 1 ]; then
      for p in omniduplex-unified omniduplex-v2 omniduplex-e2e omniduplex-pipecat; do
        if [ -n "$(docker ps -q --filter "label=com.docker.compose.project=$p")" ]; then
          echo "Stop $p before starting the separate stage deployment on the same GPU/ports." >&2
          exit 1
        fi
      done
    fi
    case "${OMNI_PARALLEL_STAGE_INIT:-1}" in 0|1) ;; *) echo 'OMNI_PARALLEL_STAGE_INIT must be 0 or 1' >&2; exit 2 ;; esac
    compose config --quiet
    if ! head_running; then gpu_preflight; fi
    if [ "${OMNI_PARALLEL_STAGE_INIT:-1}" = 1 ]; then
      start_parallel
    else
      # Do not wait for head HTTP health: the head waits for stage registration.
      compose up -d --no-build --no-recreate head
      start_stage asr 0
      if [ "$OMNI_STAGE_PROFILE" != aura ]; then start_stage judge 1; fi
      if [ "$API_LLM" = 1 ]; then start_stage llm-api "$OMNI_LLM_STAGE_ID"; else start_stage llm "$OMNI_LLM_STAGE_ID"; fi
      start_stage talker "$OMNI_TALKER_STAGE_ID"
      start_stage code2wav "$OMNI_CODEC_STAGE_ID"
    fi
    compose up -d --no-build --no-recreate --no-deps webui
    ;;
  restart)
    maintenance_lock
    check_profile
    check_native_mode
    validate_service "$service"
    if [ "$service" = head ]; then
      echo 'Native master owns deployment generation and stage sockets. Restarting head requires a coordinated stop/start; model retention across head restarts is not supported.' >&2
      exit 2
    fi
    if [ "$service" != webui ] && ! head_running; then
      echo 'Head must be running before restarting a stage.' >&2; exit 2
    fi
    if [ "$service" = webui ]; then
      compose up -d --no-build --no-deps --force-recreate webui
    elif [ "$service" = llm-api ]; then
      compose up -d --no-build --no-deps --force-recreate llm-api
      wait_stage llm-api "$OMNI_LLM_STAGE_ID"
    else
      restart_worker "$service"
    fi
    ;;
  pull)
    check_profile
    if [ -n "$service" ]; then validate_service "$service"; compose pull "$service"; else compose pull --ignore-buildable; fi
    ;;
  stop) maintenance_lock; check_profile; check_native_mode; compose down ;;
  ps) check_profile; compose ps -a ;;
  logs) check_profile; if [ -n "$service" ]; then validate_service "$service"; compose logs -f "$service"; else compose logs -f head; fi ;;
  verify)
    check_profile
    if [ "$API_LLM" = 1 ]; then compose exec -T head python -m omniduplex_native.api_worker --check; fi
    compose exec -T head python - < plugins/omniduplex_native/verify_listen_only.py
    compose exec -T head python -c 'import os, urllib.request; print(urllib.request.urlopen("http://127.0.0.1:"+os.environ["OMNI_PORT"]+"/health",timeout=10).status)'
    ;;
  *) usage ;;
esac
