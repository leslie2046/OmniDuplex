#!/bin/sh
# Build every project-owned deployable image; no deployment configuration needed.
set -eu
cd "$(dirname "$0")/.."

if [ "$#" -ne 0 ]; then
  echo 'Usage: [PUSH=0|1] [BUILD_REGISTRY=registry/namespace] [CONSOLE_TAG=local] [MONITOR_TAG=local] [CONTROL_TAG=local] sh scripts/build-all.sh' >&2
  exit 2
fi

PUSH=${PUSH:-0}
case "$PUSH" in 0|1) ;; *) echo 'PUSH must be 0 or 1' >&2; exit 2 ;; esac

registry=${BUILD_REGISTRY-testdify.njueai.cn:6000/leslie2046}
registry=${registry%/}
prefix=${registry:+$registry/}
console_registry=${CONSOLE_REGISTRY-$registry}
console_registry=${console_registry%/}
console_prefix=${console_registry:+$console_registry/}
native_repo=${IMAGE_REPOSITORY:-${prefix}omniduplex}
native_tag=${IMAGE_TAG:-0.34.0-native}
console_tag=${CONSOLE_TAG:-local}
monitor_tag=${MONITOR_TAG:-local}
control_tag=${CONTROL_TAG:-local}
monitor_prefix=${MONITOR_IMAGE_PREFIX-$prefix}
control_prefix=${CONTROL_IMAGE_PREFIX-$prefix}

for tag in "$native_tag" "$console_tag" "$monitor_tag" "$control_tag"; do
  if ! printf '%s\n' "$tag" | grep -Eq '^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$'; then
    echo 'Invalid Docker image tag' >&2
    exit 2
  fi
done

native="$native_repo:$native_tag"
api="${console_prefix}omniduplex-console-api:$console_tag"
web="${console_prefix}omniduplex-console-web:$console_tag"
backup="${console_prefix}omniduplex-console-backup:$console_tag"
monitor="${monitor_prefix}omniduplex-monitor:$monitor_tag"
control="${control_prefix}omniduplex-stage-control:$control_tag"

printf 'Images to build:\n'
printf '  %s\n' "$native" "$api" "$web" "$backup" "$monitor" "$control"
export DOCKER_BUILDKIT=1

# Reuse the native runtime's existing pinned-base checks and smoke test.
PUSH=0 IMAGE_REPOSITORY="$native_repo" IMAGE_TAG="$native_tag" sh scripts/unified.sh build
PUSH=0 sh scripts/console.sh build --registry "$console_registry" --tag "$console_tag"
docker build -f Dockerfile.console-backup -t "$backup" .
docker build -f Dockerfile.monitor -t "$monitor" .
docker build -f Dockerfile.stage-control -t "$control" .

# Build failure above stops the script before any image is published.
for image in "$native" "$api" "$web" "$backup" "$monitor" "$control"; do
  docker image inspect --format '{{.Id}} {{index .RepoTags 0}}' "$image"
done
if [ "$PUSH" = 1 ]; then
  for image in "$native" "$api" "$web" "$backup" "$monitor" "$control"; do
    docker push "$image"
  done
fi

printf 'All six project images built (push=%s). No services were started or restarted.\n' "$PUSH"
