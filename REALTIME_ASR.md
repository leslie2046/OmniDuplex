# Native vLLM Realtime ASR (experimental validation)

This is an isolated upstream vLLM local streaming ASR experiment, not a supported Cascade deployment path. Local streaming integration was closed as not planned ([#221](https://github.com/leslie2046/OmniDuplex/issues/221)); supported managed API streaming ASR is separate ([API ASR](docs/API_ASR.md)).
The existing Cascade ASR stage remains unchanged. Do not run both on a GPU without budgeting
the extra model weights and KV cache. The script uses the existing backend image and native
Qwen3ASRRealtimeGeneration class; it does not implement ASR inference.

Qwen3-ASR-0.6B is the default streaming model; 1.7B remains an optional candidate. The supported batch Cascade now defaults to 0.6B; local streaming remains frozen.
The upstream native implementation has used five-second audio segments; check the installed
version rather than assuming low-latency partial output for short turns.

```sh
sh scripts/_realtime-asr.sh check
# Use an idle GPU and the actual existing model cache and image.
HF_CACHE=/path/to/cache ASR_GPU_ID=0 sh scripts/_realtime-asr.sh start
sh scripts/_realtime-asr.sh logs
# After ready, use a speech WAV longer than 10 seconds; install websockets in the client environment.
python3 scripts/realtime-asr-smoke.py speech-16k.wav
sh scripts/_realtime-asr.sh stop
```

The start script and smoke test default to Qwen3-ASR-0.6B. For 1.7B, override ASR_MODEL at start, --model in the smoke test, and OMNI_STREAMING_ASR_MODEL in the Cascade environment.
The smoke test fails unless a nonempty transcription.delta is received before final commit.

An architecture override alone does not provide a safe streaming path. If a future local experiment is reopened, it must preserve Head/Smart Turn finalization, exactly one final transcript, cancellation, session isolation and actual partial evidence. Do not emit fake partial events or bypass Judge.

References: https://docs.vllm.ai/en/latest/serving/online_serving/speech_to_text/
and https://docs.vllm.ai/en/stable/models/supported_models/

## Experimental Cascade integration

**Frozen integration:** official unified and stages Compose configurations now force `OMNI_STREAMING_ASR=0`. A stale `.env.pipeline` setting of 1 previously triggered `OmniStageModelConfig.hf_config` access during headless initialization and crashed Head. The experimental adapter is retained for future development, not supported for deployment. Standalone ASR experiments remain available through `scripts/_realtime-asr.sh` and `scripts/realtime-asr-smoke.py`. The local batch ASR remains the supported local path. Managed API streaming is independently selected and implemented.

Audio is sent to the official Realtime socket as accepted PCM arrives, while native Smart Turn retains commit authority. The final text is used only for an exact matching committed payload; merged, empty, timed-out or failed turns use existing batch ASR. The final text enters the configured chat_yes_no Judge or LLM, never partial text. Logs report whether a genuine delta preceded commit. Partial WebUI events and streaming-specific Stage timing are not implemented yet. GPU validation, cancellation, overlap, multi-session and tool regression are required. The official upstream segment duration may be five seconds; use long speech for the strict precommit test. Do not expose the ASR socket publicly.

### Configurable streaming segment

The standalone ASR startup script defaults to `OMNI_STREAMING_ASR_SEGMENT_MS=1000`. It applies a guarded patch to the installed upstream model inside the container before launching vLLM (no image rebuild). Override with `OMNI_STREAMING_ASR_SEGMENT_MS=2000 sh scripts/_realtime-asr.sh start` after removing the previous container. The original upstream setting is 5000 ms. Short segments may reduce recognition quality and split words; compare actual transcripts. The server logs the effective segment duration. If the installed upstream source differs, startup fails explicitly rather than silently using 5 seconds.

### Repeated audio segment diagnostic

The Realtime ASR sidecar now disables prefix caching and the multimodal processor cache, and gives every segment a unique audio UUID. This is a targeted diagnostic/workaround for repeated recognition across equal-length segments, not a proven fix for upstream streaming KV/encoder state. Keep the 1000 ms window for A/B comparison. If repetitions persist, investigate the resumable request's encoder state and audio positions; do not hide repeated text via deduplication.

### Single-turn scheduler reset (vLLM 0.36.0)

The Qwen3-ASR realtime model produces standalone ChatML prompts. Generic resumable scheduling appends prior ASR outputs to subsequent prompts, causing historical transcript repetition even with prefix and MM processor caches disabled. The sidecar now applies a scoped backport of [vLLM PR #56218](https://github.com/vllm-project/vllm/pull/56218): discard prior segment tokens, multimodal features, KV blocks and block hashes together, release the runner slot, and restart prefill with the next segment under the same native Realtime request. Other model architectures are not changed. The 1000 ms window and unique UUIDs remain unchanged. This is a correctness-first per-segment reset, not cross-segment acoustic context or stable-window KV reuse. The length limit applies to the new ASR segment alone. The scheduler retains upstream queue accounting and the accepted/dropped result. The installed scheduler must match the guarded 0.36.0 layout; otherwise startup fails explicitly. GPU regression testing is required.
