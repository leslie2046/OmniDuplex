#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
usage() {
  echo 'Usage: sh scripts/monitor.sh {init|build|push|pull|start [aura|cascade_judge_9b|cascade_judge_api]|ps|logs|restart|stop|token|down}' >&2
  exit 2
}
action=${1:-}
[ "$#" -gt 0 ] || usage
shift
if [ "$action" = init ]; then
  [ "$#" -eq 0 ] || usage
  if [ ! -e .env.monitor ]; then
    (umask 077; set -C; cat .env.monitor.example > .env.monitor)
  fi
  exit 0
fi
[ -f .env.monitor ] || { echo 'Run sh scripts/monitor.sh init first' >&2; exit 2; }
compose() { docker compose --env-file .env.monitor -f docker-compose.monitor.yml -p omniduplex-monitor "$@"; }
case "$action" in
  build|push|pull|ps) [ "$#" -eq 0 ] || usage; compose "$action" ;;
  start)
    [ "$#" -le 1 ] || usage
    if [ "$#" -eq 1 ]; then
      case "$1" in aura|cascade_judge_9b|cascade_judge_api) export MONITOR_PROFILE="$1" ;; *) usage ;; esac
    fi
    compose up -d --no-build monitor ;;
  logs) compose logs --tail 100 "$@" monitor ;;
  restart|stop) [ "$#" -eq 0 ] || usage; compose "$action" monitor ;;
  down) [ "$#" -eq 0 ] || usage; compose down ;;
  token) [ "$#" -eq 0 ] || usage; compose exec -T monitor python /srv/monitor/monitor-entrypoint.py token ;;
  *) usage ;;
esac
