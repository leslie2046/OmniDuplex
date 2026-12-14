#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
usage() {
  echo 'Usage: sh scripts/stage-control.sh {init|build|push|pull|start [profile]|ps|logs|stop|restart|token|down}' >&2
  exit 2
}
action=${1:-}
[ "$#" -gt 0 ] || usage
shift
if [ "$action" = init ]; then
  [ "$#" -eq 0 ] || usage
  if [ ! -e .env.stage-control ]; then
    (umask 077; set -C; cat .env.stage-control.example > .env.stage-control)
  fi
  exit 0
fi
[ -f .env.stage-control ] || { echo 'Run init first' >&2; exit 2; }
export CONTROL_MAINTENANCE_LOCK="${OMNI_STAGE_LOCK_FILE:-$PWD/.omniduplex-stage.lock}"
case "$CONTROL_MAINTENANCE_LOCK" in /*) ;; *) CONTROL_MAINTENANCE_LOCK="$PWD/$CONTROL_MAINTENANCE_LOCK"; export CONTROL_MAINTENANCE_LOCK ;; esac
[ ! -L "$CONTROL_MAINTENANCE_LOCK" ] || { echo "Refusing symlinked maintenance lock" >&2; exit 2; }
(umask 022; touch "$CONTROL_MAINTENANCE_LOCK")
[ -f "$CONTROL_MAINTENANCE_LOCK" ] && [ ! -L "$CONTROL_MAINTENANCE_LOCK" ] || { echo "Invalid maintenance lock file" >&2; exit 2; }
# Preserve the shared inode and repair older 0600 lock files. Only this empty
# lock file is made readable; deployment credentials remain private.
chmod a+r "$CONTROL_MAINTENANCE_LOCK"
case "${CONTROL_RELEASE_ENABLED:-0}" in
  0) ;;
  1)
    [ -f .env.unified ] && [ -f docker-compose.stages.yml ] || { echo 'Release deployment files missing' >&2; exit 2; }
    CONTROL_RELEASE_DIR=$(pwd -P)
    export CONTROL_RELEASE_DIR ;;
  *) echo 'CONTROL_RELEASE_ENABLED must be 0 or 1' >&2; exit 2 ;;
esac
compose() {
  if [ "${CONTROL_RELEASE_ENABLED:-0}" = 1 ]; then set -- -f docker-compose.stage-control-release.yml "$@"; fi
  docker compose --env-file .env.stage-control -f docker-compose.stage-control.yml -p omniduplex-stage-control "$@"
}
case "$action" in
  build|push|pull|ps) [ "$#" -eq 0 ] || usage; compose "$action" ;;
  start)
    [ "$#" -le 1 ] || usage
    if [ "$#" -eq 1 ]; then
      case "$1" in aura|cascade_judge_9b|cascade_judge_api) export CONTROL_PROFILE="$1" ;; *) usage ;; esac
    fi
    compose up -d --no-build control ;;
  logs) compose logs --tail 100 "$@" control ;;
  stop|restart) [ "$#" -eq 0 ] || usage; compose "$action" control ;;
  token) [ "$#" -eq 0 ] || usage; compose exec -T control python /srv/control/stage_control_agent.py token ;;
  down) [ "$#" -eq 0 ] || usage; compose down ;;
  *) usage ;;
esac
