# 系统架构

OmniDuplex 以 vLLM-Omni 原生 Duplex Runtime 为核心。对外通过 OD-v2 Realtime Gateway 接入，推理使用 Native Head 与独立 Stage 池。共享 `cascade` 支持按应用选择本地或 API ASR、LLM、TTS，Judge 在本地执行。

![当前共享流式级联架构](architecture-current.svg)

## 流式级联与轮次控制

- **流式 ASR**：已实现支持流式协议的 API ASR。在发声期间持续上传音频并接收可修订的 partial；Head 的 VAD / Smart Turn 确认轮次结束后，取得与当前输入关联的完整 ASR Final。Provider 自身分句与 partial 不等同于平台判停。当前本地 ASR 采用非流式识别，非流式 API ASR 同样在提交后处理。
- **流式语义打断（IJ）**：采用语义打断策略且旧回复仍在生成或播放期间，同一输入的 ASR partial 可交给本地 Interrupt Judge，无需等待轮次判停和最终转写，即可决定打断（INTERRUPT）、保持（KEEP）或继续等待（WAIT）。此路径只控制旧回复，不触发新的 LLM 回复；非流式 ASR 和普通文本输入不经过 partial IJ。
- **最终回复判定（RJ）**：完整 ASR Final 在轮次确认后交给 Response Judge；语义策略下，完整文本输入同样直接经过 RJ。RJ 为 YES 时允许新回复（语义重叠时取消旧回复）；NO 时不生成新回复，仍可继续的旧回复保持或恢复播放。若 IJ 已提前取消旧回复，则不能恢复。其他打断策略遵循 [Realtime 协议](REALTIME_WIRE.md)。
- **增量 TTS**：LLM 流式生成的可朗读文本按支持的增量策略送入 TTS，不必等完整回复。既支持本地 Talker + Code2Wav 的流式音频输出，也支持已适配的 API 流式 TTS。纯文本输出跳过 TTS；文字直接播报绕过 ASR、Judge 和 LLM。

Smart Turn、Overlap、Cancellation 和播放状态属于 Runtime 会话控制，不是独立推理 Stage。实际 ASR/TTS 的流式协议、模型能力和连接复用范围以 [API ASR](API_ASR.md)、[API LLM](API_LLM.md)、[API TTS](API_TTS.md) 为准；本地流式 ASR 实验已冻结，不作为当前已实现的产品能力。

## 实时数据面与控制面

- **Realtime Gateway**：SDK 与 Playground 统一通过 Console API 的 WebSocket 入口连接。Gateway 负责认证、应用及模型授权、实例路由、工具权限和 Trace；Native Head 负责会话控制与原生 Stage 调度。现有直连 Native WebUI 用于内部联调，不是公共业务接入方式。
- **共享推理实例**：每实例一个逻辑 Head，按已授权应用路由选择本地 StagePool 或 API Worker。API Worker 使用私有 Unix Socket 与版本化 Resolver；流式状态与响应、会话、轮次及请求身份绑定。原生 Orchestrator / Coordinator 保持执行与副本调度职责，取消时丢弃迟到输出，不静默切换模型或跨会话重放。
- **管理与运维**：Console 管理应用、密钥、模型、工具和会话，支持实例健康检测、可选路由池、最少连接数分配及维护排空。每台推理主机部署一个 Node Agent，通过独立授权提供资源监控与 Stage 运维控制；Agent 不参与 Realtime 会话调度。详见 [控制台](CONSOLE.md)、[推理服务](INFERENCE_SERVICES.md)、[部署手册](DEPLOYMENT.md)。

## 设计原则与实际边界

- 原生优先：复用 vLLM-Omni Duplex Runtime、Orchestrator、Stage 调度、Plugin、Connector 和 Realtime API，不另建推理调度器。
- 模型模块化：ASR、Judge、LLM、TTS 独立配置，按实际模型能力处理参数、模板、工具与流式边界。
- 独立部署：共享级联、MiniCPM-o 端到端和 AURA 2 分别声明能力；不将不同 Pipeline 的模型、容量或隔离结果混为一谈。Native Master 整代重启仍需协调排空，不能视为无损热重启。
- 当前公共接入仍为 Console Gateway，Envoy 网关迁移不是现行架构；未来设计和开发、验收状态由 [Issue / Project](ROADMAP.md) 管理。

架构图描述当前已实现功能，不代表所有模型、GPU、Provider 或并发条件均已验收；实际放行证据见 [验证规范](VALIDATION.md)。
