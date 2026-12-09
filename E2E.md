# Independent end-to-end backend (MiniCPM-o 4.5)

This is a **separate** vLLM-Omni native full-duplex model deployment. It does
not change, rebuild, proxy through, or stop the AURA deployment. The existing
AURA Compose project, AURA configuration and WebUI are not modified.

- Native model: `openbmb/MiniCPM-o-4_5`
- Runtime image: `60.171.108.62:6000/leslie2046/vllm-omni:e2e-v0.34.0` (built in `leslie2046/vllm-omni`, branch `e2e`)
- API: `WS /v1/realtime?duplex=1`, `POST /v1/chat/completions`,
  `GET /v1/models`, `GET /health`
- Default bind: `127.0.0.1:8093` (not exposed publicly)
- Compose project: `omniduplex-e2e` (AURA uses `omniduplex-v2`)
- Hardware: single large-memory NVIDIA GPU initial experiment; **L20 46 GB
  has not been verified** for this release/profile. Start with one client.

MiniCPM-o 4.5 directly understands multimodal user input and produces
model-conditioned text and 24 kHz speech. Its *internal* Thinker, Talker and
Code2Wav stages are part of one model-serving pipeline. No standalone ASR,
general-purpose LLM, or Qwen TTS service is configured.

## Build and publish the runtime image (build host only)

