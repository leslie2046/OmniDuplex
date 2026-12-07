# Experimental server-side streaming ASR (AURA v2)

Pinned Omni image ec4b3cb5021a84a44b9f28757136262b78b43d4f. Requires a separately reachable native vLLM Realtime transcription service (or a compatible websocket backend). Does NOT replace Stage0's model or make its existing engine request streaming. Retains Stage0 for topology compatibility and original full-audio fallback. No changes to Smart Turn, native incremental TTS, generation parameters or GPU YAML.

Native vLLM Qwen3-ASR Realtime uses input_audio_buffer.commit(final=false) to start, append PCM16 16kHz, and commit(final=true) to finalize; transcription.delta and transcription.done are expected. Upstream main's Qwen3ASRRealtimeBuffer defaults to 5-second segments; this is chunk-streaming, not a frame-by-frame encoder. Check the actual backend version and segment size. Short speech may still be processed only when finalized.

## Backend (example, separate host or spare GPU)

On a machine with a vLLM release that includes Qwen3ASRRealtimeGeneration:

```bash
vllm serve Qwen/Qwen3-ASR-0.6B \
  --hf-overrides '{"architectures":["Qwen3ASRRealtimeGeneration"]}' \
  --served-model-name stream-asr \
  --host 0.0.0.0 --port 8093 \
  --max-model-len 4096 --max-num-seqs 1
```

Use a private network/firewall, not a publicly exposed unauthenticated endpoint. Model/architecture override and flags depend on installed backend version; validate /v1/realtime separately. This example is not GPU-qualified. The existing L20's AURA stages already have tight memory budgets: do not launch an additional GPU server there without measuring and reallocating resources. No new service is launched automatically.

## Enable
```sh
cd /data/code/OmniDuplex
git pull --ff-only
sh scripts/aura-v2.sh stream-asr ws://ASR_SERVER_PRIVATE_IP:8093/v1/realtime stream-asr 500
```
The URL must resolve from inside the aura container; 127.0.0.1 refers to that container. 500 ms is the maximum extra wait for the final transcript at commit; adjust 100..5000. Connection is server-owned; no browser CORS, API key, or client endpoint injection. Raw accepted microphone audio is sent to this endpoint.

Accepted buffered audio is mirrored asynchronously during speech. On final commit, the bridge checks committed PCM against the exact mirrored PCM16 prefix and sends any remaining suffix. If the final transcript arrives in time, it is injected into the AURA ASR-to-Thinker, transcript and Response Judge paths; Stage0 transcribes only a tiny pad to preserve pipeline topology. If streaming fails, yields empty text, is too long, is canceled or audio mismatches, original Stage0 transcribes the complete audio. No speculative Thinker calls. No live partial subtitles yet; partial arrival is observable in server logs.

```sh
sh scripts/aura-v2.sh logs | grep --line-buffered AURA_STREAM_ASR
```
Look for started, partial before_commit=True, final. A partial before_commit=True is evidence the backend emitted text before the turn ended. Compare commit-to-final-ASR/TTFT and total speech-end-to-audio latency against disabled mode. The final wait may increase latency on short turns or slow backends. Verify silence, barge-in, input clear, visual-only, tool followups, deferred/merged turns and typed messages.

## Disable
```sh
sh scripts/aura-v2.sh stream-asr-off
```
Disables the bridge without removing earlier native-TTS, text, context or generation patches. Both commands restart AURA. Container recreation loses installed patches. No actual GPU/websocket integration test has been performed on the user's server; installation compiles modified source and tests PCM conversion and transcript cleaning.
