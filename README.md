# OmniDuplex

Self-hosted AURA full-duplex voice lab powered by vLLM-Omni v0.34.0.

## Quick start

Requires Linux, Docker Compose, NVIDIA Container Toolkit and a dedicated GPU. First deployment targets a single L20; VRAM fit is not yet hardware-validated.

```sh
cp .env.example .env
sh scripts/prepare.sh
docker compose up -d
docker compose logs -f aura
```

Open http://localhost:8080 (or use SSH port forwarding `ssh -L 8080:127.0.0.1:8080 user@server`). For remote browser access configure an authenticated HTTPS reverse proxy; microphone capture requires a secure context. Do not expose the unauthenticated inference endpoint publicly.

AURA v1 uses turn-commit duplex, not incremental ASR-to-LLM prefill. The browser uses local energy-based VAD or manual commit; it keeps listening during playback. Metrics are client-observed, not GPU stage timings. See the [upstream example](https://github.com/vllm-project/vllm-omni/tree/v0.34.0/examples/online_serving/aura_omni).

## Status

Initial experimental implementation; GPU integration and browser audio tests are required before production use.
