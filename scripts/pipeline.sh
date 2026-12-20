#!/bin/sh
# One image, native deployment profiles. No automatic GPU takeover.
set -eu
cd "$(dirname "$0")/.."
usage() {
  echo 'Usage: sh scripts/pipeline.sh cascade smoke [--isolation|--p3|--single-slot] [question.wav] | init | build | instance PROJECT ACTION | agent {start|stop|ps|logs|pull|token PROJECT monitor|control} | {cascade|cascade_judge_9b|e2e|aura} {config|start|stop|ps|logs [service]|pull [service]|verify|restart service}' >&2
  exit 2
}
if [ "${1:-}" = cascade ] && [ "${2:-}" = smoke ]; then
  shift 2
  exec python3 scripts/shared_smoke.py "$@"
fi
if [ "${1:-}" = init ]; then
  [ "$#" -eq 1 ] || usage
  [ -e .env.pipeline ] || (umask 077; set -C; cat .env.pipeline.example > .env.pipeline)
  exit 0
fi
if [ "${1:-}" = instance ]; then
  shift
  exec python3 scripts/pipeline_config.py "$@"
fi
if [ "${1:-}" = agent ]; then
  shift
  exec sh scripts/_node_agent.sh "$@"
fi
if [ "${1:-}" = build ]; then
  [ "$#" -eq 1 ] || usage
  exec python3 scripts/build_env.py scripts/_unified.sh build
fi
[ "$#" -ge 2 ] || usage
profile=$1
shift
case "$profile" in
  cascade|cascade_judge_9b|aura)
    exec sh scripts/_stages.sh "$profile" "$@"
    ;;
  e2e)
    export OMNI_PROFILE=minicpmo OMNI_MODEL=openbmb/MiniCPM-o-4_5
    [ "$#" -eq 1 ] || usage
    case "$1" in
      start) exec sh scripts/_unified.sh start "$OMNI_PROFILE" ;;
      config|stop|ps|logs|pull|verify) exec sh scripts/_unified.sh "$1" ;;
      *) usage ;;
    esac
    ;;
  *) usage ;;
esac
