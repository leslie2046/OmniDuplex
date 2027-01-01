#!/bin/sh
# Mock Docker: check service-level lifecycle command construction without GPU.
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
mkdir -p "$tmp/scripts" "$tmp/bin"
cp scripts/pipeline.sh scripts/_stages.sh scripts/_unified.sh scripts/_node_agent.sh scripts/image_upgrade.py scripts/prepare_capacity_state.py scripts/wait_head_http.py "$tmp/scripts/"
mkdir -p "$tmp/plugins/omniduplex_native"
cp plugins/omniduplex_native/remote_stages.py plugins/omniduplex_native/verify_listen_only.py "$tmp/plugins/omniduplex_native/"
touch "$tmp/.env.pipeline"
cat > "$tmp/bin/docker" <<'MOCK'
#!/bin/sh
printf '%s\n' "$*" >> "$DOCKER_LOG"
services="asr judge llm talker code2wav"
if [ "${OMNIDUPLEX_SHARED_LLM:-0}" = 1 ]; then services="asr judge llm llm-api talker code2wav"; fi
if [ "${OMNI_ASR_API_ENABLED:-0}" = 1 ]; then services="$services asr-api"; fi
if [ "${OMNI_TTS_API_ENABLED:-0}" = 1 ]; then
  services="$services tts-api"
fi
case "$*" in
  "ps -aq --filter label=com.docker.compose.project=omniduplex-stages")
    if [ "${MOCK_OLD_ROLE:-0}" = 1 ]; then echo old-container; fi ;;
  "context inspect --format "*) echo unix:///var/run/docker.sock ;;
  *"io.omniduplex.asr-placement"*) echo old-placement ;;
  *"config --images") echo node-agent-fixture:latest ;;
  *"config --format json")
    case "$*" in
      *"-p omniduplex-unified "*) project=omniduplex-unified service=omni ;;
      *"-p omniduplex-node-agent "*) project=omniduplex-node-agent service=agent ;;
      *) project=omniduplex-stages service=head ;;
    esac
    printf '{"name":"%s","services":{"%s":{"image":"registry.test/omniduplex:mutable"}}}\n' "$project" "$service" ;;
  "ps -a --no-trunc --filter label=com.docker.compose.project="*)
    case "$5" in
      *omniduplex-unified) service=omni ;;
      *omniduplex-node-agent) service=agent ;;
      *) service=head ;;
    esac
    printf 'existing-container\t%s\tFalse\n' "$service" ;;
  "container inspect --format {{.Image}} existing-container") printf 'sha256:%064d\n' "${MOCK_DEPLOYED_IMAGE:-1}" ;;
  *"pull --ignore-buildable"|*" pull") [ "${MOCK_PULL_FAIL:-0}" != 1 ] ;;
  "inspect --format "*State.StartedAt*)
    if [ "${MOCK_CHANGED:-0}" = 1 ] && grep -q 'force-recreate llm' "$DOCKER_LOG"; then echo 'head-id new true'; else echo 'head-id old true'; fi ;;
  *"ps -a -q "*) echo "worker-${*##* }" ;;
  *"ps -q head")
    if grep -q "up -d --no-build --pull never --force-recreate" "$DOCKER_LOG"; then echo head-new; else echo head-id; fi ;;
  "ps -a --filter label=com.docker.compose.project=omniduplex-stages --format "*)
    for service in $services; do echo "worker-$service $service"; done ;;
  "inspect --format {{.State.Health.Status}} worker-"*) echo healthy ;;
  "inspect --format "*io.omniduplex.api-worker*) echo 1 ;;
  "inspect --format "*io.omniduplex.api-asr*) echo "${MOCK_HEAD_ASR:-${OMNI_ASR_API_ENABLED:-0}}" ;;
  "inspect --format "*io.omniduplex.local-asr-model*) echo "${MOCK_HEAD_LOCAL_ASR:-$OMNI_LOCAL_ASR_MODEL}" ;;
  "inspect --format "*io.omniduplex.local-tts-model*) echo "${MOCK_HEAD_LOCAL_TTS:-$OMNI_LOCAL_TTS_MODEL}" ;;
  "inspect --format "*io.omniduplex.api-tts-topology*) echo "${MOCK_HEAD_TTS_TOPOLOGY:-shared}" ;;
  "inspect --format "*io.omniduplex.api-tts*) echo "${MOCK_HEAD_TTS:-${OMNI_TTS_API_ENABLED:-0}}" ;;
  "inspect --format "*'{{.State.Health.Status}}'*)
    for service in $services; do
      if [ "${MOCK_EXIT:-}" = "$service" ]; then echo "$service exited"
      elif [ "$service" = llm-api ] || [ "$service" = asr-api ] || [ "$service" = tts-api ]; then echo "$service running healthy"
      else echo "$service running"; fi
    done ;;
  "logs --since "*head-id)
    if [ "${MOCK_FAIL:-0}" != 1 ]; then
      echo "[MembershipController] attached remote replica stage=2 replica=7 addr=tcp://127.0.0.1:12345"
    fi ;;
  "image inspect --format {{.Id}} "*) printf 'sha256:%064d\n' 1 ;;
  "inspect --format {{.Image}} "*)
    if [ "${MOCK_IMAGE_MISMATCH:-0}" = 1 ]; then printf 'sha256:%064d\n' 2; else printf 'sha256:%064d\n' 1; fi ;;
  "inspect --format {{.State.Running}} "*) echo false ;;
  *"pull head") [ "${MOCK_PULL_FAIL:-0}" != 1 ] ;;
  *"from omniduplex_native.inference_capacity import configured,native_targets"*) printf "%s\n" "${MOCK_NATIVE_TARGETS:-}" ;;
  *"native_loaded_matches"*) exit "${MOCK_NATIVE_MISMATCH:-0}" ;;
  "ps -q --no-trunc --filter label=com.docker.compose.project=omniduplex-stages --filter label=com.docker.compose.service=head") echo head-id ;;
  "exec head-id python -c "*"/internal/omniduplex/stage-readiness"*)
    blocked=0
    if [ "${MOCK_STAGE_UNROUTABLE_ONCE:-0}" = 1 ] && [ "$(grep -c '/internal/omniduplex/stage-readiness' "$DOCKER_LOG")" -eq 1 ]; then blocked=1; fi
    python3 -c 'import json,os,sys,time
