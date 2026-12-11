# Native vLLM Realtime ASR (experimental validation)

This is an isolated upstream vLLM ASR service, NOT yet integrated into the Omni Duplex pipeline.
The existing Cascade ASR stage remains unchanged. Do not run both on a GPU without budgeting
the extra model weights and KV cache. The script uses the existing backend image and native
Qwen3ASRRealtimeGeneration class; it does not implement ASR inference.

Qwen3-ASR-0.6B is the default streaming model; 1.7B remains an optional candidate. The batch Cascade ASR stays at 1.7B.
The upstream native implementation has used five-second audio segments; check the installed
version rather than assuming low-latency partial output for short turns.

```sh
sh scripts/realtime-asr.sh check
# Use an idle GPU and the actual existing model cache and image.
HF_CACHE=/path/to/cache ASR_GPU_ID=0 sh scripts/realtime-asr.sh start
sh scripts/realtime-asr.sh logs
# After ready, use a speech WAV longer than 10 seconds; install websockets in the client environment.
python3 scripts/realtime-asr-smoke.py speech-16k.wav
sh scripts/realtime-asr.sh stop
```

The start script and smoke test default to Qwen3-ASR-0.6B. For 1.7B, override ASR_MODEL at start, --model in the smoke test, and OMNI_STREAMING_ASR_MODEL in the Cascade environment.
The smoke test fails unless a nonempty transcription.delta is received before final commit.

Integration blocker: the current Cascade plugin advertises supports_turn_commit_only and
uses CommitBuffer. Its plan_append rejects non-final payloads. A model architecture override
alone cannot change this behavior. The next integration must connect live audio to the native
ASR stream, use Smart Turn as finalization authority, route exactly one final transcript through
the existing Judge and LLM, and preserve cancellation, session isolation and listen_only.
Do not emit fake partial events or bypass Judge by using the current text-only path.

References: https://docs.vllm.ai/en/latest/serving/online_serving/speech_to_text/
and https://docs.vllm.ai/en/stable/models/supported_models/

## Experimental Cascade integration

Set `OMNI_STREAMING_ASR=1` in .env.unified and start the upstream Realtime ASR service using the existing script on a GPU with sufficient free memory. The default `0` keeps the original batch path. Headless deployment uses the loopback URL; unified container deployment needs an explicitly reachable URL. Rebuild the backend image and recreate the pipeline after changing the flag. The existing batch ASR stage is still loaded as a fallback, so this version requires extra VRAM; use a separate GPU for the Realtime service. This is NOT the final single-weight Stage architecture.

Audio is sent to the official Realtime socket as accepted PCM arrives, while native Smart Turn retains commit authority. The final text is used only for an exact matching committed payload; merged, empty, timed-out or failed turns use existing batch ASR. The final text enters the configured chat_yes_no Judge or LLM, never partial text. Logs report whether a genuine delta preceded commit. Partial WebUI events and streaming-specific Stage timing are not implemented yet. GPU validation, cancellation, overlap, multi-session and tool regression are required. The official upstream segment duration may be five seconds; use long speech for the strict precommit test. Do not expose the ASR socket publicly.

### Configurable streaming segment

The standalone ASR startup script defaults to `OMNI_STREAMING_ASR_SEGMENT_MS=1000`. It applies a guarded patch to the installed upstream model inside the container before launching vLLM (no image rebuild). Override with `OMNI_STREAMING_ASR_SEGMENT_MS=2000 sh scripts/realtime-asr.sh start` after removing the previous container. The original upstream setting is 5000 ms. Short segments may reduce recognition quality and split words; compare actual transcripts. The server logs the effective segment duration. If the installed upstream source differs, startup fails explicitly rather than silently using 5 seconds.

### Repeated audio segment diagnostic

The Realtime ASR sidecar now disables prefix caching and the multimodal processor cache, and gives every segment a unique audio UUID. This is a targeted diagnostic/workaround for repeated recognition across equal-length segments, not a proven fix for upstream streaming KV/encoder state. Keep the 1000 ms window for A/B comparison. If repetitions persist, investigate the resumable request's encoder state and audio positions; do not hide repeated text via deduplication.

### Single-turn scheduler reset (vLLM 0.34.0)

The Qwen3-ASR realtime model produces standalone ChatML prompts. Generic resumable scheduling appends prior ASR outputs to subsequent prompts, causing historical transcript repetition even with prefix and MM processor caches disabled. The sidecar now applies a scoped backport of [vLLM PR #56218](https://github.com/vllm-project/vllm/pull/56218): discard prior segment tokens, multimodal features, KV blocks and block hashes together, release the runner slot, and restart prefill with the next segment under the same native Realtime request. Other model architectures are not changed. The 1000 ms window and unique UUIDs remain unchanged. This is a correctness-first per-segment reset, not cross-segment acoustic context or stable-window KV reuse. The installed scheduler must match the guarded 0.34.0 layout; otherwise startup fails explicitly. GPU regression testing is required.
