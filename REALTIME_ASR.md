# Native vLLM Realtime ASR (experimental validation)

This is an isolated upstream vLLM ASR service, NOT yet integrated into the Omni Duplex pipeline.
The existing Cascade ASR stage remains unchanged. Do not run both on a GPU without budgeting
the extra model weights and KV cache. The script uses the existing backend image and native
Qwen3ASRRealtimeGeneration class; it does not implement ASR inference.

Official supported-model examples list Qwen3-ASR-0.6B; 1.7B is the candidate to validate.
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

To test the officially listed 0.6B, set ASR_MODEL=Qwen/Qwen3-ASR-0.6B for start
and pass --model Qwen/Qwen3-ASR-0.6B to the smoke test.
The smoke test fails unless a nonempty transcription.delta is received before final commit.

Integration blocker: the current Cascade plugin advertises supports_turn_commit_only and
uses CommitBuffer. Its plan_append rejects non-final payloads. A model architecture override
alone cannot change this behavior. The next integration must connect live audio to the native
ASR stream, use Smart Turn as finalization authority, route exactly one final transcript through
the existing Judge and LLM, and preserve cancellation, session isolation and listen_only.
Do not emit fake partial events or bypass Judge by using the current text-only path.

References: https://docs.vllm.ai/en/latest/serving/online_serving/speech_to_text/
and https://docs.vllm.ai/en/stable/models/supported_models/
