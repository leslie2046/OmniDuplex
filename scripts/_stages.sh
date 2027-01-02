#!/bin/sh
# Native headless stages, with explicit service-level lifecycle operations.
set -eu
verify_head_id=
cd "${OMNI_STAGE_DEPLOY_DIR:-$(dirname "$0")/..}"
[ -f .env.pipeline ] || { echo 'cp .env.pipeline.example .env.pipeline first' >&2; exit 2; }
usage() {
  echo 'Usage: sh scripts/pipeline.sh {cascade|cascade_judge_9b} {config|start|stop|ps|logs [service]|pull [service]|restart service|upgrade|verify|api-status [llm-api|asr-api|tts-api]}' >&2
  exit 2
}
OMNI_STAGE_PROFILE=${1:-}
case "$OMNI_STAGE_PROFILE" in
  cascade|cascade_judge_9b) ;;
  *) usage ;;
esac
OMNI_LLM_STAGE_ID=2
OMNI_TALKER_STAGE_ID=3
OMNI_CODEC_STAGE_ID=4
OMNI_API_TTS_STAGE_ID=5
API_LLM=0
# Never source the environment file as executable shell. Read literal KEY=value lines only.
pipeline_setting() {
  key=$1; fallback=$2
  line=$(grep "^$key=" .env.pipeline || true)
  if [ -n "$line" ]; then printf '%s' "${line#*=}"; else printf '%s' "$fallback"; fi
}
OMNI_LOCAL_ASR_MODEL=${OMNI_LOCAL_ASR_MODEL-$(pipeline_setting OMNI_LOCAL_ASR_MODEL Qwen/Qwen3-ASR-0.6B)}
OMNI_LOCAL_TTS_MODEL=${OMNI_LOCAL_TTS_MODEL-$(pipeline_setting OMNI_LOCAL_TTS_MODEL Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice)}
case "$OMNI_LOCAL_ASR_MODEL" in Qwen/Qwen3-ASR-0.6B|Qwen/Qwen3-ASR-1.7B) ;; *) echo "Unsupported OMNI_LOCAL_ASR_MODEL" >&2; exit 2 ;; esac
case "$OMNI_LOCAL_TTS_MODEL" in Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice|Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice) ;; *) echo "Unsupported OMNI_LOCAL_TTS_MODEL" >&2; exit 2 ;; esac
export OMNI_LOCAL_ASR_MODEL OMNI_LOCAL_TTS_MODEL
OMNI_STAGE_MODEL=$OMNI_LOCAL_ASR_MODEL
OMNIDUPLEX_SHARED_LLM=0
OMNI_ASR_API_ENABLED=0
if [ "$OMNI_STAGE_PROFILE" = cascade ]; then
  # Both APP types share the same native YAML, GPU inventory and labels.
  OMNI_STAGE_PROFILE=cascade_judge_9b
  OMNIDUPLEX_SHARED_LLM=1
  OMNI_ASR_API_ENABLED=1
  OMNI_TTS_API_ENABLED=1
  API_LLM=1
  export OMNI_EXPERIMENTAL_CASCADE=1
fi
export OMNIDUPLEX_SHARED_LLM
OMNI_SPLIT_API_WORKER=$API_LLM
export OMNI_SPLIT_API_WORKER OMNI_ASR_API_ENABLED
OMNI_TTS_API_ENABLED=${OMNI_TTS_API_ENABLED:-$(sed -n 's/^OMNI_TTS_API_ENABLED=//p' .env.pipeline)}
OMNI_TTS_API_ENABLED=${OMNI_TTS_API_ENABLED:-0}
case "$OMNI_TTS_API_ENABLED" in 0|1) ;; *) echo 'OMNI_TTS_API_ENABLED must be 0 or 1' >&2; exit 2 ;; esac
export OMNI_TTS_API_ENABLED
export OMNI_STAGE_PROFILE OMNI_STAGE_MODEL OMNI_LLM_STAGE_ID OMNI_TALKER_STAGE_ID OMNI_CODEC_STAGE_ID
PROJECT=${OMNI_PROJECT:-omniduplex-stages}
printf "%s\n" "$PROJECT" | grep -Eq "^[a-z0-9][a-z0-9_-]{0,63}$" || exit 2
OMNI_CAPACITY_PROJECT="$PROJECT"
OMNI_CAPACITY_PROFILE="$OMNI_STAGE_PROFILE"
if [ "$OMNIDUPLEX_SHARED_LLM" = 1 ]; then OMNI_CAPACITY_PROFILE=cascade_shared; fi
export OMNI_CAPACITY_PROJECT OMNI_CAPACITY_PROFILE
if [ "${OMNI_EXTERNAL_RUNTIME:-0}" != 0 ]; then
  echo 'Experimental external runtime was removed; use native headless deployment.' >&2
  exit 2
