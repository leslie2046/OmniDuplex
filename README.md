# OmniDuplex

## Native unified backend migration

See [native deployment](deploy/native/README.md). MiniCPM-o and an experimental Cascade pipeline target one official vLLM-Omni image. The legacy deployment below remains available for rollback.

Self-hosted AURA 2 full-duplex console with Qwen3-ASR and Qwen3-TTS served by vLLM-Omni.

## Quick start

Requires Linux, Docker Compose, NVIDIA Container Toolkit and a GPU. See the [L20 deployment guide](AURA2.md) for Docker and registry setup.

```sh
# For a fresh checkout without an existing .env
cp .env.example .env
sh scripts/aura-v2.sh prepare
sh scripts/aura-v2.sh start
sh scripts/aura-v2.sh logs
```

Open http://localhost:8080. For browser access from another machine, use SSH port forwarding, for example `ssh -L 8080:127.0.0.1:8080 user@server`, or use an authenticated HTTPS reverse proxy for microphone access.

Smart Turn controls automatic speech commits. AURA's Silent/Respond decision controls whether the session answers. Proactive visual turns can be enabled in session settings. The browser measures TTFT and TTFA from received Realtime events.