bad,blocked=map(int,sys.argv[1:])
print(json.dumps({"version":1,"sampled_at":time.time(),"warmup_pending":False,
 "stages":[{"stage_id":i,"mode":"coordinator" if i<5 or bad else "local",
            "attached":1,"routable":0 if (blocked and i==5) or (i==0 and os.getenv("MOCK_NO_ASR")) or (i==2 and os.getenv("MOCK_NO_LLM")) else 1} for i in range(6)]}))' "${MOCK_UNROUTABLE:-0}" "$blocked" ;;
  "exec head-id python -c "*)
    if [ "${MOCK_HEAD_REFUSED_ONCE:-0}" = 1 ] && [ "$(grep -c '^exec head-id python -c ' "$DOCKER_LOG")" -eq 1 ]; then exit 75; fi ;;
  "exec -i head-id python -c "*"/internal/omniduplex/stage-readiness"*) exit "${MOCK_UNROUTABLE:-0}" ;;
  *"exec -T head python -c "*) exit "${MOCK_UNROUTABLE:-0}" ;;
  "inspect --format {{.State.Status}} worker-"*)
    if [ "${MOCK_EXIT:-}" = "${*##*worker-}" ]; then echo exited; else echo running; fi ;;
  "logs head-id"|"logs head-new"|*"logs --no-color head")
    if [ "${MOCK_FAIL:-0}" = 1 ]; then exit 0; fi
    for stage in 0 1 2 3 4; do echo "Remote LLM replica attached stage=$stage replica=0"; done ;;
  "ps -q --filter label=com.docker.compose.project=omniduplex-stages --filter label=com.docker.compose.service=head")
    if [ "${MOCK_HEAD:-0}" = 1 ] || grep -q "up -d --no-build --no-recreate head" "$DOCKER_LOG"; then echo head-id; fi ;;