fi
# Only allow a fixed list of Stage services. Never inherit unrelated Compose
# profiles that might start a second Head or duplicate a remote Worker.
if grep -E '^[[:space:]]*(export[[:space:]]+)?OMNI_((NATIVE|ASR)_(ROLE|HEAD_IP|WORKER_IP)|REMOTE_STAGES)([[:space:]]|=|$)' .env.pipeline |
    grep -Evq '^OMNI_((NATIVE|ASR)_(ROLE|HEAD_IP|WORKER_IP)|REMOTE_STAGES)='; then
  echo 'Use exact KEY=value lines for Stage placement in .env.pipeline.' >&2
  exit 2
fi
OMNI_NATIVE_ROLE=${OMNI_NATIVE_ROLE-$(pipeline_setting OMNI_NATIVE_ROLE '')}
OMNI_NATIVE_HEAD_IP=${OMNI_NATIVE_HEAD_IP-$(pipeline_setting OMNI_NATIVE_HEAD_IP '')}
OMNI_NATIVE_WORKER_IP=${OMNI_NATIVE_WORKER_IP-$(pipeline_setting OMNI_NATIVE_WORKER_IP '')}
OMNI_REMOTE_STAGES=${OMNI_REMOTE_STAGES-$(pipeline_setting OMNI_REMOTE_STAGES '')}
# Accept the ASR-only preview as a complete configuration, never a partial mix.
legacy_role=${OMNI_ASR_ROLE-$(pipeline_setting OMNI_ASR_ROLE '')}
legacy_head=${OMNI_ASR_HEAD_IP-$(pipeline_setting OMNI_ASR_HEAD_IP '')}
legacy_worker=${OMNI_ASR_WORKER_IP-$(pipeline_setting OMNI_ASR_WORKER_IP '')}
if [ -n "$legacy_role$legacy_head$legacy_worker" ]; then
  [ -z "$OMNI_NATIVE_ROLE$OMNI_NATIVE_HEAD_IP$OMNI_NATIVE_WORKER_IP$OMNI_REMOTE_STAGES" ] || {
    echo 'Use either Native Stage placement or the ASR-only preview settings.' >&2; exit 2; }
  OMNI_NATIVE_ROLE=$legacy_role
  OMNI_NATIVE_HEAD_IP=$legacy_head
  OMNI_NATIVE_WORKER_IP=$legacy_worker
  if [ "$legacy_role" != local ]; then OMNI_REMOTE_STAGES=asr; fi
