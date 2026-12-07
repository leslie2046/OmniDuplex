#!/bin/sh
# Prepare before stopping v1; separate Compose project preserves the patched v1 container.
set -eu
cd "$(dirname "$0")/.."
v2() { docker compose -p omniduplex-v2 -f docker-compose.v2.yml "$@"; }
case "${1:-prepare}" in
prepare)
  v2 config --quiet
  v2 pull
  v2 run --rm --no-deps -T --entrypoint python aura - <<'PY'
from huggingface_hub import snapshot_download, hf_hub_download
import onnxruntime as ort
from vllm_omni.engine.duplex.smart_turn import SMART_TURN_REPO_ID, SMART_TURN_FILENAME, SMART_TURN_REVISION
from vllm_omni.engine.duplex.vad import SILERO_VAD_REPO_ID, SILERO_VAD_FILENAME, SILERO_VAD_REVISION
from vllm_omni.model_executor.models.aura_omni.two_token_logits import AuraTwoTokenLogitsProcessor
for repo in ("aurateam/AURA_2", "Qwen/Qwen3-ASR-1.7B", "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"):
    print(snapshot_download(repo_id=repo), flush=True)
for repo, name, rev in ((SMART_TURN_REPO_ID, SMART_TURN_FILENAME, SMART_TURN_REVISION),
                        (SILERO_VAD_REPO_ID, SILERO_VAD_FILENAME, SILERO_VAD_REVISION)):
    path = hf_hub_download(repo_id=repo, filename=name, revision=rev)
    ort.InferenceSession(path, providers=["CPUExecutionProvider"])
    print("ONNX OK:", path, flush=True)
PY
  ;;
start)
  v2 config --quiet
  # Stop, never remove, the old services: they contain the local ASR fix.
  docker compose stop webui aura
  if ! v2 up -d --pull never; then
    v2 stop || true
    docker compose start aura webui
    exit 1
  fi
  v2 ps
  ;;
rollback)
  v2 stop
  docker compose start aura webui
  ;;
tune-context)
  v2 exec -T aura python - < scripts/patch-aura-context.py
  v2 restart aura
  v2 ps
  ;;
native-tts|native-tts-off)
  mode=enable
  if [ "$1" = native-tts-off ]; then mode=disable; fi
  v2 exec -T aura python - "$mode" < scripts/patch-aura-native-tts.py
  v2 restart aura
  v2 ps
  ;;
tune-generation)
  v2 exec -T aura python - < scripts/patch-aura-generation.py
  # A bind-mounted file can still refer to the old inode after git replaces it.
  # Fail safely rather than recreate the patched container automatically.
  if ! v2 exec -T aura cat /config/aura.yaml | cmp -s deploy/aura_omni_v2.yaml -; then
    echo "Container sees stale YAML. Recreating would lose installed patches; inspect the bind mount before restart." >&2
    exit 1
  fi
  v2 restart aura
  v2 ps
  ;;
stream-asr)
  if [ "$#" -lt 3 ] || [ "$#" -gt 4 ]; then
    echo "Usage: sh scripts/aura-v2.sh stream-asr ws://host:port/v1/realtime model [timeout_ms]" >&2
    exit 2
  fi
  v2 exec -T aura python - enable "$2" "$3" "${4:-500}" < scripts/patch-aura-stream-asr.py
  v2 restart aura
  v2 ps
  ;;
stream-asr-off)
  v2 exec -T aura python - disable < scripts/patch-aura-stream-asr.py
  v2 restart aura
  v2 ps
  ;;
logs)
  v2 logs -f aura
  ;;
*) echo "Usage: sh scripts/aura-v2.sh {prepare|start|rollback|tune-context|native-tts|native-tts-off|tune-generation|stream-asr|stream-asr-off|logs}" >&2; exit 2;;
esac
