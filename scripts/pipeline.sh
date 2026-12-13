#!/bin/sh
# One image, four native deployment profiles. No automatic GPU takeover.
set -eu
cd "$(dirname "$0")/.."
usage() {
  echo 'Usage: sh scripts/pipeline.sh build | {cascade_judge_9b|cascade_judge_api|minicpmo|e2e|aura|aura_stages} {config|start|stop|ps|logs [service]|pull [service]|verify|restart service}' >&2
  exit 2
}
if [ "${1:-}" = build ]; then
  [ "$#" -eq 1 ] || usage
  exec sh scripts/unified.sh build
fi
[ "$#" -ge 2 ] || usage
profile=$1
shift
case "$profile" in
  cascade_judge_9b|cascade_judge_api)
    exec sh scripts/stages.sh "$profile" "$@"
    ;;
  aura_stages)
    exec sh scripts/stages.sh aura "$@"
    ;;
  minicpmo|e2e|aura)
    case "$profile" in
      aura) export OMNI_PROFILE=aura OMNI_MODEL=aurateam/AURA_2 ;;
      *) export OMNI_PROFILE=minicpmo OMNI_MODEL=openbmb/MiniCPM-o-4_5 ;;
    esac
    [ "$#" -eq 1 ] || usage
    case "$1" in
      start) exec sh scripts/unified.sh start "$OMNI_PROFILE" ;;
      config|stop|ps|logs|pull|verify) exec sh scripts/unified.sh "$1" ;;
      *) usage ;;
    esac
    ;;
  *) usage ;;
esac