fi
OMNI_NATIVE_ROLE=${OMNI_NATIVE_ROLE:-local}
placement=
remote_services=
case "$OMNI_NATIVE_ROLE" in
  local)
    [ -z "$OMNI_NATIVE_HEAD_IP$OMNI_NATIVE_WORKER_IP$OMNI_REMOTE_STAGES" ] || {
      echo 'Remote stages require OMNI_NATIVE_ROLE=head or worker' >&2; exit 2; } ;;
  head|worker)
    [ "$OMNIDUPLEX_SHARED_LLM" = 1 ] || { echo 'Remote stages require cascade' >&2; exit 2; }
    OMNI_MASTER_PORT=${OMNI_MASTER_PORT-$(pipeline_setting OMNI_MASTER_PORT 29580)}
    export OMNI_NATIVE_ROLE OMNI_NATIVE_HEAD_IP OMNI_NATIVE_WORKER_IP OMNI_REMOTE_STAGES OMNI_MASTER_PORT COMPOSE_PROFILES=
    python3 plugins/omniduplex_native/remote_stages.py validate || exit 2
    # Validation above accepts only asr, llm and asr,llm.
    remote_services=$(printf '%s' "$OMNI_REMOTE_STAGES" | tr ',' ' ')
    placement="$OMNI_NATIVE_ROLE:$OMNI_NATIVE_HEAD_IP:$OMNI_NATIVE_WORKER_IP:$OMNI_MASTER_PORT:$OMNI_LOCAL_ASR_MODEL:$OMNI_REMOTE_STAGES"
    case "${2:-}" in
      upgrade|upgrade-images) echo 'Drain and stop both hosts before upgrading a split deployment.' >&2; exit 2 ;;
    esac ;;
  *) echo 'OMNI_NATIVE_ROLE must be local, head or worker' >&2; exit 2 ;;