esac
MOCK
chmod +x "$tmp/bin/docker"
export REAL_PYTHON="$(command -v python3)"
cat > "$tmp/bin/python3" <<'MOCK_PY'
#!/bin/sh
if [ "${1:-}" = scripts/stage_capacity.py ]; then
  printf '%s\n' "$*" >> "$DOCKER_LOG"
  case "$2" in
    plan) [ "${MOCK_PLAN_FAIL:-0}" != 1 ] || exit 2
      printf '%s\n' "${MOCK_CAPACITY_PLAN:-null}" ;;
    verify) [ "${MOCK_VERIFY_FAIL:-0}" != 1 ] ;;
    *) exit 2 ;;
  esac
  exit $?
fi
exec "$REAL_PYTHON" "$@"
MOCK_PY
chmod +x "$tmp/bin/python3"
export PATH="$tmp/bin:$PATH" DOCKER_LOG="$tmp/log"
run() { sh "$tmp/scripts/pipeline.sh" "$@"; }
run cascade_judge_9b start
# Non-root host deployers and the capability-dropped Agent share this inode.
test "$(stat -c %a "$tmp/.omniduplex-stage.lock")" = 644
chmod 600 "$tmp/.omniduplex-stage.lock"
grep -F 'up -d --no-build --no-recreate head asr judge llm talker code2wav' "$DOCKER_LOG"
grep -F 'up -d --no-build --no-recreate --no-deps webui' "$DOCKER_LOG"
: > "$DOCKER_LOG"
OMNI_PARALLEL_STAGE_INIT=0 run cascade_judge_9b start
test "$(stat -c %a "$tmp/.omniduplex-stage.lock")" = 644
for service in asr judge llm talker code2wav webui; do
  grep -F "up -d --no-build --no-recreate --no-deps $service" "$DOCKER_LOG"
