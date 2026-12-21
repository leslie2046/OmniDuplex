#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
action=${1:-}
[ "$#" -gt 0 ] || { echo 'Usage: sh scripts/console.sh {init|build|push|pull|upgrade|check|start|deploy|ps|logs|stop|reset-admin|backup|backup-list|backup-check|restore|backup-start|backup-stop|backup-status|backup-now|backup-logs|backup-build|backup-push|backup-pull} [options]'; exit 2; }
shift
case "$action" in
  start) action=deploy ;;
  ps) action=status ;;
esac
exec python3 scripts/console.py "$action" "$@"
