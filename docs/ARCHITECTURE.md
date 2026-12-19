# 系统架构

## 架构设计

### 当前实现

![当前全级联架构](architecture-current.svg)

Smart Turn、Overlap 和 Cancellation 属于 Runtime 会话控制，并非独立推理 Stage。语音轮次在 ASR 后经过 Response Judge，纯文本输出可绕过 TTS。架构图展示整段文本合成路径（当前默认启用增量 TTS），并非所有代码路径都已经通过 GPU 验证。

### 级联内部的流式演进

![目标全链路流式架构](architecture-target.svg)

目标是用户说话期间增量 ASR，原生 Smart Turn 控制轮次提交，Response Judge 判定是否回复，LLM 生成过程中增量驱动 TTS。部分转写不能直接触发回复。目标图不代表全部功能已经实现。

### 设计原则

- **原生优先**：复用 vLLM-Omni Duplex Runtime、Orchestrator、Stage 调度、Plugin、Connector 和 Realtime API，不另建调度器或自定义通信协议。
- **独立级联**：不依赖 AURA 专用模型、Token、输入缓冲、Parser 或 Plugin。
- **模型模块化**：ASR、Judge、LLM、TTS 独立配置，使用模型原生 Chat Template 和 Tool Parser。
- **统一部署**：一个后端镜像、多套 Pipeline 配置、一个 WebUI；缺失的通用能力优先考虑向上游贡献。

## 控制平面

控制台独立部署，通过应用绑定选择推理流水线。身份、应用、密钥及工具授权由 Console 管理；原生 Runtime 负责实时会话及模型 Stage。详见 [控制台设计](CONSOLE.md)、[推理服务](INFERENCE_SERVICES.md)。

推理主机各自运行一个 Node Agent（Monitor 与 Stage Control 模块），Console 通过独立 token 按项目集中访问；详见 [部署拓扑](DEPLOYMENT.md#node-agent)。

## 2.0 目标架构与边界

以下是 2.0 目标，不是已上线拓扑。当前部署仍使用 [Console Relay](DEPLOYMENT.md)。2.0 放量后，所有业务客户端含 Playground 只访问 Gateway；现有直连 WebUI 用于原生联调，不是 2.0 的对外接入方式。每台主机一个 Node Agent，可承载多个异构推理实例。每实例一个逻辑 Head，管理一套原生 Stage 池。应用绑定流水线类型和模型授权，实例声明可执行的类型与能力。详见 [P0 源码审计](P0-AUDIT.md)。

```mermaid
flowchart TB
    C["SDK / Playground"] <-->|WSS| G["Envoy Gateway"]
    G -.->|握手鉴权与分配| API["Console API"]
    API --> DB[("PostgreSQL")]
    G <-->|WS| H["实例 A · Head"]
    G <-->|WS| B["实例 B · Head"]
    H -.->|能力与租约| API
    B -.->|能力与租约| API
    H --> J["ASR 与 Judge"]
    J --> L["本地 LLM"]
    J --> R["API LLM"]
    R -.-> P["DeepSeek / Qwen"]
    L --> T["Talker 与 Code2Wav"]
    R --> T
```

图中两条 LLM 分支表示 Head 的逻辑选择。原生 Orchestrator 和 StagePool 继续负责执行与副本调度。Node Agent 独立采集主机和容器信息，不参与会话调度。

### 同一运行时的两条级联

首选验证固定拓扑、单一逻辑 LLM 角色。会话建立时固化应用版本、流水线、模型授权和工具策略。尝试在原生请求提交与输出处理边界按会话选择本地 StagePool 或 API 适配器，保留本地池的 Coordinator。API 适配器复用现有 Worker，独立检查就绪和容量。两个后端各自处理 tokenizer、模板、工具解析与流式结束标记，再向下游提供统一的逻辑来源。禁止修改进程环境、全局插件字段或用普通副本负载均衡选择模型。

这条路径要求能在预处理前选择后端，并将输出、取消、工具续推和资源回收绑定到同一路径。若原生处理器只能按 Stage 初始化，先验证上游扩展点或独立逻辑 Stage ID，并回归拓扑编号、就绪检查与增量 TTS。无法安全分流则保留两套独立部署。禁止一个 Worker 同时挂接两个 Master。

ASR、Judge、Talker 和 Code2Wav 仅在权重、协议与运行参数兼容时复用。用实例代次、会话、轮次及请求 ID 关联状态，取消时丢弃迟到输出。流式 ASR 与合成状态保持副本亲和。共享副本故障只摘除依赖它且无替代副本的能力。端到端和 AURA 分别声明能力，未验证前保持独立实例。保留现有对外 model 标识。

### 进程边界

首期保持单 Master，整代重启仍需排空。若要求独立升级 Realtime 入口，优先试验将可重启的会话入口与常驻原生运行时分进程，后者持有 Master、Coordinator 和 Stage 连接。先确认上游存在可复用的前端接口及清理机制。入口重启允许会话结束，不能遗留生成任务。Master 崩溃后恢复原 Worker 属于另一项上游能力，前端热重启不证明它成立。

### 网关与容量

Envoy 通过内部鉴权调用取得单次分配。Console 按应用类型、模型、健康、排空状态及共享资源余量过滤，再按预估瓶颈利用率和权重排序。对选定实例及依赖的共享池按固定顺序锁定，在同一事务复核并预留。Head 最终确认。失败幂等释放，未确认预留短期到期。租约续期和关闭按代次校验，过期后终止授权，避免过早复用仍在运行的容量。

每个实例对应可寻址的受信上游。网关清除外来路由头，只能连接已注册且与预留一致的 Head，不能在池内二次改派。验证动态配置未同步时拒绝或重新分配。升级成功后会话固定，断线重连重新授权。禁止客户端访问内部 Head，内部授权绑定实例、会话、应用版本和有效期，防止重放。

保留浏览器一次性票据和 SDK Key 入口。Console 管理授权、路由签发和撤销，Head 执行会话策略、协议转换、ASR 确认、MCP 编排及遥测过滤，工具执行保留服务端权限边界。Head 异步上报 Trace、播放反馈与用量。撤权通知配合有界续租，控制面不可用时拒绝新连接。Envoy 升级后只转发数据，Console Python 退出逐帧路径。