done
: > "$DOCKER_LOG"
if MOCK_EXIT=talker run cascade_judge_9b start; then exit 1; fi
if grep -F 'up -d --no-build --no-recreate --no-deps webui' "$DOCKER_LOG"; then exit 1; fi
: > "$DOCKER_LOG"
MOCK_HEAD=1 run cascade_judge_9b restart llm
grep -F 'up -d --no-build --no-deps --force-recreate llm' "$DOCKER_LOG"
test "$(grep -c 'up -d' "$DOCKER_LOG")" -eq 1
grep -F "logs --since " "$DOCKER_LOG"
# Shell delegates only the selected target to the same validated Python plan
# as Agent. Python behavior is exercised end-to-end in test_node_agent.py.
mkdir -p "$tmp/deploy/native/capacity-state"
printf '%s\n' '{"version":1,"project":"omniduplex-stages","profile":"cascade_judge_9b","revision":1,"values":{"asr-api":5},"previous":{}}' > "$tmp/deploy/native/capacity-state/omniduplex-stages.json"
: > "$DOCKER_LOG"
MOCK_HEAD=1 run cascade_judge_9b restart llm
grep -F "stage_capacity.py plan omniduplex-stages cascade_judge_9b cascade_judge_9b" "$DOCKER_LOG" | grep -F ' llm'
grep -F 'force-recreate llm' "$DOCKER_LOG"
! grep -F 'stage_capacity.py verify' "$DOCKER_LOG"
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_PLAN_FAIL=1 run cascade_judge_9b restart llm; then exit 1; fi
! grep -F 'force-recreate llm' "$DOCKER_LOG"
: > "$DOCKER_LOG"
MOCK_HEAD=1 MOCK_CAPACITY_PLAN='{"service":"llm","revision":1}' run cascade_judge_9b restart llm
grep -F 'force-recreate llm' "$DOCKER_LOG"
grep -F 'stage_capacity.py verify omniduplex-stages cascade_judge_9b cascade_judge_9b' "$DOCKER_LOG"
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_CAPACITY_PLAN='{"service":"llm","revision":1}' MOCK_VERIFY_FAIL=1 run cascade_judge_9b restart llm; then exit 1; fi
grep -F 'force-recreate llm' "$DOCKER_LOG"
grep -F 'stage_capacity.py verify' "$DOCKER_LOG"
rm -f "$tmp/deploy/native/capacity-state/omniduplex-stages.json"
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_FAIL=1 OMNI_STAGE_WAIT_SECONDS=0 run cascade_judge_9b restart llm; then exit 1; fi
test "$(grep -c 'up -d' "$DOCKER_LOG")" -eq 1
if run cascade_judge_9b restart head; then exit 1; fi
: > "$DOCKER_LOG"
if run cascade_judge_9b restart asr; then exit 1; fi
: > "$DOCKER_LOG"
if run cascade_shared start; then exit 1; fi
if run cascade_judge start; then exit 1; fi
test ! -s "$DOCKER_LOG"
if OMNI_PARALLEL_STAGE_INIT=0 MOCK_HEAD=1 MOCK_FAIL=1 OMNI_STAGE_WAIT_SECONDS=0 run cascade_judge_9b start; then exit 1; fi
if grep -F 'up -d --no-build --no-recreate --no-deps llm' "$DOCKER_LOG"; then exit 1; fi
# Coordinated image upgrade is explicit, pinned and pre-pulled.
: > "$DOCKER_LOG"
if MOCK_HEAD=1 sh "$tmp/scripts/_stages.sh" cascade_judge_9b upgrade; then exit 1; fi
test ! -s "$DOCKER_LOG"
printf '%s\n' 'OMNI_IMAGE=registry.test/omniduplex:mutable' > "$tmp/.env.pipeline"
if MOCK_HEAD=1 OMNI_CONFIRM_DRAINED=1 run cascade_judge_9b upgrade; then exit 1; fi
test ! -s "$DOCKER_LOG"
digest=$(printf '%064d' 1)
printf 'OMNI_IMAGE=registry.test/omniduplex@sha256:%s\n' "$digest" > "$tmp/.env.pipeline"
if MOCK_HEAD=1 MOCK_PULL_FAIL=1 OMNI_CONFIRM_DRAINED=1 run cascade_judge_9b upgrade; then exit 1; fi
if grep -F 'stop head asr' "$DOCKER_LOG"; then exit 1; fi
: > "$DOCKER_LOG"
MOCK_HEAD=1 OMNI_CONFIRM_DRAINED=1 run cascade_judge_9b upgrade
grep -F 'pull head' "$DOCKER_LOG"
grep -F 'stop head asr judge llm talker code2wav' "$DOCKER_LOG"
grep -F 'up -d --no-build --pull never --force-recreate head asr judge llm talker code2wav' "$DOCKER_LOG"
if grep -F ' down' "$DOCKER_LOG"; then exit 1; fi
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_IMAGE_MISMATCH=1 OMNI_CONFIRM_DRAINED=1 run cascade_judge_9b upgrade; then exit 1; fi
grep -F 'up -d --no-build --pull never --force-recreate' "$DOCKER_LOG"
# The regular upgrade compares the pulled image to the deployed container.
for profile in cascade cascade_judge_9b e2e agent; do
  : > "$DOCKER_LOG"
  run "$profile" upgrade
  grep -E ' pull( --ignore-buildable)?$' "$DOCKER_LOG"
  if grep -E ' (down|stop|up)( |$)' "$DOCKER_LOG"; then exit 1; fi
  : > "$DOCKER_LOG"
  if MOCK_DEPLOYED_IMAGE=2 MOCK_PULL_FAIL=1 run "$profile" upgrade; then exit 1; fi
  if grep -E ' (down|stop|up)( |$)' "$DOCKER_LOG"; then exit 1; fi
  : > "$DOCKER_LOG"
  MOCK_DEPLOYED_IMAGE=2 run "$profile" upgrade
  steps=$(grep -E ' (pull|down|stop|up)( |$)' "$DOCKER_LOG" | sed -E 's/^.* (pull|down|stop|up)( .*|$)/\1/' | head -n 3)
  stop=down
  if [ "$profile" = agent ]; then stop=stop; fi
  test "$steps" = "$(printf 'pull\n%s\nup' "$stop")"
