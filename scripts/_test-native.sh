#!/bin/sh
# Run repository checks using the same pinned runtime image as deployment.
set -eu
cd "$(dirname "$0")/.."
python3 -m compileall -q plugins/omniduplex_native
node --check webui/app.js
node --test tests/*.test.mjs
for test in webui/test-*.mjs; do node "$test"; done
if [ "${1:-}" = "--frontend-only" ]; then exit 0; fi
IMAGE=${OMNI_TEST_IMAGE:-testdify.njueai.cn:6000/leslie2046/omniduplex:0.36.0-native}
docker run --rm --entrypoint python -v "$PWD/tests:/opt/omniduplex/tests:ro" \
  -v "$PWD/scripts/realtime-asr-scheduler.py:/opt/omniduplex/scripts/realtime-asr-scheduler.py:ro" \
  "$IMAGE" -m unittest discover -s /opt/omniduplex/tests -p 'test_*.py' -v
