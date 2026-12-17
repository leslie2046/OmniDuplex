#!/bin/sh
# Mock Docker: check service-level lifecycle command construction without GPU.
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
mkdir -p "$tmp/scripts" "$tmp/bin"
cp scripts/_stages.sh "$tmp/scripts/"
touch "$tmp/.env.pipeline"
cat > "$tmp/bin/docker" <<'MOCK'
#!/bin/sh
printf '%s\n' "$*" >> "$DOCKER_LOG"
services="asr judge llm talker code2wav"
if [ "${MOCK_API:-0}" = 1 ]; then services="asr judge llm-api talker code2wav"; fi
if [ "${OMNI_ASR_API_ENABLED:-0}" = 1 ]; then services="$services asr-api"; fi
if [ "${OMNIDUPLEX_SHARED_LLM:-0}" = 1 ]; then services="asr judge llm llm-api talker code2wav"; fi
case "$*" in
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
  "inspect --format "*'{{.State.Health.Status}}'*)
    for service in $services; do
      if [ "${MOCK_EXIT:-}" = "$service" ]; then echo "$service exited"
      elif [ "$service" = llm-api ] || [ "$service" = asr-api ]; then echo "$service running healthy"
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
export PATH="$tmp/bin:$PATH" DOCKER_LOG="$tmp/log"
run() { sh "$tmp/scripts/_stages.sh" "$@"; }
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
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_FAIL=1 OMNI_STAGE_WAIT_SECONDS=0 run cascade_judge_9b restart llm; then exit 1; fi
test "$(grep -c 'up -d' "$DOCKER_LOG")" -eq 1
if run cascade_judge_9b restart head; then exit 1; fi
: > "$DOCKER_LOG"
if run cascade_judge_9b restart asr; then exit 1; fi
: > "$DOCKER_LOG"
if run cascade start; then exit 1; fi
if run cascade_judge start; then exit 1; fi
test ! -s "$DOCKER_LOG"
if OMNI_PARALLEL_STAGE_INIT=0 MOCK_HEAD=1 MOCK_FAIL=1 OMNI_STAGE_WAIT_SECONDS=0 run cascade_judge_9b start; then exit 1; fi
if grep -F 'up -d --no-build --no-recreate --no-deps llm' "$DOCKER_LOG"; then exit 1; fi
# Coordinated image upgrade is explicit, pinned and pre-pulled.
: > "$DOCKER_LOG"
if MOCK_HEAD=1 run cascade_judge_9b upgrade; then exit 1; fi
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
# API ASR is opt-in, shares no GPU stage restart, and never auto-replaces Head.
: > "$DOCKER_LOG"
MOCK_API=1 run cascade_judge_api start
grep -F 'up -d --no-build --no-recreate head asr judge llm-api talker code2wav' "$DOCKER_LOG"
if grep -F 'up -d --no-build --no-recreate head asr judge llm-api talker code2wav asr-api' "$DOCKER_LOG"; then exit 1; fi
: > "$DOCKER_LOG"
OMNI_ASR_API_ENABLED=1 MOCK_API=1 run cascade_judge_api start
grep -F 'up -d --no-build --no-recreate head asr judge llm-api talker code2wav asr-api' "$DOCKER_LOG"
: > "$DOCKER_LOG"
OMNI_ASR_API_ENABLED=1 MOCK_API=1 MOCK_HEAD=1 run cascade_judge_api restart asr-api
grep -F 'up -d --no-build --no-deps --force-recreate asr-api' "$DOCKER_LOG"
test "$(grep -c 'up -d' "$DOCKER_LOG")" -eq 1
: > "$DOCKER_LOG"
if OMNI_ASR_API_ENABLED=1 MOCK_API=1 MOCK_HEAD=1 MOCK_HEAD_ASR=0 run cascade_judge_api restart asr-api; then exit 1; fi
if grep -F 'up -d' "$DOCKER_LOG"; then exit 1; fi
: > "$DOCKER_LOG"
if OMNI_ASR_API_ENABLED=1 run cascade_judge_9b start; then exit 1; fi
test ! -s "$DOCKER_LOG"
echo 'Native stage lifecycle command tests passed'

: > "$DOCKER_LOG"
run cascade_shared start
grep -F 'up -d --no-build --no-recreate head asr judge llm llm-api talker code2wav' "$DOCKER_LOG"
: > "$DOCKER_LOG"
OMNI_PARALLEL_STAGE_INIT=0 run cascade_shared start
for worker in llm llm-api; do
  grep -F "up -d --no-build --no-recreate --no-deps $worker" "$DOCKER_LOG"
  MOCK_HEAD=1 run cascade_shared restart "$worker"
  grep -E "force-recreate $worker$" "$DOCKER_LOG"
done
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_CHANGED=1 run cascade_shared restart llm; then exit 1; fi
if MOCK_HEAD=1 MOCK_UNROUTABLE=1 OMNI_STAGE_WAIT_SECONDS=1 run cascade_shared restart llm; then exit 1; fi
if OMNI_ASR_API_ENABLED=1 run cascade_shared start; then exit 1; fi

# File-only configuration must select the same topology for both start paths.
echo 'OMNI_ASR_API_ENABLED=api' >> "$tmp/.env.pipeline"
for parallel in 0 1; do
  : > "$DOCKER_LOG"
  OMNI_PARALLEL_STAGE_INIT=$parallel MOCK_API=1 run cascade_judge_api start
  grep -E 'up -d .* asr-api( |$)' "$DOCKER_LOG"
  if grep -E 'up -d .* asr( |$)' "$DOCKER_LOG"; then exit 1; fi
done
: > "$DOCKER_LOG"
if MOCK_HEAD=1 MOCK_API=1 run cascade_judge_api restart asr; then exit 1; fi
if MOCK_HEAD=1 MOCK_API=1 run cascade_judge_api restart asr-api; then exit 1; fi
if grep -F 'up -d' "$DOCKER_LOG"; then exit 1; fi
OMNI_ASR_API_ENABLED=local MOCK_API=1 run cascade_judge_api start
grep -F 'head asr judge llm-api talker code2wav' "$DOCKER_LOG"
if OMNI_ASR_API_ENABLED=typo run cascade_judge_api config; then exit 1; fi