done
# The public cascade command pulls the shared deployment and accepts a service name.
: > "$DOCKER_LOG"
run cascade pull
run cascade pull llm-api
grep -F -- '--profile api-tts --profile local-tts --profile api-asr --profile judged --profile local-llm --profile api-llm pull --ignore-buildable' "$DOCKER_LOG"
grep -F -- '--profile api-llm pull llm-api' "$DOCKER_LOG"
# Cascade starts local stages and all three API workers with the same Head.
: > "$DOCKER_LOG"
run cascade start
grep -F 'up -d --no-build --no-recreate head asr judge llm llm-api talker code2wav tts-api asr-api' "$DOCKER_LOG"
: > "$DOCKER_LOG"
MOCK_HEAD=1 run cascade restart asr-api
grep -F 'up -d --no-build --no-deps --force-recreate asr-api' "$DOCKER_LOG"
test "$(grep -c 'up -d' "$DOCKER_LOG")" -eq 1
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_HEAD_ASR=0 run cascade restart asr-api; then exit 1; fi
if grep -F 'up -d' "$DOCKER_LOG"; then exit 1; fi
: > "$DOCKER_LOG"
OMNI_ASR_API_ENABLED=1 run cascade_judge_9b start
if grep -E "asr-api|llm-api" "$DOCKER_LOG"; then exit 1; fi
echo 'Native stage lifecycle command tests passed'

: > "$DOCKER_LOG"
printf 'OMNI_TTS_API_ENABLED=1\n' >> "$tmp/.env.pipeline"
run cascade_judge_9b start
grep -F 'up -d --no-build --no-recreate head asr judge llm talker code2wav tts-api' "$DOCKER_LOG"
: > "$DOCKER_LOG"
OMNI_TTS_API_ENABLED=0 run cascade start
grep -F 'up -d --no-build --no-recreate head asr judge llm llm-api talker code2wav tts-api asr-api' "$DOCKER_LOG"
MOCK_HEAD=1 run cascade_judge_9b restart tts-api
grep -F 'up -d --no-build --no-deps --force-recreate tts-api' "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_HEAD_TTS=0 run cascade_judge_9b start; then exit 1; fi
if MOCK_HEAD=1 MOCK_HEAD_TTS_TOPOLOGY=legacy run cascade_judge_9b start; then exit 1; fi
sed -i '/^OMNI_TTS_API_ENABLED=/d' "$tmp/.env.pipeline"

: > "$DOCKER_LOG"
OMNI_PARALLEL_STAGE_INIT=0 run cascade start
grep -F 'up -d --no-build --no-recreate --no-deps tts-api' "$DOCKER_LOG"
for worker in llm llm-api asr-api; do
  grep -F "up -d --no-build --no-recreate --no-deps $worker" "$DOCKER_LOG"
  MOCK_HEAD=1 run cascade restart "$worker"
  grep -E "force-recreate $worker$" "$DOCKER_LOG"
done
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_CHANGED=1 run cascade restart llm; then exit 1; fi
if MOCK_HEAD=1 MOCK_UNROUTABLE=1 OMNI_STAGE_WAIT_SECONDS=1 run cascade restart llm; then exit 1; fi

