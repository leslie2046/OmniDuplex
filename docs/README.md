# 文档索引

按任务选择文档，不需要通读全部。

| 主题 | 权威入口 |
| --- | --- |
| 原生引擎与 Stage 共享审计 | [P0-AUDIT](P0-AUDIT.md) |
| 系统架构 | [ARCHITECTURE](ARCHITECTURE.md) |
| 实施计划、状态和验收 | [OmniDuplex Development](https://github.com/users/leslie2046/projects/1)、[Project 导航](ROADMAP.md)、[验收矩阵](VALIDATION.md#20-验证矩阵) |
| 构建、部署与运维 | [DEPLOYMENT](DEPLOYMENT.md)、[原生构建补充](../deploy/native/README.md) |
| 原生流水线跨主机部署 | [多节点配置、扩缩容、故障恢复与实机验收](NATIVE_CLUSTER.md) |
| 应用密钥接入 | 控制台「API 文档」 `/guide` · [Realtime API 正文](../console/src/realtime-api.md) |
| 控制台功能设计 | [CONSOLE](CONSOLE.md)、[应用](APPS.md) |
| 推理服务 | [INFERENCE_SERVICES](INFERENCE_SERVICES.md)、[API Provider 接入通用规范](API_PROVIDER.md)、[API ASR](API_ASR.md)、[API LLM](API_LLM.md)、[API TTS](API_TTS.md)、[端到端](END_TO_END.md) |
| 观测与告警 | [OPENTELEMETRY](OPENTELEMETRY.md)、[告警设置](console-alert-settings.md) |
| 开发测试 | [协作规则](../AGENTS.md)、[前端](../console/README.md)、[后端](../console/backend/README.md)、[推理验收](VALIDATION.md)、[Realtime 测试共享配置](REALTIME_TEST_CONFIG.md) |
| Android SDK（Java/AAR） | [Android SDK 集成、API 与验证](../sdk/android/README.md) |
| Realtime 公共事件协议 | [OD-v2 公共上下行事件](REALTIME_WIRE.md) |
| Realtime 性能基准 | [全本地 / 全 API 多并发脚本](REALTIME_PERFORMANCE.md) |
| 工具与实验 | [客户端工具](../CLIENT_TOOLS.md)、[实时 ASR](../REALTIME_ASR.md)、[Pipecat](../PIPECAT.md) |
| UI 设计 | [前端信息与说明文案规范](design/frontend-content.md)、[设计档案](design/console/index.html)、[视觉规范](design/console/design-system.html)、[验收记录](design/console/REVIEW.md) |

README 仅维护简介、快速开始与导航。计划文档不重复接口契约；接口以代码及 OpenAPI 为准。开发进度、迭代过程及人工验收只在 Issue/Project 管理，不重复维护阶段状态表。历史源码审计按固定版本保留，设计原型保留作为视觉验收依据。
