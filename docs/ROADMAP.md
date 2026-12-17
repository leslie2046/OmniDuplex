# 实施计划与完成进度

唯一状态来源。状态必须以真实环境验收为准；代码合并、构建及单测不能单独标记已完成。

| 状态 | 定义 |
| --- | --- |
| 待开发 | 尚未开始开发 |
| 开发中 | 已开始开发，但约定功能范围尚未实现完整 |
| 待验证 | 约定功能已实现，等待实际环境功能验收 |
| 已完成 | 开发完成，且对应功能在实际环境验证通过 |
| 已冻结 | 暂停开发，等待上游支持或技术方案调整 |

代码提交、PR 合并、镜像构建或单元测试通过均不能单独作为“已完成”的依据。实际验收通过后才更新状态；若仍有未实现的功能，维持“开发中”，或拆分为独立任务。

## 推理运行时

| ID | 功能 | 状态 | 实现情况 | 剩余验收 | 优先级 |
| --- | --- | --- | --- | --- | --- |
| 0 | 原生全级联架构 | 开发中 | 普通/带 Judge 的 Cascade；9B 单容器及 Headless 分容器已运行，故障恢复待验证。 | 回归验证独立 Stage、单 Stage 重注册、跨 Master 重启的权重保留，确认运行路径无 AURA 专用依赖。 | P0 |
| 1 | 标准 Realtime 协议 | 待验证 | 原生 WebSocket 会话、音频、对话、响应及工具事件基础接入。 | 使用 WebUI 和独立客户端验证标准会话、错误、取消及响应事件。 | P0 |
| 2 | Streaming TTS | 待验证 | 单轮 Talker 增量输入，待 GPU 验证跨句语气、首音延迟和打断。 | 保持回归 | — |
| 4 | 打断与回复策略 | 待验证 | 原生 Response Judge、有限历史上下文、Overlap 和取消基础实现。 | 验证真实打断、旁人说话、静默、继续说话、拒绝回复及过期音频隔离。 | P1 |
| 5 | 原生 Smart Turn | 待验证 | 原生 Semantic VAD 灵敏度、语音打断与 listen_only 播放期间聆听；通过最小兼容补丁解耦自动轮次检测与打断，GPU 验收待完成。 | 验证自然停顿、未完句、自然结束及与 Judge 的协同。 | P1 |
| 6 | TTS 音色与提示词 | 待验证 | WebUI 和会话字段支持 CustomVoice 发音人、语言、风格指令，重新连接后应用，真实模型验收待完成。 | 按模型能力校验音色、语言和指令，验证会话热更新。 | P2 |
| 7 | LLM 系统提示词 | 待验证 | 会话 instructions、原生 Chat Template 及业务上下文。 | 验证会话内更新、跨轮保留及后续回复生效。 | P2 |
| 8 | Tools / MCP | 待验证 | 浏览器执行 Function，Head 发现并执行 MCP 工具；超时、取消、凭据隔离等边界待验收。 | 验证 MCP 调用、超时、取消、CORS 与凭据隔离；FC/ReAct 已完成。 | P2 |
| 9 | 模型与推理参数 | 开发中 | 部署模型、显存预算、LLM Tokenizer、Temperature、Max Tokens、Top P、Top K。 | 通用模型架构、模板与 Parser 解析；验证模型切换、量化和采样参数；思考内容不得进入播报。 | P0 |
| 10 | 多轮上下文 | 开发中 | Token 预算、完整轮次裁剪、系统提示词、原生协议历史注入与业务上下文辅助接口（不在 WebUI 展示）、会话重置和当前工具事务；已修正 native5 的采样参数索引异常。 | 验证客户端历史/业务上下文注入与会话重置；完整工具历史、按实际播放修正打断后的回复。 | P1 |
| 11 | 多模态控制 | 待验证 | 文本轮次、无需麦克风的文本输入、文本/音频/组合输出选择。 | 验证原生能力协商、仅音频输出和会话内模态更新；图像/视频需对应模型支持。 | P2 |
| 14 | 流式播放与打断 | 待验证 | Codec DELTA 投影、按响应排序的音频队列；Native Cascade 已接入自适应首播/欠载缓冲，取消或异常响应丢弃残留音频。浏览器实测待完成。 | 验证有序播放、自适应缓冲、欠载恢复、按 response ID 取消及 AEC 协同；浏览器真实播放无断裂/重复/过期音频。 | P1 |
| 15 | Function Calling / ReAct | 已完成 | 官方 Qwen3 JSON / Qwen3.5 XML Tool Parser、多步工具续接，实际部署已确认可用。 | 保持回归 | — |
| 16 | Stage 独立部署 | 待验证 | Headless Stage 分容器已运行；独立重启与重注册待验证。 | 验证独立重启、故障恢复及其他 Stage 不受影响。 | P0 |
| 17 | Stage 性能指标与瀑布图 | 开发中 | 已实现 Stage 级耗时观测；指标精度与覆盖范围待完善。 | 完善排队、推理、传输、首包和实际播放时间的区分。 | P1 |
| 18 | 服务端空闲连接超时 | 待验证 | 60 秒无有效输入自动关闭，支持配置；资源释放与稳定性待验证。 | 验证资源释放及长时间稳定性。 | P1 |
| 19 | 多会话并发 | 开发中 | Cascade 配置开放 4 路会话，各 Stage 仍为 1；新增独立并发测试脚本，待 GPU 验收。 | 验证会话隔离、并发吞吐、显存及延迟分位。 | P0 |
| 3 | Streaming ASR | 已冻结 | 独立 Realtime ASR 已验证增量输出并修复重复识别；短窗口准确率不理想，正式 Cascade 集成冻结。 | 用户说话期间增量识别，通过原生事件输出 partial/final，处理修订，每轮只提交一次最终转写；不能以提交后整段识别冒充流式 ASR。 | — |
| 20 | OpenTelemetry 基础采集与导出 | 待验证 | PR #3 已合并；Head 侧 OTLP/HTTP Metrics、Traces、Stage Span、MCP 耗时与结果分类、延迟分桶及 SDK 回归测试已实现，待 Docker 构建与真实 Collector 验收。详见 [部署指南](docs/OPENTELEMETRY.md)。 | Docker 构建回归测试通过，真实 Collector 收到 Metrics 和 Traces，验证 Stage 时间、采样及隐私。 | P1 |
| 21 | MCP 与 Request Trace 关联 | 待开发 | MCP Span 当前独立，尚未贯通请求上下文。 | 同一请求下关联 MCP 调用与续接链路，验证并发隔离。 | P1 |
| 22 | 客户端真实 TTFT / TTFA | 待开发 | Head 侧已有代理指标，尚未采集客户端接收时钟。 | 区分客户端接收首文本、首音频包与实际首播时间。 | P1 |
| 23 | 会话与模型运行遥测 | 待开发 | 会话建立/关闭/取消/并发、TPS/TPOT 聚合、GPU 显存及 Stage 状态。 | 增加会话生命周期与并发指标、TPS/TPOT 聚合、GPU 显存及 Stage 状态监控。 | P1 |
| 24 | Collector 独立部署 | 待开发 | 尚无独立监控 Compose。 | 提供独立 Compose 和 OTLP 接收/导出配置。 | P1 |
| 25 | Grafana Dashboard | 待开发 | 尚无预置监控面板。 | 提供延迟、吞吐、错误、并发及 Trace 查询预置面板。 | P2 |
| 27 | 原生端到端流水线 | 待验证 | MiniCPM-o 4.5 同镜像部署、原生连续音频/视频会话及双轮音频验收脚本；GPU 验收待完成。 | 验证连续双轮音频、播放 ACK、摄像头开关、取消、参考音频及真实首包延迟；详见 [端到端部署](docs/END_TO_END.md)。 | P0 |
| 28 | 原生 AURA 2 流水线 | 待验证 | 同镜像四 Stage；融合 Silent/Respond 判定、官方 AURA Plugin；与 Native Cascade 共用 ASR、Smart Turn、提示词、采样（AURA 惩罚值固定）、历史轮数、独立文本输入、三种输出模态、可选摄像头、Overlap、TTS、播放缓冲、FC/ReAct、服务端 MCP、工具轮数上限、Stage 指标及 OTEL、TTS 会话热更新、独立 Stage 重启；GPU 验收待完成。 | 验证四 Stage 启动、纯语音/音视频双轮、三种输出模态、Silent/Respond、打断、FC/ReAct/MCP 混合工具及轮数上限、Stage 指标/OTEL、TTS 热更新、四 Stage 独立重启、L20 显存；详见 [AURA 部署](docs/NATIVE_AURA.md)。 | P1 |
| 26 | LLM API 后端 | 待验证 | 实验性 [API 流水线](docs/API_LLM.md) 的 Stage 2 由独立 CPU 容器 `llm-api` 调用远程模型，Head 通过原生 StagePool 路由。 | 实验性 API Stage 接入原生 StagePool；Head 持有凭据，保留本地 ASR/Judge/TTS，需真实环境验证语音、取消及工具调用；多流水线选择尚未实现。 | P0 |

## 控制台实施计划

见 [控制台实施计划](CONSOLE_IMPLEMENTATION.md)。

## 单 Head 双级联试验

- P1 同代 Worker 重注册待实机验证。已加入 Head 代次与可路由检查。入口与 Master 分离仍待试验。
- P2 本地与托管 API 分流待实机验证。按[双级联部署](DEPLOYMENT.md#cascade_shared)检查共享模型数量、取消隔离和单 Worker 恢复。生产并发验收另列。