# Provision only the dedicated mount; explicit prepare never restarts Agent.
: > "$DOCKER_LOG"
run agent prepare-capacity
grep -F 'run --rm --pull missing --network none --read-only --user 0:0 --cap-drop ALL --cap-add CHOWN --security-opt no-new-privileges' "$DOCKER_LOG"
grep -F 'dst=/capacity-state' "$DOCKER_LOG"
! grep -F '/var/run/docker.sock' "$DOCKER_LOG"
! grep -E ' up -d| compose .* restart| compose .* stop' "$DOCKER_LOG"
: > "$DOCKER_LOG"
run agent start
# The helper must be invoked before the normal Agent start.
test "$(grep -n 'cap-add CHOWN' "$DOCKER_LOG" | cut -d: -f1)" -lt "$(grep -n 'up -d --no-build agent' "$DOCKER_LOG" | cut -d: -f1)"

# Final verify waits for the selected Head's HTTP listener before any Stage read.
: > "$DOCKER_LOG"
MOCK_HEAD=1 MOCK_HEAD_REFUSED_ONCE=1 run cascade verify
test "$(grep -c '^exec head-id python -c ' "$DOCKER_LOG")" -eq 3
test "$(grep -c '/internal/omniduplex/stage-readiness' "$DOCKER_LOG")" -eq 1
test "$(grep -c '^exec -i head-id python -c ' "$DOCKER_LOG")" -eq 1
test "$(grep -c '^exec -i head-id python -m omniduplex_native.api_' "$DOCKER_LOG")" -eq 3
! grep -E ' up -d| down| restart| pull' "$DOCKER_LOG"
# A correctly shaped zero-routable Stage may briefly follow HTTP readiness.
: > "$DOCKER_LOG"
MOCK_HEAD=1 MOCK_STAGE_UNROUTABLE_ONCE=1 run cascade verify
test "$(grep -c '/internal/omniduplex/stage-readiness' "$DOCKER_LOG")" -eq 2
! grep -E ' up -d| down| restart| pull' "$DOCKER_LOG"
# Once HTTP is ready, a deterministic Stage topology error must not be retried
# or bypassed; no provider/verification commands may follow it.
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_UNROUTABLE=1 run cascade verify; then exit 1; fi
test "$(grep -c '^exec head-id python -c ' "$DOCKER_LOG")" -eq 2
test "$(grep -c '/internal/omniduplex/stage-readiness' "$DOCKER_LOG")" -eq 1
! grep -q '^exec -i head-id python -c ' "$DOCKER_LOG"
! grep -F 'python -m omniduplex_native.api_' "$DOCKER_LOG"

# Exercise both hosts with a synthetic pair of WireGuard routes.
cat > "$tmp/bin/ip" <<'IP'
#!/bin/sh
case "$*" in
  "-j route get 10.96.0.1") echo '[{"dev":"wg0","prefsrc":"10.96.0.2"}]' ;;
  "-j route get 10.96.0.2") echo '[{"dev":"wg0","prefsrc":"10.96.0.1"}]' ;;
  "-j -d link show dev wg0") echo '[{"linkinfo":{"info_kind":"wireguard"},"flags":["UP"]}]' ;;
  *) exit 2 ;;
esac
IP
chmod +x "$tmp/bin/ip"
cat > "$tmp/.env.pipeline" <<'ENV'
OMNI_ASR_HEAD_IP=10.96.0.1
OMNI_ASR_WORKER_IP=10.96.0.2
ENV
export OMNI_ASR_ROLE=worker
: > "$DOCKER_LOG"
if DOCKER_HOST=tcp://other run cascade start; then exit 1; fi
if grep -q ' up ' "$DOCKER_LOG"; then exit 1; fi
run cascade start
run cascade verify
run cascade pull
run cascade logs
run cascade stop
grep -F 'local-asr up -d --no-build --no-recreate --no-deps asr' "$DOCKER_LOG"
grep -F 'exec -T asr python -m omniduplex_native.remote_stages verify asr' "$DOCKER_LOG"
grep -F 'local-asr down' "$DOCKER_LOG"
if grep -E ' (webui|head|judge|llm|asr-api)( |$)' "$DOCKER_LOG"; then exit 1; fi
for command in 'restart asr' 'logs head' 'pull llm' 'api-status' 'upgrade'; do
  if run cascade $command; then exit 1; fi
