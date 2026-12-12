#!/bin/sh
# Mock Docker: check service-level lifecycle command construction without GPU.
set -eu
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
mkdir -p "$tmp/scripts" "$tmp/bin"
cp scripts/stages.sh "$tmp/scripts/"
touch "$tmp/.env.unified"
cat > "$tmp/bin/docker" <<'MOCK'
#!/bin/sh
printf '%s\n' "$*" >> "$DOCKER_LOG"
case "$*" in
  *"ps -a -q "*) echo "worker-${*##* }" ;;
  *"ps -q head") echo head-id ;;
  "logs --since "*head-id)
    if [ "${MOCK_FAIL:-0}" != 1 ]; then
      echo "[MembershipController] attached remote replica stage=2 replica=7 addr=tcp://127.0.0.1:12345"
    fi ;;
  "inspect --format {{.State.Status}} worker-"*)
    if [ "${MOCK_EXIT:-}" = "${*##*worker-}" ]; then echo exited; else echo running; fi ;;
  *"logs --no-color head")
    if [ "${MOCK_FAIL:-0}" = 1 ]; then exit 0; fi
    for stage in 0 1 2 3 4; do echo "Remote LLM replica attached stage=$stage replica=0"; done ;;
  "ps -q --filter label=com.docker.compose.project=omniduplex-stages --filter label=com.docker.compose.service=head")
    if [ "${MOCK_HEAD:-0}" = 1 ] || grep -q "up -d --no-build --no-recreate head" "$DOCKER_LOG"; then echo head-id; fi ;;
esac
MOCK
chmod +x "$tmp/bin/docker"
export PATH="$tmp/bin:$PATH" DOCKER_LOG="$tmp/log"
run() { sh "$tmp/scripts/stages.sh" "$@"; }
run cascade_judge_9b start
grep -F 'up -d --no-build --no-recreate head' "$DOCKER_LOG"
grep -F 'up -d --no-build --no-recreate --no-deps asr judge llm talker code2wav' "$DOCKER_LOG"
grep -F 'up -d --no-build --no-recreate --no-deps webui' "$DOCKER_LOG"
: > "$DOCKER_LOG"
run cascade start
grep -F 'up -d --no-build --no-recreate --no-deps asr llm talker code2wav' "$DOCKER_LOG"
: > "$DOCKER_LOG"
OMNI_PARALLEL_STAGE_INIT=0 run cascade_judge_9b start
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
if run cascade restart judge; then exit 1; fi
: > "$DOCKER_LOG"
if run cascade restart asr; then exit 1; fi
 : > "$DOCKER_LOG"
if OMNI_PARALLEL_STAGE_INIT=0 MOCK_HEAD=1 MOCK_FAIL=1 OMNI_STAGE_WAIT_SECONDS=0 run cascade start; then exit 1; fi
if grep -F 'up -d --no-build --no-recreate --no-deps llm' "$DOCKER_LOG"; then exit 1; fi
 : > "$DOCKER_LOG"
run cascade_judge_api start
grep -F 'up -d --no-build --no-recreate --no-deps asr judge talker code2wav' "$DOCKER_LOG"
if grep -Eq 'up -d.*( llm|llm )' "$DOCKER_LOG"; then exit 1; fi
: > "$DOCKER_LOG"
OMNI_PARALLEL_STAGE_INIT=0 run cascade_judge_api start
if grep -Eq 'up -d.*( llm|llm )' "$DOCKER_LOG"; then exit 1; fi
if MOCK_HEAD=1 run cascade_judge_api restart llm; then exit 1; fi
echo 'Native stage lifecycle command tests passed'