The image is built in the [vllm-omni e2e branch](https://github.com/leslie2046/vllm-omni/tree/e2e), not here. On the registry/build host, from the vllm-omni checkout:

```sh
git fetch origin e2e
git switch e2e
git pull --ff-only origin e2e
PUSH=1 IMAGE_REPOSITORY=localhost:6000/leslie2046/vllm-omni \
  bash scripts/build-e2e.sh e2e-v0.34.0
```

See [E2E_BUILD.md](https://github.com/leslie2046/vllm-omni/blob/e2e/E2E_BUILD.md). The tag must be built and pushed before preparing the inference server. The deployment host must already trust the registry; for an existing AURA host use its registry configuration unchanged.

## Prepare (inference host)

Requires Docker Compose v2, NVIDIA Container Toolkit, access to the image
registry and model files, and sufficient free GPU memory and disk space.

```sh
git pull --ff-only origin main
cp .env.e2e.example .env.e2e
# Adjust E2E_GPU_ID, E2E_HF_CACHE, HF_ENDPOINT before running.
sh scripts/e2e.sh prepare
```

`prepare` pulls **only the prebuilt e2e image** from the registry and downloads the model to the
persistent cache (online). Running inference defaults to HF_HUB_OFFLINE=1.
The default cache path matches AURA's default and may be reused without
changing AURA. If your AURA .env uses a different `HF_CACHE`, configure
`E2E_HF_CACHE` accordingly.

The upstream-runtime-derived image includes the `step-audio2==1.0.0` dependency needed by Code2Wav. The image is built and checked in the separate vllm-omni repository. OmniDuplex does not install packages or build runtime images. AURA is unaffected.

## L20 memory profile (experimental)

The Compose service explicitly mounts `deploy/minicpmo_4_5_l20.yaml` and selects it using `--deploy-config`. The v0.34.0 upstream CUDA profile allocated fixed 8/4 GiB KV pools and two Code2Wav replicas; startup on the L20 failed while loading Code2Wav. This profile uses 2/1 GiB KV pools, one replica, one session, 8192 Thinker context, smaller multimodal profiling limits, eager execution and disabled inner vocoder CUDA graphs/MPS. Stage 1 retains its upstream K-step speculative settings and stop token. This is a first-pass configuration, not GPU-qualified. Lower context and eager execution may reduce session length and throughput. Verify memory and audio continuity before increasing limits.

For an already downloaded model and pulled image, update without preparing again:

```sh
sh scripts/e2e.sh stop
git pull --ff-only origin main
sh scripts/e2e.sh start
sh scripts/e2e.sh logs
```

Check free GPU memory before starting; other GPU workloads can still cause OOM. No AURA files or runtime image are changed.

## Start, observe, stop

```sh
sh scripts/e2e.sh start
sh scripts/e2e.sh ps
sh scripts/e2e.sh logs
sh scripts/e2e.sh smoke
sh scripts/e2e.sh realtime-check
sh scripts/e2e.sh stop
```

If AURA is running, `start` stops **with an error, leaving AURA running**.
On one L20, do not co-locate both large models without a measured VRAM budget.
With a separate available GPU, set `E2E_GPU_ID` in `.env.e2e` and explicitly
run `E2E_ALLOW_CONCURRENT=1 sh scripts/e2e.sh start`. This bypasses only the
script's AURA-running guard; it does not manage either GPU or AURA.

The HTTP smoke checks health, model listing and text generation. The Realtime
check tests the native duplex WebSocket session handshake and advertised
capabilities. Neither substitutes for an end-to-end microphone/audio-output
test or a measured latency/concurrency benchmark.

## API examples

```sh
curl -fsS http://127.0.0.1:8093/health
curl -fsS http://127.0.0.1:8093/v1/models

curl -fsS http://127.0.0.1:8093/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"openbmb/MiniCPM-o-4_5","messages":[{"role":"user","content":"你好，请简短介绍自己"}],"modalities":["text"]}'
```

Native continuous audio: `ws://127.0.0.1:8093/v1/realtime?duplex=1`.
For a *full* speech test, use upstream vLLM-Omni v0.34.0's
`examples/online_serving/minicpmo/realtime_duplex_demo.py` with a 16 kHz,
mono PCM16 WAV. It streams text/audio and saves the 24 kHz output:

```sh
python examples/online_serving/minicpmo/realtime_duplex_demo.py \
  --url 'ws://127.0.0.1:8093/v1/realtime?duplex=1' \
  --model openbmb/MiniCPM-o-4_5 \
  --input-wav ./test_16k_mono.wav \
  --output-dir /tmp/minicpm-e2e-smoke
```

The example is in **the upstream vLLM-Omni source checkout**, not in this
OmniDuplex repository. Run it on a machine where that example and dependencies
are available.

### Browser access and compatibility

The shared WebUI supports AURA (default) and MiniCPM native duplex. Select the backend under Settings / Voice. MiniCPM uses continuous PCM16 audio, camera frames at model unit boundaries, native listen/speak and playback ACKs. AURA-only settings are hidden. The MiniCPM WebSocket uses `autostart=0` so the first `session.update` creates the session with optional `instructions`. With `?model=` alone, the server opens a default session before reading the client message, and changing instructions afterwards is rejected. Reply language (Chinese/English) is a prompt preference, not a hard decoder language switch. Leave language on Auto and instructions blank for the upstream default. Changes require reconnecting. Native latency uses the server speech-ended event when present or an approximate browser RMS last-voiced timestamp (marked ≈). This measurement never gates audio or drives commits/interruptions, and differs from AURA’s ASR-based TTFT/TTFA. No sidecar ASR is added; native transcripts are displayed if received, otherwise the user bubble indicates no transcript. MiniCPM supports an optional WAV reference voice (up to 5 MiB, held only in the page), sent via the official ref_audio field at session creation.

On an existing AURA host, recreate only WebUI and attach it to the shared E2E network:

```sh
sh scripts/e2e.sh start
docker compose -p omniduplex-v2 -f docker-compose.v2.yml up -d --no-deps --force-recreate --pull never webui
sh scripts/e2e.sh webui-connect
```

Repeat webui-connect after WebUI recreation. The AURA Compose and backend remain unchanged. On one L20, stop the current model manually before starting the other. The UI does not manage GPU processes. Browser media requires HTTPS or localhost. MiniCPM tool calls and independent text turns are not supported.

For remote access, use `ssh -L 8093:127.0.0.1:8093 user@server` or put a
separately authenticated TLS reverse proxy in front of the E2E API. Do not
expose the unrestricted inference endpoint publicly.

## Upstream references

- https://github.com/vllm-project/vllm-omni/blob/v0.34.0/examples/online_serving/minicpmo/README.md
- https://github.com/vllm-project/vllm-omni/blob/v0.34.0/vllm_omni/deploy/minicpmo_4_5.yaml
- https://github.com/vllm-project/vllm-omni/blob/v0.34.0/docs/serving/realtime_duplex_api.md

Test full-duplex overlap, audio continuity, TTFT/TTFA, GPU peak VRAM and
multimodal handling on your actual hardware before production use.