done
export OMNI_ASR_ROLE=head
for parallel in 1 0; do
  : > "$DOCKER_LOG"
  OMNI_PARALLEL_STAGE_INIT=$parallel run cascade start
  if grep -E ' up .* asr( |$)' "$DOCKER_LOG"; then exit 1; fi
  grep -q ' up .* asr-api' "$DOCKER_LOG"
  grep -q '/internal/omniduplex/stage-readiness' "$DOCKER_LOG"
  grep -q ' up .* webui' "$DOCKER_LOG"
done
: > "$DOCKER_LOG"
if MOCK_NO_ASR=1 OMNI_STAGE_WAIT_SECONDS=1 run cascade start; then exit 1; fi
if grep -q ' up .* webui' "$DOCKER_LOG"; then exit 1; fi
: > "$DOCKER_LOG"
if run cascade restart asr; then exit 1; fi
if MOCK_OLD_ROLE=1 run cascade start; then exit 1; fi
if run cascade upgrade; then exit 1; fi
if grep -Eq ' (down|up|pull)( |$)' "$DOCKER_LOG"; then exit 1; fi
unset OMNI_ASR_ROLE
cat > "$tmp/.env.pipeline" <<'ENV'
OMNI_NATIVE_HEAD_IP=10.96.0.1
OMNI_NATIVE_WORKER_IP=10.96.0.2
ENV
for OMNI_REMOTE_STAGES in llm asr,llm; do
  export OMNI_REMOTE_STAGES
  export OMNI_NATIVE_ROLE=worker
  : > "$DOCKER_LOG"
  run cascade start
  run cascade verify
  run cascade logs llm
  run cascade pull
  run cascade stop
  selected=$(echo "$OMNI_REMOTE_STAGES" | tr ',' ' ')
  grep -F "up -d --no-build --no-recreate --no-deps $selected" "$DOCKER_LOG"
  grep -F "pull $selected" "$DOCKER_LOG"
  for service in $selected; do
    grep -F "exec -T $service python -m omniduplex_native.remote_stages verify $service" "$DOCKER_LOG"
  done
  if grep -E ' (webui|head|judge|llm-api|asr-api)( |$)' "$DOCKER_LOG"; then exit 1; fi
  if run cascade logs llm-api; then exit 1; fi
  if [ "$OMNI_REMOTE_STAGES" = llm ] && run cascade pull asr; then exit 1; fi
  export OMNI_NATIVE_ROLE=head
  for parallel in 0 1; do
    : > "$DOCKER_LOG"
    OMNI_PARALLEL_STAGE_INIT=$parallel run cascade start
    if grep -E ' up .* llm( |$)' "$DOCKER_LOG"; then exit 1; fi
    if [ "$OMNI_REMOTE_STAGES" = llm ]; then
      grep -Eq ' up .* asr( |$)' "$DOCKER_LOG"
    elif grep -Eq ' up .* asr( |$)' "$DOCKER_LOG"; then exit 1; fi
    grep -q ' up .* llm-api' "$DOCKER_LOG"
    grep -q ' up .* webui' "$DOCKER_LOG"
  done
  : > "$DOCKER_LOG"
  if run cascade restart llm; then exit 1; fi
  if MOCK_NO_LLM=1 OMNI_STAGE_WAIT_SECONDS=1 run cascade start; then exit 1; fi
  if grep -q ' up .* webui' "$DOCKER_LOG"; then exit 1; fi
done
unset OMNI_NATIVE_ROLE OMNI_REMOTE_STAGES
: > "$tmp/.env.pipeline"
run cascade start
grep -F 'up -d --no-build --no-recreate head asr judge' "$DOCKER_LOG"
