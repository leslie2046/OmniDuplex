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
compose() { docker compose --env-file .env.stage-control -f docker-compose.stage-control.yml -p omniduplex-stage-control "$@"; }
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
