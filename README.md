# OmniDuplex

[English](README.en.md) | 简体中文

基于 vLLM-Omni 原生 Duplex Runtime 和 Realtime 协议的自部署全双工语音交互平台，支持全级联（ASR、LLM、TTS 支持按应用选本地或 API）、MiniCPM-o 端到端及 AURA 2，并提供独立管理控制台。

[![说话的时候，也在听。观看 OmniDuplex 1.0 中文发布片](docs/media/omniduplex-1.0-zh.jpg)](https://obs.njueai.cn:8442/omniduplex/films/1.0/omniduplex-1.0-zh.mp4)

**OmniDuplex 1.0 发布片**（60 秒） · [观看中文版](https://obs.njueai.cn:8442/omniduplex/films/1.0/omniduplex-1.0-zh.mp4) · [English](https://obs.njueai.cn:8442/omniduplex/films/1.0/omniduplex-1.0-en.mp4)

![共享流式级联架构](docs/architecture-current.svg)

## 构建与部署

需要 Linux、Docker Compose v2；本地推理另需 NVIDIA Container Toolkit 和模型缓存。控制台无需 GPU。

```sh
git clone https://github.com/leslie2046/OmniDuplex.git
cd OmniDuplex
# 构建全部项目镜像；PUSH=1 时推送至配置的仓库
# 在 .env.build 设置 PUSH=1 和镜像标签
sh scripts/build-all.sh
```

部署机：

```sh
sh scripts/pipeline.sh init
# 编辑模型缓存、镜像及 GPU 配置后，选择一种流水线
sh scripts/pipeline.sh cascade pull
sh scripts/pipeline.sh cascade start
sh scripts/pipeline.sh cascade ps
# 每台推理宿主机单独启动一个 Node Agent（先配置项目映射）
sh scripts/pipeline.sh agent pull
sh scripts/pipeline.sh agent start

sh scripts/console.sh init
# 编辑 .env.console，配置镜像、网络、站点、数据库与身份认证
sh scripts/console.sh pull
sh scripts/console.sh start
```

`cascade` 为本地与 API 模型共享级联部署；其他流水线包括纯本地 `cascade_judge_9b`、`e2e`、`aura`。切换同卡流水线前先停止已有服务。首次管理员初始化、网络接入、镜像标签、升级与回滚见[部署手册](docs/DEPLOYMENT.md)。

## 文档导航

- [完整文档索引](docs/README.md)
- [系统架构](docs/ARCHITECTURE.md)
- [2.0 技术规划](docs/ROADMAP.md) · [开发与验收（私有 Project）](https://github.com/users/leslie2046/projects/1)
- [构建、部署与运维](docs/DEPLOYMENT.md)
- [控制台设计](docs/CONSOLE.md)
- [开发协作规则](AGENTS.md)

功能状态以实际验收为准；实验性能力不代表生产可用。
