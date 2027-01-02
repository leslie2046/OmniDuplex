#!/bin/sh
# One image, native deployment profiles. No automatic GPU takeover.
set -eu
cd "$(dirname "$0")/.."
usage() {
  echo 'Usage: sh scripts/pipeline.sh {cascade|e2e} cluster NODE {config|pull|start|ps|logs|status|probe|verify|drain|seal|stop|resume} [SLOT] [--inventory PATH] [--wav WARMUP QUESTION]' >&2
  echo 'Usage: sh scripts/pipeline.sh cascade smoke [--isolation|--p3|--single-slot] [question.wav] | init | build | instance PROJECT ACTION | agent {start|stop|ps|logs|pull|upgrade|restart|down|prepare-capacity|token PROJECT monitor|control} | {cascade|cascade_judge_9b|e2e} {config|start|stop|ps|logs [service]|pull [service]|upgrade|verify|restart service}' >&2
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
if [ "$1" = cluster ]; then
  shift
  exec python3 scripts/cluster.py "$profile" "$@"
fi
case "$profile" in
  cascade|cascade_judge_9b)
    if [ "$1" = upgrade ]; then
      [ "$#" -eq 1 ] || usage
      if [ "${OMNI_CONFIRM_DRAINED:-0}" != 1 ]; then
        exec sh scripts/_stages.sh "$profile" upgrade-images
      fi
    fi
    exec sh scripts/_stages.sh "$profile" "$@"
    ;;
  e2e)
    export OMNI_PROFILE=minicpmo OMNI_MODEL=openbmb/MiniCPM-o-4_5
    [ "$#" -eq 1 ] || usage
    case "$1" in
      start|upgrade) exec sh scripts/_unified.sh "$1" "$OMNI_PROFILE" ;;
      config|stop|ps|logs|pull|verify) exec sh scripts/_unified.sh "$1" ;;
      *) usage ;;
    esac
    ;;
  *) usage ;;
esac
