# OmniDuplex

English | [简体中文](README.md)

Self-hosted full-duplex realtime voice platform based on native vLLM-Omni Duplex Runtime and Realtime API. Supports full cascade with per-app local or hosted ASR, LLM and TTS, MiniCPM-o end-to-end and AURA 2, with an independent management console.

[![Speaking. Still listening. Watch the OmniDuplex 1.0 launch film in English](docs/media/omniduplex-1.0-en.jpg)](https://obs.njueai.cn:8442/omniduplex/films/1.0/omniduplex-1.0-en.mp4)

**OmniDuplex 1.0 launch film** (60 seconds) · [Watch in English](https://obs.njueai.cn:8442/omniduplex/films/1.0/omniduplex-1.0-en.mp4) · [中文版](https://obs.njueai.cn:8442/omniduplex/films/1.0/omniduplex-1.0-zh.mp4)

![Shared streaming cascade architecture](docs/architecture-current.svg)

## Build and deploy

Linux and Docker Compose v2 are required; local inference also requires NVIDIA Container Toolkit and cached model weights. The console does not require a GPU.

```sh
git clone https://github.com/leslie2046/OmniDuplex.git
cd OmniDuplex
PUSH=1 sh scripts/build-all.sh
```

On the deployment host:

```sh
cp -n .env.pipeline.example .env.pipeline
# Configure image, model cache and GPU settings.
sh scripts/pipeline.sh cascade pull
sh scripts/pipeline.sh cascade start
sh scripts/pipeline.sh cascade ps
sh scripts/console.sh init
# Configure .env.console before starting.
sh scripts/console.sh pull
sh scripts/console.sh start --skip-build
```

`cascade` is the shared deployment for local and API models. Other pipelines: local-only `cascade_judge_9b`, `e2e`, `aura`. Stop existing GPU workloads before switching. See the deployment guide for administrator setup, networking, tags and upgrades.

## Documentation

- [Documentation index](docs/README.md)
- [Architecture](docs/ARCHITECTURE.md)
- [2.0 technical roadmap](docs/ROADMAP.md) · [Development and acceptance (private project)](https://github.com/users/leslie2046/projects/1)
- [Deployment](docs/DEPLOYMENT.md)
- [Console design](docs/CONSOLE.md)
- [Contributor instructions](AGENTS.md)

Detailed technical documentation is maintained in Chinese as the canonical source. Implementation status does not imply production validation.

### Deployment configuration

Use `scripts/build-all.sh`, `scripts/console.sh` and `scripts/pipeline.sh` as the public entries. The optional build environment is `.env.build`; Console and inference use `.env.console` and `.env.pipeline`. One `omniduplex-node-agent` per inference host exposes project-scoped monitoring and restricted stage control with different tokens. See [deployment and migration](docs/DEPLOYMENT.md#node-agent). Never expose the agent directly to the public network.
