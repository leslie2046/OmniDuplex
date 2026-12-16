# 系统架构

## 架构设计

### 当前实现

![当前全级联架构](architecture-current.svg)

Smart Turn、Overlap 和 Cancellation 属于 Runtime 会话控制，并非独立推理 Stage。语音轮次在 ASR 后经过 Response Judge，纯文本输出可绕过 TTS。架构图展示整段文本合成路径（当前默认启用增量 TTS），并非所有代码路径都已经通过 GPU 验证。

### 目标流式架构

![目标全链路流式架构](architecture-target.svg)

目标是用户说话期间增量 ASR，原生 Smart Turn 控制轮次提交，Response Judge 判定是否回复，LLM 生成过程中增量驱动 TTS。部分转写不能直接触发回复。目标图不代表全部功能已经实现。

### 设计原则

- **原生优先**：复用 vLLM-Omni Duplex Runtime、Orchestrator、Stage 调度、Plugin、Connector 和 Realtime API，不另建调度器或自定义通信协议。
- **独立级联**：不依赖 AURA 专用模型、Token、输入缓冲、Parser 或 Plugin。
- **模型模块化**：ASR、Judge、LLM、TTS 独立配置，使用模型原生 Chat Template 和 Tool Parser。
- **统一部署**：一个后端镜像、多套 Pipeline 配置、一个 WebUI；缺失的通用能力优先考虑向上游贡献。

## 控制平面

控制台独立部署，通过应用绑定选择推理流水线。身份、应用、密钥及工具授权由 Console 管理；原生 Runtime 负责实时会话及模型 Stage。详见 [控制台设计](CONSOLE.md)、[流水线](PIPELINES.md)、[推理服务](INFERENCE_SERVICES.md)。

推理主机各自运行一个 Node Agent（Monitor 与 Stage Control 模块），Console 通过独立 token 按项目集中访问；详见 [部署拓扑](DEPLOYMENT.md#node-agent)。
