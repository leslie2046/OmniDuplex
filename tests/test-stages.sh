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
  "ps -q --filter label=com.docker.compose.project=omniduplex-stages --filter label=com.docker.compose.service=head")
    if [ "${MOCK_HEAD:-0}" = 1 ]; then echo head-id; fi ;;
esac
MOCK
chmod +x "$tmp/bin/docker"
export PATH="$tmp/bin:$PATH" DOCKER_LOG="$tmp/log"
run() { sh "$tmp/scripts/stages.sh" "$@"; }
run cascade_judge_9b start
grep -F 'up -d --no-build --no-recreate head' "$DOCKER_LOG"
grep -F 'up -d --no-build --no-recreate --no-deps asr judge llm talker code2wav webui' "$DOCKER_LOG"
: > "$DOCKER_LOG"
run cascade start
grep -F 'up -d --no-build --no-recreate --no-deps asr llm talker code2wav webui' "$DOCKER_LOG"
: > "$DOCKER_LOG"
MOCK_HEAD=1 run cascade_judge_9b restart llm
grep -F 'up -d --no-build --no-deps --force-recreate llm' "$DOCKER_LOG"
test "$(grep -c 'up -d' "$DOCKER_LOG")" -eq 1
if run cascade_judge_9b restart head; then exit 1; fi
if run cascade restart judge; then exit 1; fi
if run cascade restart asr; then exit 1; fi
echo 'Native stage lifecycle command tests passed'
