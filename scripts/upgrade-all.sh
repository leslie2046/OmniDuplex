#!/bin/sh
# Local, single-instance deployment convenience entry point.
set -eu
exec python3 "$(dirname "$0")/_host_lifecycle.py" upgrade "$@"
