#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
[ -f .env.pipeline ] || { echo 'Run pipeline.sh init first' >&2; exit 2; }
mkdir -p deploy/native/capacity-state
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
action=${1:-}
[ "$#" -gt 0 ] || exit 2
shift
case "$action" in
  start) [ "$#" -eq 0 ]; compose up -d --no-build agent ;;
  ps|pull|stop|restart|down) [ "$#" -eq 0 ]; compose "$action" ;;
  upgrade)
    [ "$#" -eq 0 ] || exit 2
    config=$(compose config --format json)
    compose pull
    updated=$(printf '%s\n' "$config" | python3 scripts/image_upgrade.py)
    [ "$updated" = yes ] || exit 0
    compose stop
    compose up -d --no-build agent
    ;;
  logs) [ "$#" -eq 0 ]; compose logs --tail 100 agent ;;
  capacity-rollback) [ "$#" -eq 2 ]; compose exec -T agent python /srv/control/node_agent.py capacity-rollback "$1" "$2" ;;
  token) [ "$#" -eq 2 ]; compose exec -T agent python /srv/control/node_agent.py token "$@" ;;
  *) echo 'pipeline.sh agent {start|stop|ps|logs|pull|upgrade|restart|down|token PROJECT monitor|control}' >&2; exit 2 ;;
esac
