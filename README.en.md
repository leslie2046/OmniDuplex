# OmniDuplex

English | [简体中文](README.md)

Self-hosted full-duplex realtime voice platform based on native vLLM-Omni Duplex Runtime and Realtime API. Supports local and API cascades, MiniCPM-o end-to-end and AURA 2, with an independent management console.

![Architecture](docs/architecture-current.svg)

## Build and deploy

Linux and Docker Compose v2 are required; local inference also requires NVIDIA Container Toolkit and cached model weights. The console does not require a GPU.

```sh
git clone https://github.com/leslie2046/OmniDuplex.git
cd OmniDuplex
PUSH=1 sh scripts/build-all.sh
```

On the deployment host:

```sh
cp -n .env.unified.example .env.unified
# Configure image, model cache and GPU settings.
sh scripts/pipeline.sh cascade_judge_9b pull
sh scripts/pipeline.sh cascade_judge_9b start
sh scripts/pipeline.sh cascade_judge_9b ps
sh scripts/console.sh init
# Configure .env.console before starting.
sh scripts/console.sh pull
sh scripts/console.sh start --skip-build
```

Other pipelines: `cascade_judge_api`, `e2e`, `aura`. Stop existing GPU workloads before switching. See the deployment guide for administrator setup, networking, tags and upgrades.

## Documentation

- [Documentation index](docs/README.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Implementation plan and progress](docs/ROADMAP.md)
- [Deployment](docs/DEPLOYMENT.md)
- [Console design](docs/CONSOLE.md)
- [Contributor instructions](AGENTS.md)

Detailed technical documentation is maintained in Chinese as the canonical source. Implementation status does not imply production validation.
