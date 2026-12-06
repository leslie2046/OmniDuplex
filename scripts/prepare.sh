#!/bin/sh
set -eu
mkdir -p cache/huggingface
docker compose config --quiet
docker compose pull