esac
is_remote() {
  case " $remote_services " in *" $1 "*) return 0 ;; *) return 1 ;; esac
}
compose() {
  if [ "$OMNI_NATIVE_ROLE" = worker ]; then
    for stage in $remote_services; do set -- --profile "local-$stage" "$@"; done
  else
    if [ "$API_LLM" = 1 ]; then set -- --profile api-llm "$@"; fi
    if ! is_remote llm; then set -- --profile local-llm "$@"; fi
    if [ "$OMNI_NATIVE_ROLE" = head ] && ! is_remote asr; then set -- --profile local-asr "$@"; fi
    set -- --profile judged "$@"
    if [ "$OMNI_ASR_API_ENABLED" = 1 ]; then set -- --profile api-asr "$@"; fi
    set -- --profile local-tts "$@"
    if [ "$OMNI_TTS_API_ENABLED" = 1 ]; then set -- --profile api-tts "$@"; fi
  fi
  if [ "$OMNI_NATIVE_ROLE" != local ]; then set -- -f docker-compose.remote-stages.yml "$@"; fi
  docker compose --env-file .env.pipeline -p "$PROJECT" -f docker-compose.stages.yml "$@"
}
validate_service() {
  if [ "$OMNI_NATIVE_ROLE" = head ] && is_remote "$1"; then
    echo "Manage $1 on the worker host." >&2; exit 2
  fi
  case "$1" in
    head|asr|llm|webui|talker|code2wav) ;;
    tts-api) [ "$OMNI_TTS_API_ENABLED" = 1 ] || { echo 'Set OMNI_TTS_API_ENABLED=1 to use the tts-api worker.' >&2; exit 2; } ;;
    judge) ;;
    llm-api) [ "$API_LLM" = 1 ] || { echo 'The llm-api worker requires the cascade command.' >&2; exit 2; } ;;
    asr-api) [ "$API_LLM" = 1 ] && [ "$OMNI_ASR_API_ENABLED" = 1 ] || { echo 'The asr-api worker requires the cascade command.' >&2; exit 2; } ;;
    *) usage ;;
  esac
}
check_profile() {
  containers=$(docker ps -aq --filter "label=com.docker.compose.project=$PROJECT")
  for id in $containers; do
    actual_placement=$(docker inspect --format '{{ or (index .Config.Labels "io.omniduplex.native-placement") (index .Config.Labels "io.omniduplex.asr-placement") }}' "$id")
    if [ "$actual_placement" = "<no value>" ]; then actual_placement=; fi
    if [ "$actual_placement" != "$placement" ]; then
      echo 'Stage placement changed. Stop with the original configuration before switching.' >&2
      exit 2
    fi
    actual=$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.stage-profile" }}' "$id")
    if [ "$actual" = cascade_judge_9b ]; then
      mode=$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.shared-llm" }}' "$id")
      case "$mode" in ""|"<no value>") mode=0 ;; esac
      if [ "$mode" != "$OMNIDUPLEX_SHARED_LLM" ]; then
        echo "Shared and local profiles cannot reuse a running generation. Stop the original profile first." >&2
        exit 2
      fi
    fi
    if [ "$actual" != "$OMNI_STAGE_PROFILE" ]; then
      echo "Existing stage deployment uses $actual; stop it with its original deployment files before switching." >&2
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
  if head_running; then
    current_head=$(compose ps -q head)
    actual_asr_model=$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.local-asr-model" }}' "$current_head")
    actual_tts_model=$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.local-tts-model" }}' "$current_head")
    if [ "$actual_asr_model" != "$OMNI_LOCAL_ASR_MODEL" ] || [ "$actual_tts_model" != "$OMNI_LOCAL_TTS_MODEL" ]; then
      echo 'Local speech model selection changed. Drain and stop/start the complete cascade.' >&2
      exit 2
    fi
    actual_tts=$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.api-tts" }}' "$current_head")
    case "$actual_tts" in ""|"<no value>") actual_tts=0 ;; esac
    if [ "$actual_tts" != "$OMNI_TTS_API_ENABLED" ]; then
      echo 'API TTS changes the native stage topology. Drain and stop/start the cascade.' >&2
      exit 2
    fi
    if [ "$OMNI_TTS_API_ENABLED" = 1 ] &&
        [ "$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.api-tts-topology" }}' "$current_head")" != shared ]; then
      echo 'Head uses the previous API-only TTS topology. Drain and stop/start the cascade with the updated image.' >&2
      exit 2
    fi
  fi
  if [ "$API_LLM" = 1 ] && head_running; then
    current_head=$(compose ps -q head)
    if [ "$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.api-worker" }}' "$current_head")" != 1 ]; then
      echo 'Head still uses the previous in-process API stage. Run stop then start with the updated image.' >&2
      exit 2
    fi
    actual_asr=$(docker inspect --format '{{ index .Config.Labels "io.omniduplex.api-asr" }}' "$current_head")
    [ -n "$actual_asr" ] && [ "$actual_asr" != "<no value>" ] || actual_asr=0
    if [ "$actual_asr" != "$OMNI_ASR_API_ENABLED" ]; then
      echo 'API ASR enablement changed. Drain and stop/start the API cascade before changing it.' >&2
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
          if [ "$service" = llm-api ] || [ "$service" = asr-api ] || [ "$service" = tts-api ]; then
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
  workers=judge
  if ! is_remote asr; then workers="asr $workers"; fi
  if ! is_remote llm; then workers="$workers llm"; fi
  if [ "$OMNIDUPLEX_SHARED_LLM" = 1 ]; then workers="$workers llm-api"; fi
  workers="$workers talker code2wav"
  if [ "$OMNI_TTS_API_ENABLED" = 1 ]; then workers="$workers tts-api"; fi
  if [ "$OMNI_ASR_API_ENABLED" = 1 ]; then workers="$workers asr-api"; fi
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
          if [ "$worker" = llm-api ] || [ "$worker" = asr-api ] || [ "$worker" = tts-api ]; then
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
      if [ "$OMNI_NATIVE_ROLE" = local ]; then echo 'All model stages ready'; fi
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
  if [ "${OMNI_STAGE_LOCK_READONLY:-0}" = 1 ]; then
    [ -f "$lock_file" ] && [ ! -L "$lock_file" ] || { echo "Invalid maintenance lock file" >&2; exit 2; }
    exec 9< "$lock_file"
  else
    (umask 022; touch "$lock_file")
    [ -f "$lock_file" ] && [ ! -L "$lock_file" ] || { echo "Invalid maintenance lock file" >&2; exit 2; }
    chmod a+r "$lock_file"
    exec 9>> "$lock_file"
  fi
  flock -n 9 || { echo 'Another stage maintenance operation is running' >&2; exit 2; }
}
stage_id_for() {
  case "$1" in
    asr|asr-api) echo 0 ;;
    judge) echo 1 ;;
    llm|llm-api) echo "$OMNI_LLM_STAGE_ID" ;;
    talker) echo "$OMNI_TALKER_STAGE_ID" ;;
    tts-api) echo "$OMNI_API_TTS_STAGE_ID" ;;
    code2wav) echo "$OMNI_CODEC_STAGE_ID" ;;
  esac
}
head_generation() {
  docker inspect --format '{{.Id}} {{.State.StartedAt}} {{.State.Running}}' "$1"
}
check_generation() {
  [ "$(compose ps -q head)" = "$head_id" ] &&
    [ "$(head_generation "$head_id")" = "$generation" ] || {
      echo "Head generation changed during ${1:-worker restart}" >&2
      return 1
    }
}
head_exec() {
  if [ -n "${verify_head_id:-}" ]; then
    docker exec -i "$verify_head_id" "$@"
  else
    compose exec -T head "$@"
  fi
}
worker_routable() {
  head_exec python -c 'import json, os, sys, time, urllib.request
with urllib.request.urlopen("http://127.0.0.1:"+os.environ["OMNI_PORT"]+"/internal/omniduplex/stage-readiness",timeout=3) as r:
    data=json.loads(r.read(8193))
sid=int(sys.argv[1])
s=data["stages"][sid]
assert data["version"]==1 and data["warmup_pending"] is False and -5<=time.time()-data["sampled_at"]<=15
assert s["stage_id"]==sid and s["mode"]==sys.argv[2] and 0<s["routable"]<=s["attached"]' "$1" "${2:-coordinator}"
}
restart_worker() {
  target=$1
  sid=$(stage_id_for "$target")
  head_id=$(compose ps -q head)
  [ -n "$head_id" ] || { echo 'Head is not running' >&2; return 1; }
  generation=$(head_generation "$head_id")
  case "$generation" in *" true") ;; *) echo 'Head generation unavailable' >&2; return 1 ;; esac
  # Fresh log boundary: replica IDs are auto-assigned by the native master and
  # are NOT necessarily zero after a worker restart.
  since=$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)
  echo "Restarting only $target (stage $sid); disconnect active sessions first."
  compose up -d --no-build --no-deps --force-recreate "$target"
  elapsed=0
  timeout=${OMNI_STAGE_WAIT_SECONDS:-1200}
  while [ "$elapsed" -lt "$timeout" ]; do
    check_generation || return 1
    worker_id=$(compose ps -a -q "$target")
    if [ -n "$worker_id" ]; then
      state=$(docker inspect --format '{{.State.Status}}' "$worker_id")
      case "$state" in
        exited|dead)
          echo "Stage $target failed ($state)" >&2
          compose logs --tail 100 "$target" >&2
          return 1 ;;
        running)
          if docker logs --since "$since" "$head_id" 2>&1 | grep -Eq "\\[MembershipController\\] attached remote replica stage=$sid replica=[0-9]+ addr=" && worker_routable "$sid"; then
            check_generation || return 1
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
# deployment image in .env.pipeline; mutable tags and conflicting overrides
# are intentionally rejected.
upgrade_instance() {
  [ "$API_LLM" = 0 ] || { echo 'API cascade upgrade is not supported by this command' >&2; return 2; }
  [ "${OMNI_CONFIRM_DRAINED:-0}" = 1 ] || { echo 'Pause and drain this instance in Console first; confirm direct clients are disconnected' >&2; return 2; }
  [ "$(grep -c '^OMNI_IMAGE=' .env.pipeline || true)" = 1 ] || { echo 'Set exactly one OMNI_IMAGE=repository@sha256:digest line in .env.pipeline' >&2; return 2; }
  release=$(sed -n 's/^OMNI_IMAGE=//p' .env.pipeline)
  printf '%s\n' "$release" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}$' || { echo 'Upgrade requires an immutable image digest in .env.pipeline' >&2; return 2; }
  [ "${OMNI_IMAGE:-$release}" = "$release" ] || { echo 'OMNI_IMAGE override differs from the persisted release; unset it' >&2; return 2; }
  export OMNI_IMAGE="$release"
  maintenance_lock
  # Bind the approved release and old Head generation under the same host
  # lock used by ordinary maintenance. These are internal Agent arguments.
  if [ -n "${OMNI_EXPECTED_RELEASE_REF:-}" ]; then
    [ "$(printf 'release:%s' "$release" | sha256sum | cut -d' ' -f1)" = "$OMNI_EXPECTED_RELEASE_REF" ] || { echo 'Release changed' >&2; return 2; }
    [ "$(sed -n 's/^OMNI_IMAGE=//p' .env.pipeline)" = "$release" ] || { echo 'Persisted release changed' >&2; return 2; }
  fi
  check_profile
  check_native_mode
  check_head_generation
  head_running || { echo 'Upgrade requires a running baseline; recover stopped deployment manually' >&2; return 2; }
  compose config --quiet
  native_services="head asr judge llm talker code2wav"
  if [ "$OMNI_TTS_API_ENABLED" = 1 ]; then native_services="$native_services tts-api"; fi
  old_head=$(compose ps -q head)
  if [ -n "${OMNI_EXPECTED_HEAD_ID:-}" ]; then
    [ "$(docker inspect --format '{{.Id}}' "$old_head")" = "$OMNI_EXPECTED_HEAD_ID" ] || { echo 'Head identity changed' >&2; return 2; }
    [ "$(docker inspect --format '{{.State.StartedAt}}' "$old_head")" = "$OMNI_EXPECTED_HEAD_STARTED_AT" ] || { echo 'Head generation changed' >&2; return 2; }
  fi
  for stage in $native_services; do
    cid=$(compose ps -a -q "$stage")
    [ -n "$cid" ] && [ "$(printf '%s\n' "$cid" | wc -l)" -eq 1 ] || { echo "Missing or ambiguous container for $stage" >&2; return 1; }
    [ "$(docker inspect --format '{{.State.Status}}' "$cid")" = running ] || { echo "Baseline $stage is not running" >&2; return 1; }
  done
  # Native services share OMNI_IMAGE. Pull by digest before stopping anything.
  if [ "${OMNI_RELEASE_PREPULLED:-0}" != 1 ]; then compose pull head; fi
  image_id=$(docker image inspect --format '{{.Id}}' "$release")
  printf '%s\n' "$image_id" | grep -Eq '^sha256:[0-9a-f]{64}$' || { echo 'Release image identity unavailable' >&2; return 1; }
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
  if [ "$OMNI_TTS_API_ENABLED" = 1 ]; then expected=$((expected + 1)); fi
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
assert all(s["stage_id"]==i and s["mode"]==("local" if sys.argv[2]=="1" and i==int(sys.argv[3]) else "coordinator") and 0<s["routable"]<=s["attached"] for i,s in enumerate(stages))' "$expected" "$OMNI_TTS_API_ENABLED" "$OMNI_API_TTS_STAGE_ID"; then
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
start_instance() {
  if [ "$OMNI_NATIVE_ROLE" != local ]; then
    # The route check must describe the machine that will bind the sockets.
    endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
    case "$endpoint" in unix://*) ;; *) echo 'Remote placement requires local Docker on each host.' >&2; exit 2 ;; esac
    case "${DOCKER_HOST:-}" in ""|unix://*) ;; *) echo 'Remote DOCKER_HOST is unsupported.' >&2; exit 2 ;; esac
    python3 plugins/omniduplex_native/remote_stages.py network
  fi
  if [ "$OMNI_NATIVE_ROLE" != worker ]; then check_head_generation; fi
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
  if [ "$OMNI_NATIVE_ROLE" = worker ]; then
    gpu_preflight
    compose up -d --no-build --no-recreate --no-deps $remote_services
    echo "Started $remote_services. Run verify here and on the Head to check readiness."
    return
  fi
  if ! head_running; then gpu_preflight; fi
  if [ "${OMNI_PARALLEL_STAGE_INIT:-1}" = 1 ]; then
    start_parallel
  else
    # Do not wait for head HTTP health: the head waits for stage registration.
    compose up -d --no-build --no-recreate head
    if ! is_remote asr; then start_stage asr 0; fi
    if [ "$OMNI_ASR_API_ENABLED" = 1 ]; then start_stage asr-api 0; fi
    start_stage judge 1
    if ! is_remote llm; then start_stage llm "$OMNI_LLM_STAGE_ID"; fi
    if [ "$API_LLM" = 1 ]; then start_stage llm-api "$OMNI_LLM_STAGE_ID"; fi
    start_stage talker "$OMNI_TALKER_STAGE_ID"
    start_stage code2wav "$OMNI_CODEC_STAGE_ID"
    if [ "$OMNI_TTS_API_ENABLED" = 1 ]; then start_stage tts-api "$OMNI_API_TTS_STAGE_ID"; fi
  fi
  if [ "$OMNI_NATIVE_ROLE" = head ]; then
    head_id=$(compose ps -q head)
    generation=$(head_generation "$head_id")
    echo 'Waiting for all local and remote stages to be routable on this Head.'
    python3 scripts/wait_head_http.py "$PROJECT" "$generation" --stages 6 --wait-seconds "${OMNI_STAGE_WAIT_SECONDS:-1200}"
    check_generation startup
  fi
  compose up -d --no-build --no-recreate --no-deps webui
}

