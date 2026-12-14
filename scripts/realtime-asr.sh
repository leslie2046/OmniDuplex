#!/bin/sh
# Isolated upstream vLLM ASR validation; not an Omni Duplex stage.
set -eu
cd "$(dirname "$0")/.."
MODEL=${ASR_MODEL:-Qwen/Qwen3-ASR-0.6B}
IMAGE=${OMNI_IMAGE:-testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native}
NAME=${ASR_CONTAINER:-omniduplex-realtime-asr}
PORT=${ASR_PORT:-8093}
CACHE=${HF_CACHE:-$PWD/cache/huggingface}
case "${1:-}" in
 check)
   docker run --rm --entrypoint python "$IMAGE" -c 'from vllm.model_executor.models.qwen3_asr_realtime import Qwen3ASRRealtimeGeneration; print(Qwen3ASRRealtimeGeneration.__name__)'
   ;;
 start)
   docker run -d --name "$NAME" --gpus "device=${ASR_GPU_ID:-0}" --ipc host \
     -p "127.0.0.1:$PORT:8000" -v "$CACHE:/root/.cache/huggingface" \
     -e "HF_HUB_OFFLINE=${HF_HUB_OFFLINE:-1}" -e "HF_ENDPOINT=${HF_ENDPOINT:-https://huggingface.co}" \
     -e "OMNI_STREAMING_ASR_SEGMENT_MS=${OMNI_STREAMING_ASR_SEGMENT_MS:-1000}" \
     -v "$PWD/scripts/realtime-asr-entry.py:/tmp/realtime-asr-entry.py:ro" \
     -v "$PWD/scripts/realtime-asr-scheduler.py:/tmp/realtime-asr-scheduler.py:ro" \
     --entrypoint python "$IMAGE" /tmp/realtime-asr-entry.py serve "$MODEL" --host 0.0.0.0 --port 8000 \
     --hf-overrides '{"architectures":["Qwen3ASRRealtimeGeneration"]}' \
     --no-enable-prefix-caching --mm-processor-cache-gb 0 \
     --gpu-memory-utilization "${ASR_GPU_MEMORY_UTILIZATION:-0.08}" \
     --max-model-len "${ASR_MAX_MODEL_LEN:-4096}" --max-num-seqs "${ASR_MAX_NUM_SEQS:-1}" \
     --kv-cache-memory-bytes "${ASR_KV_CACHE_BYTES:-1073741824}" --trust-remote-code
   ;;
 logs) docker logs -f "$NAME";;
 stop) docker stop "$NAME" && docker rm "$NAME";;
 *) echo "Usage: $0 check|start|logs|stop" >&2; exit 2;;
esac
