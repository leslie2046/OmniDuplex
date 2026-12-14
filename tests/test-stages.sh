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
  "ps -a --filter label=com.docker.compose.project=omniduplex-stages --format "*)
    for service in asr judge llm talker code2wav; do echo "worker-$service $service"; done ;;
  "inspect --format "*'{{.State.Health.Status}}'*)
    for service in asr judge llm talker code2wav; do
      if [ "${MOCK_EXIT:-}" = "$service" ]; then echo "$service exited"; else echo "$service running"; fi
    done ;;
  "logs --since "*head-id)
    if [ "${MOCK_FAIL:-0}" != 1 ]; then
      echo "[MembershipController] attached remote replica stage=2 replica=7 addr=tcp://127.0.0.1:12345"
    fi ;;
  "inspect --format {{.State.Status}} worker-"*)
    if [ "${MOCK_EXIT:-}" = "${*##*worker-}" ]; then echo exited; else echo running; fi ;;
  "logs head-id"|*"logs --no-color head")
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
echo 'Native stage lifecycle command tests passed'