service=${3:-}
if [ "$OMNI_NATIVE_ROLE" = worker ]; then
  case "${2:-}" in
    config|start|stop|ps) [ "$#" -eq 2 ] || usage ;;
    logs|pull)
      [ "$#" -le 3 ] || usage
      targets=$remote_services
      if [ -n "$service" ]; then is_remote "$service" || usage; targets=$service; fi
      check_profile
      if [ "$2" = logs ]; then compose logs -f $targets; else compose pull $targets; fi
      exit 0 ;;
    verify)
      [ "$#" -eq 2 ] || usage
      check_profile
      for target in $remote_services; do
        compose exec -T "$target" python -m omniduplex_native.remote_stages verify "$target"
      done
      exit 0 ;;
    *) echo "Worker host supports only config, start, verify, ps, logs, pull and stop for $remote_services." >&2; exit 2 ;;
  esac
fi
case "${2:-}" in
  config) compose config ;;
  start)
    maintenance_lock
    check_profile
    check_native_mode
    start_instance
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
      check_head_generation
      head_id=$(compose ps -q head)
      generation=$(head_generation "$head_id")
      compose up -d --no-build --no-deps --force-recreate llm-api
      wait_stage llm-api "$OMNI_LLM_STAGE_ID"
      check_generation
    elif [ "$service" = asr-api ]; then
      check_head_generation
      compose up -d --no-build --no-deps --force-recreate asr-api
      wait_stage asr-api 0
    elif [ "$service" = tts-api ]; then
      check_head_generation
      head_id=$(compose ps -q head)
      generation=$(head_generation "$head_id")
      compose up -d --no-build --no-deps --force-recreate tts-api
      wait_stage tts-api "$OMNI_API_TTS_STAGE_ID"
      check_generation
    else
      capacity_plan=null
      if [ -e "deploy/native/capacity-state/$PROJECT.json" ]; then
        capacity_plan=$(python3 scripts/stage_capacity.py plan "$PROJECT" "$OMNI_CAPACITY_PROFILE" "$OMNI_STAGE_PROFILE" "$PWD/deploy/native/capacity-state" "$service") || exit 2
      fi
      restart_worker "$service"
      if [ "$capacity_plan" != null ]; then
        python3 scripts/stage_capacity.py verify "$PROJECT" "$OMNI_CAPACITY_PROFILE" "$OMNI_STAGE_PROFILE" "$PWD/deploy/native/capacity-state" "$capacity_plan" || {
          echo 'Stage restarted but capacity was not proven; keep maintenance closed.' >&2; exit 2; }
      fi
    fi
    ;;
  upgrade)
    [ "$#" -eq 2 ] || usage
    upgrade_instance ;;
  upgrade-images)
    [ "$#" -eq 2 ] || usage
    maintenance_lock
    check_profile
    check_native_mode
    config=$(compose config --format json)
    compose pull --ignore-buildable
    updated=$(printf '%s\n' "$config" | python3 scripts/image_upgrade.py)
    [ "$updated" = yes ] || exit 0
    compose down
    start_instance
    ;;
  pull)
    check_profile
    if [ -n "$service" ]; then validate_service "$service"; compose pull "$service"; else compose pull --ignore-buildable; fi
    ;;
  stop) maintenance_lock; check_profile; check_native_mode; compose down ;;
  ps) check_profile; compose ps -a ;;
  logs) check_profile; if [ -n "$service" ]; then validate_service "$service"; compose logs -f "$service"; else compose logs -f head; fi ;;
  api-status)
    [ "$API_LLM" = 1 ] || [ "$OMNI_TTS_API_ENABLED" = 1 ] || { echo 'No API worker is enabled.' >&2; exit 2; }
    check_profile
    case "$service" in
      "") ;;
      llm-api|asr-api|tts-api) validate_service "$service" ;;
      *) usage ;;
    esac
    failed=0
    if [ "$service" = llm-api ] || { [ -z "$service" ] && [ "$API_LLM" = 1 ]; }; then
      echo 'LLM API Worker:'
      compose exec -T llm-api python -m omniduplex_native.api_worker --status || failed=1
    fi
    if [ "$service" = asr-api ] || { [ -z "$service" ] && [ "$OMNI_ASR_API_ENABLED" = 1 ]; }; then
      echo 'ASR API Worker:'
      compose exec -T asr-api python -m omniduplex_native.api_asr_worker --status || failed=1
    fi
    if [ "$service" = tts-api ] || { [ -z "$service" ] && [ "$OMNI_TTS_API_ENABLED" = 1 ]; }; then
      echo 'TTS API Worker:'
      compose exec -T tts-api python -m omniduplex_native.api_tts_worker --status || failed=1
    fi
    exit "$failed"
    ;;
  verify)
    # Registered workers can precede the Head's HTTP listener.
    # Pin the actual generation before waiting or reading any Stage state.
    check_profile
    check_head_generation
    head_id=$(compose ps -q head)
    [ -n "$head_id" ] || { echo 'Head is not running' >&2; exit 1; }
    generation=$(head_generation "$head_id")
    python3 scripts/wait_head_http.py "$PROJECT" "$generation"
    check_generation verification
    verify_head_id=${generation%% *}
    if [ "$OMNIDUPLEX_SHARED_LLM" = 1 ] || [ "$OMNI_TTS_API_ENABLED" = 1 ]; then
      expected=$((5 + OMNI_TTS_API_ENABLED))
      python3 scripts/wait_head_http.py "$PROJECT" "$generation" --stages "$expected"
      check_generation verification
    fi
    if [ "$API_LLM" = 1 ]; then head_exec python -m omniduplex_native.api_worker --check; fi
    if [ "$OMNI_ASR_API_ENABLED" = 1 ]; then head_exec python -m omniduplex_native.api_asr_worker --check; fi
    if [ "$OMNI_TTS_API_ENABLED" = 1 ]; then head_exec python -m omniduplex_native.api_tts_worker --check; fi
    head_exec python - < plugins/omniduplex_native/verify_listen_only.py
    head_exec python -c 'import os, urllib.request; print(urllib.request.urlopen("http://127.0.0.1:"+os.environ["OMNI_PORT"]+"/health",timeout=10).status)'
    check_generation verification
    ;;
  *) usage ;;
esac
