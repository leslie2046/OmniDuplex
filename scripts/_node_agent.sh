#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
[ -f .env.pipeline ] || { echo 'Run pipeline.sh init first' >&2; exit 2; }
mkdir -p deploy/native/capacity-state
# Mount only an empty probe directory, never expose the contents of a host filesystem.
export NODE_AGENT_HOST_HASH="$(sha256sum /etc/machine-id 2>/dev/null | cut -d' ' -f1)"
probe="${NODE_AGENT_STORAGE_PROBE_DIR:-$PWD/cache/.omniduplex-monitor}"
fallback="$PWD/deploy/native/.host-storage-unavailable"
export NODE_AGENT_STORAGE_ENABLED=0
mkdir -p "$fallback"
if [ -L "$fallback" ] || [ -n "$(find "$fallback" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
  # A broken optional probe must never disable existing Agent monitoring/control.
  fallback="$(mktemp -d)"
fi
export NODE_AGENT_STORAGE_BIND="$fallback"
if [ -z "${NODE_AGENT_STORAGE_PROBE_DIR:-}" ]; then
  mkdir -p "$probe" || :
fi
if [ -d "$probe" ] && [ ! -L "$probe" ] && [ -z "$(find "$probe" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
  if [ -z "${NODE_AGENT_STORAGE_PROBE_DIR:-}" ] || mountpoint -q "$(dirname "$probe")"; then
    export NODE_AGENT_STORAGE_BIND="$(cd "$probe" && pwd -P)"
    export NODE_AGENT_STORAGE_ENABLED=1
  fi
fi
export CONTROL_MAINTENANCE_LOCK="${OMNI_STAGE_LOCK_FILE:-$PWD/.omniduplex-stage.lock}"
case "$CONTROL_MAINTENANCE_LOCK" in /*) ;; *) CONTROL_MAINTENANCE_LOCK="$PWD/$CONTROL_MAINTENANCE_LOCK" ;; esac
[ ! -L "$CONTROL_MAINTENANCE_LOCK" ] || exit 2
(umask 022; touch "$CONTROL_MAINTENANCE_LOCK")
[ -f "$CONTROL_MAINTENANCE_LOCK" ] && [ ! -L "$CONTROL_MAINTENANCE_LOCK" ] || exit 2
chmod a+r "$CONTROL_MAINTENANCE_LOCK"
case "${CONTROL_RELEASE_ENABLED:-0}" in
  0) ;;
  1) export CONTROL_RELEASE_DIR="$(pwd -P)" ;;
  *) exit 2 ;;
esac
compose() {
  if [ "${CONTROL_RELEASE_ENABLED:-0}" = 1 ]; then set -- -f docker-compose.node-agent-release.yml "$@"; fi
  docker compose --env-file .env.pipeline -f docker-compose.node-agent.yml -p omniduplex-node-agent "$@"
}
prepare_capacity() {
  for directory in deploy deploy/native deploy/native/capacity-state; do
    [ ! -L "$directory" ] || { echo 'Unsafe capacity state directory' >&2; return 2; }
  done
  image=$(compose config --images)
  case "$image" in ''|*[[:space:]]*) echo 'Expected exactly one Node Agent image' >&2; return 2 ;; esac
  # This disposable helper sees only the dedicated directory and reviewed
  # script. Existing Agent remains capability-dropped, with no new access.
  (
    flock -n 9 || { echo 'Maintenance in progress; retry capacity preparation later' >&2; exit 2; }
    docker run --rm --pull missing --network none --read-only --user 0:0 \
      --cap-drop ALL --cap-add CHOWN --security-opt no-new-privileges \
      --mount "type=bind,src=$(pwd -P)/deploy/native/capacity-state,dst=/capacity-state" \
      --mount "type=bind,src=$(pwd -P)/scripts/prepare_capacity_state.py,dst=/prepare_capacity_state.py,readonly" \
      --entrypoint python "$image" /prepare_capacity_state.py
  ) 9<"$CONTROL_MAINTENANCE_LOCK"
}
action=${1:-}
[ "$#" -gt 0 ] || exit 2
shift
case "$action" in
  start) [ "$#" -eq 0 ]; prepare_capacity; compose up -d --no-build agent ;;
  prepare-capacity) [ "$#" -eq 0 ]; prepare_capacity ;;
  restart) [ "$#" -eq 0 ]; prepare_capacity; compose restart ;;
  ps|pull|stop|down) [ "$#" -eq 0 ]; compose "$action" ;;
  upgrade)
    [ "$#" -eq 0 ] || exit 2
    config=$(compose config --format json)
    compose pull
    updated=$(printf '%s\n' "$config" | python3 scripts/image_upgrade.py)
    prepare_capacity
    [ "$updated" = yes ] || exit 0
    compose stop
    compose up -d --no-build agent
    ;;
  logs) [ "$#" -eq 0 ]; compose logs --tail 100 agent ;;
  capacity-rollback) [ "$#" -eq 2 ]; compose exec -T agent python /srv/control/node_agent.py capacity-rollback "$1" "$2" ;;
  token) [ "$#" -eq 2 ]; compose exec -T agent python /srv/control/node_agent.py token "$@" ;;
  *) echo 'pipeline.sh agent {start|stop|ps|logs|pull|upgrade|restart|down|prepare-capacity|token PROJECT monitor|control}' >&2; exit 2 ;;
esac
