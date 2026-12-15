# OmniDuplex

[English](README.en.md) | 简体中文

[管理控制台 Docker 部署](#console-docker) · [原生统一后端部署](#原生统一后端部署)

基于 vLLM-Omni 原生 Duplex Runtime 和 Realtime 协议的自部署全双工实时语音交互项目。主线采用模块化全级联 ASR → Response Judge → LLM → TTS，支持原生 Smart Turn。MiniCPM-o 4.5 作为同镜像的原生端到端流水线，AURA 2 作为同镜像的融合响应判定级联实验流水线。

## 架构设计

### 当前实现

![当前全级联架构](docs/architecture-current.svg)

Smart Turn、Overlap 和 Cancellation 属于 Runtime 会话控制，并非独立推理 Stage。语音轮次在 ASR 后经过 Response Judge，纯文本输出可绕过 TTS。架构图展示整段文本合成路径（当前默认启用增量 TTS），并非所有代码路径都已经通过 GPU 验证。

### 目标流式架构

![目标全链路流式架构](docs/architecture-target.svg)

目标是用户说话期间增量 ASR，原生 Smart Turn 控制轮次提交，Response Judge 判定是否回复，LLM 生成过程中增量驱动 TTS。部分转写不能直接触发回复。目标图不代表全部功能已经实现。

### 设计原则

- **原生优先**：复用 vLLM-Omni Duplex Runtime、Orchestrator、Stage 调度、Plugin、Connector 和 Realtime API，不另建调度器或自定义通信协议。
- **独立级联**：不依赖 AURA 专用模型、Token、输入缓冲、Parser 或 Plugin。
- **模型模块化**：ASR、Judge、LLM、TTS 独立配置，使用模型原生 Chat Template 和 Tool Parser。
- **统一部署**：一个后端镜像、多套 Pipeline 配置、一个 WebUI；缺失的通用能力优先考虑向上游贡献。

## 功能状态（2026-12-12）

状态以实际开发及验收为准，不使用估算完成度百分比。

| 状态 | 定义 |
| --- | --- |
| 待开发 | 尚未开始开发 |
| 开发中 | 已开始开发，但约定功能范围尚未实现完整 |
| 待验证 | 约定功能已实现，等待实际环境功能验收 |
| 已完成 | 开发完成，且对应功能在实际环境验证通过 |
| 已冻结 | 暂停开发，等待上游支持或技术方案调整 |

代码提交、PR 合并、镜像构建或单元测试通过均不能单独作为“已完成”的依据。实际验收通过后才更新状态；若仍有未实现的功能，维持“开发中”，或拆分为独立任务。

| ID | 功能 | 状态 | 实现与验收情况 |
| --- | --- | --- | --- |
| 0 | 原生全级联架构 | 开发中 | 普通/带 Judge 的 Cascade；9B 单容器及 Headless 分容器已运行，故障恢复待验证。 |
| 1 | 标准 Realtime 协议 | 待验证 | 原生 WebSocket 会话、音频、对话、响应及工具事件基础接入。 |
| 2 | Streaming TTS | 已完成 | 增量分句、PartialStageForward、Talker 队列更新；默认开启，实际部署已确认可用。 |
| 4 | 打断与回复策略 | 待验证 | 原生 Response Judge、有限历史上下文、Overlap 和取消基础实现。 |
| 5 | 原生 Smart Turn | 待验证 | 原生 Semantic VAD 灵敏度、语音打断与 listen_only 播放期间聆听；通过最小兼容补丁解耦自动轮次检测与打断，GPU 验收待完成。 |
| 6 | TTS 音色与提示词 | 待验证 | WebUI 和会话字段支持 CustomVoice 发音人、语言、风格指令，重新连接后应用，真实模型验收待完成。 |
| 7 | LLM 系统提示词 | 待验证 | 会话 instructions、原生 Chat Template 及业务上下文。 |
| 8 | Tools / MCP | 待验证 | 浏览器执行 Function，Head 发现并执行 MCP 工具；超时、取消、凭据隔离等边界待验收。 |
| 9 | 模型与推理参数 | 开发中 | 部署模型、显存预算、LLM Tokenizer、Temperature、Max Tokens、Top P、Top K。 |
| 10 | 多轮上下文 | 开发中 | Token 预算、完整轮次裁剪、系统提示词、原生协议历史注入与业务上下文辅助接口（不在 WebUI 展示）、会话重置和当前工具事务；已修正 native5 的采样参数索引异常。 |
| 11 | 多模态控制 | 待验证 | 文本轮次、无需麦克风的文本输入、文本/音频/组合输出选择。 |
| 14 | 流式播放与打断 | 待验证 | Codec DELTA 投影、按响应排序的音频队列；Native Cascade 已接入自适应首播/欠载缓冲，取消或异常响应丢弃残留音频。浏览器实测待完成。 |
| 15 | Function Calling / ReAct | 已完成 | 官方 Qwen3 JSON / Qwen3.5 XML Tool Parser、多步工具续接，实际部署已确认可用。 |
| 16 | Stage 独立部署 | 待验证 | Headless Stage 分容器已运行；独立重启与重注册待验证。 |
| 17 | Stage 性能指标与瀑布图 | 开发中 | 已实现 Stage 级耗时观测；指标精度与覆盖范围待完善。 |
| 18 | 服务端空闲连接超时 | 待验证 | 60 秒无有效输入自动关闭，支持配置；资源释放与稳定性待验证。 |
| 19 | 多会话并发 | 开发中 | Cascade 配置开放 4 路会话，各 Stage 仍为 1；新增独立并发测试脚本，待 GPU 验收。 |
| 3 | Streaming ASR | 已冻结 | 独立 Realtime ASR 已验证增量输出并修复重复识别；短窗口准确率不理想，正式 Cascade 集成冻结。 |
| 20 | OpenTelemetry 基础采集与导出 | 待验证 | PR #3 已合并；Head 侧 OTLP/HTTP Metrics、Traces、Stage Span、MCP 耗时与结果分类、延迟分桶及 SDK 回归测试已实现，待 Docker 构建与真实 Collector 验收。详见 [部署指南](docs/OPENTELEMETRY.md)。 |
| 21 | MCP 与 Request Trace 关联 | 待开发 | MCP Span 当前独立，尚未贯通请求上下文。 |
| 22 | 客户端真实 TTFT / TTFA | 待开发 | Head 侧已有代理指标，尚未采集客户端接收时钟。 |
| 23 | 会话与模型运行遥测 | 待开发 | 会话建立/关闭/取消/并发、TPS/TPOT 聚合、GPU 显存及 Stage 状态。 |
| 24 | Collector 独立部署 | 待开发 | 尚无独立监控 Compose。 |
| 25 | Grafana Dashboard | 待开发 | 尚无预置监控面板。 |
| 27 | 原生端到端流水线 | 待验证 | MiniCPM-o 4.5 同镜像部署、原生连续音频/视频会话及双轮音频验收脚本；GPU 验收待完成。 |
| 28 | 原生 AURA 2 流水线 | 待验证 | 同镜像四 Stage；融合 Silent/Respond 判定、官方 AURA Plugin；与 Native Cascade 共用 ASR、Smart Turn、提示词、采样（AURA 惩罚值固定）、历史轮数、独立文本输入、三种输出模态、可选摄像头、Overlap、TTS、播放缓冲、FC/ReAct、服务端 MCP、工具轮数上限、Stage 指标及 OTEL、TTS 会话热更新、独立 Stage 重启；GPU 验收待完成。 |
| 26 | LLM API 后端 | 待验证 | 实验性 [API 流水线](docs/API_LLM.md) 的 Stage 2 由独立 CPU 容器 `llm-api` 调用远程模型，Head 通过原生 StagePool 路由。 |

## Roadmap — 待开发与待验证任务

仅列出尚未完成的能力和验收工作。保留原编号；状态与上表一致，优先级不代表完成状态。

| ID | 功能 | 状态 | 剩余工作与验收标准 | 优先级 |
| --- | --- | --- | --- | --- |
| 0 | 原生全级联 | 开发中 | 回归验证独立 Stage、单 Stage 重注册、跨 Master 重启的权重保留，确认运行路径无 AURA 专用依赖。 | P0 |
| 1 | 标准 Realtime | 待验证 | 使用 WebUI 和独立客户端验证标准会话、错误、取消及响应事件。 | P0 |
| 3 | Streaming ASR | 已冻结 | 用户说话期间增量识别，通过原生事件输出 partial/final，处理修订，每轮只提交一次最终转写；不能以提交后整段识别冒充流式 ASR。 | — |
| 4 | 打断与回复策略 | 待验证 | 验证真实打断、旁人说话、静默、继续说话、拒绝回复及过期音频隔离。 | P1 |
| 5 | Smart Turn | 待验证 | 验证自然停顿、未完句、自然结束及与 Judge 的协同。 | P1 |
| 6 | TTS 参数 | 待验证 | 按模型能力校验音色、语言和指令，验证会话热更新。 | P2 |
| 7 | LLM 提示词 | 待验证 | 验证会话内更新、跨轮保留及后续回复生效。 | P2 |
| 8 | Tools / MCP | 待验证 | 验证 MCP 调用、超时、取消、CORS 与凭据隔离；FC/ReAct 已完成。 | P2 |
| 9 | 模型可插拔 | 开发中 | 通用模型架构、模板与 Parser 解析；验证模型切换、量化和采样参数；思考内容不得进入播报。 | P0 |
| 10 | 上下文与会话管理 | 开发中 | 验证客户端历史/业务上下文注入与会话重置；完整工具历史、按实际播放修正打断后的回复。 | P1 |
| 11 | 多模态 | 待验证 | 验证原生能力协商、仅音频输出和会话内模态更新；图像/视频需对应模型支持。 | P2 |
| 14 | 音频连续播放 | 待验证 | 验证有序播放、自适应缓冲、欠载恢复、按 response ID 取消及 AEC 协同；浏览器真实播放无断裂/重复/过期音频。 | P1 |
| 16 | Stage 独立部署 | 待验证 | 验证独立重启、故障恢复及其他 Stage 不受影响。 | P0 |
| 17 | 性能指标 | 开发中 | 完善排队、推理、传输、首包和实际播放时间的区分。 | P1 |
| 18 | 会话超时 | 待验证 | 验证资源释放及长时间稳定性。 | P1 |
| 19 | 多会话并发 | 开发中 | 验证会话隔离、并发吞吐、显存及延迟分位。 | P0 |
| 20 | OpenTelemetry 基础采集与导出 | 待验证 | Docker 构建回归测试通过，真实 Collector 收到 Metrics 和 Traces，验证 Stage 时间、采样及隐私。 | P1 |
| 21 | MCP 与 Request Trace 关联 | 待开发 | 同一请求下关联 MCP 调用与续接链路，验证并发隔离。 | P1 |
| 22 | 客户端真实 TTFT / TTFA | 待开发 | 区分客户端接收首文本、首音频包与实际首播时间。 | P1 |
| 23 | 会话与模型运行遥测 | 待开发 | 增加会话生命周期与并发指标、TPS/TPOT 聚合、GPU 显存及 Stage 状态监控。 | P1 |
| 24 | Collector 独立部署 | 待开发 | 提供独立 Compose 和 OTLP 接收/导出配置。 | P1 |
| 25 | Grafana Dashboard | 待开发 | 提供延迟、吞吐、错误、并发及 Trace 查询预置面板。 | P2 |
| 26 | LLM API 后端 | 待验证 | 实验性 API Stage 接入原生 StagePool；Head 持有凭据，保留本地 ASR/Judge/TTS，需真实环境验证语音、取消及工具调用；多流水线选择尚未实现。 | P0 |

| 27 | 原生端到端流水线 | 待验证 | 验证连续双轮音频、播放 ACK、摄像头开关、取消、参考音频及真实首包延迟；详见 [端到端部署](docs/END_TO_END.md)。 | P0 |
| 28 | 原生 AURA 2 流水线 | 待验证 | 验证四 Stage 启动、纯语音/音视频双轮、三种输出模态、Silent/Respond、打断、FC/ReAct/MCP 混合工具及轮数上限、Stage 指标/OTEL、TTS 热更新、四 Stage 独立重启、L20 显存；详见 [AURA 部署](docs/NATIVE_AURA.md)。 | P1 |

P0：架构与协议基础；P1：实时交互；P2：客户端配置与扩展。

<a id="console-docker"></a>

## 管理控制台 Docker 构建与部署

[控制台脚本](scripts/console.py)使用独立的 Compose 项目 `omniduplex-console`，启动 Nginx 静态站点、FastAPI 实时网关和 PostgreSQL 17。控制台本身无需 GPU。部署和停服都不会操作推理容器。仅部署控制台即可管理用户、应用和密钥，Playground 和 SDK 还需要接入 Native Cascade。

### 首次部署

在仓库根目录执行。主机需要 Python 3.10+、运行中的 Docker Engine（Linux 容器）、BuildKit 和 Docker Compose v2.24+。脚本只使用 Python 标准库。Windows 可以将 `python3` 换成 `python`。

```bash
python3 scripts/console.py init
```

该命令从[模板](.env.console.example)创建已被 Git 忽略的 `.env.console`，生成随机数据库密码，不覆盖已有文件。编辑并妥善保管此文件。含有 `$` 或 `#` 的字面值用单引号包住。

| 配置项 | 填写方式 |
| --- | --- |
| `OD_OIDC_ISSUER` | 身份提供方的 HTTPS issuer，必须与 Discovery 返回值完全一致 |
| `OD_OIDC_CLIENT_ID`、`OD_OIDC_CLIENT_SECRET` | OIDC 机密客户端凭据，启用授权码、S256 PKCE 和 `openid profile email` |
| `CONSOLE_PORT`、`OD_ORIGIN` | 本机默认端口为 `18082`，访问地址为 `http://127.0.0.1:18082`。Origin 不带路径或尾斜杠 |
| `POSTGRES_PASSWORD` | 保留自动生成的十六进制值。数据库卷初始化后只改文件不会更新库内密码 |
| `OD_CASCADE_UPSTREAM` | 可选。暂不接入推理时保持整行注释，接入方法见下文 |

在身份提供方登记回调 `http://127.0.0.1:18082/auth/callback`，生产环境使用实际 `OD_ORIGIN` 加 `/auth/callback`。取得首位管理员在该客户端下的 **OIDC sub**，不要用邮箱或显示名称代替。替换下面的示例值后执行。

```bash
python3 scripts/console.py check
python3 scripts/console.py deploy --admin-subject "YOUR_OIDC_SUB"
```

`check` 只校验 Compose 配置和必填项。默认 `deploy` 先构建两个镜像，等待数据库就绪，执行 Alembic 迁移，再按需初始化首位管理员、启动服务并通过 Nginx 请求匿名 `/api/me`。该请求应返回 401，表示网关已连接数据库并拒绝匿名访问。迁移失败时脚本会停止。已有活跃管理员时初始化命令不会替换管理员。

打开 [本机控制台](http://127.0.0.1:18082) 验证登录。未配置首位管理员时，新用户默认等待审批，可补跑 `deploy --skip-build --admin-subject "YOUR_OIDC_SUB"`。登录、回调及真实推理需单独验收。

### 一键构建全部项目镜像（待验证）

在仓库根目录执行：

```sh
# 仅构建全部 6 个项目镜像
sh scripts/build-all.sh

# 全部构建与本地检查成功后，再依次推送至私有镜像仓库
PUSH=1 sh scripts/build-all.sh
```

包括 Native Runtime（所有流水线和 Stage 共用）、Console API、Console Web、Console Backup、Monitor、Stage Control。Native 默认标签仍为 `0.34.0-native`，其余默认 `local`。默认仓库为 `testdify.njueai.cn:6000/leslie2046`，可用 `BUILD_REGISTRY` 覆盖（空字符串表示不加仓库前缀）。Console API/Web/Backup 共用 `CONSOLE_TAG`，Monitor 和 Stage Control 分别用 `MONITOR_TAG`、`CONTROL_TAG`；沿用已有 Native 构建参数、`IMAGE_REPOSITORY`、`IMAGE_TAG`、`CONSOLE_REGISTRY`、`MONITOR_IMAGE_PREFIX`、`CONTROL_IMAGE_PREFIX` 等覆盖项。标签和仓库应与目标部署配置一致；脚本不读取或改写部署环境文件。

```sh
PUSH=1 CONSOLE_TAG=v1 sh scripts/build-all.sh
```

构建机需 Docker、Python 3、已有 `omniduplex-base:native`（或显式设置上游基础镜像和源码参数），推送时须有目标仓库权限。构建阶段任一步失败即停止，不开始推送；推送不是跨镜像原子事务，中途失败时可能已有部分镜像上传。不会启动部署服务、迁移数据库、重新创建运行容器或重启模型。PostgreSQL、Nginx 等第三方基础镜像由 Docker 按需获取，不作为项目自建镜像重复构建或推送。新增无 Docker daemon 的编排回归测试，实际完整镜像构建及推送待验证。

### 单独构建镜像与版本部署

构建不需要 OIDC 密钥或数据库。以下命令使用本地镜像名，两个镜像分别为 `omniduplex-console-api:v1` 和 `omniduplex-console-web:v1`。不传 `--tag` 时使用 `local`。

```bash
CONSOLE_REGISTRY= python3 scripts/console.py build --tag v1
CONSOLE_REGISTRY= python3 scripts/console.py deploy --tag v1 --skip-build
```

跨主机时用 `docker save -o console-v1.tar omniduplex-console-api:v1 omniduplex-console-web:v1` 导出，目标主机用 `docker load -i console-v1.tar` 导入。目标端还需本仓库的脚本、Compose 配置、独立初始化的环境文件和 `postgres:17-alpine` 镜像。离线部署时也要预先导入数据库镜像。

### 私有镜像仓库与 Shell 快捷入口（待验证）

Linux 下也可使用 `sh scripts/console.sh`，其中 `start` 等价于 `deploy`，`ps` 等价于 `status`。原 Python 入口保持兼容。

```bash
# 构建机：如需认证，先运行 docker login testdify.njueai.cn:6000
PUSH=1 sh scripts/console.sh build --tag v1

# 部署机：先 init 并填写 OIDC 配置
sh scripts/console.sh pull --tag v1
sh scripts/console.sh start --tag v1 --skip-build
sh scripts/console.sh ps --tag v1
sh scripts/console.sh logs --tag v1
sh scripts/console.sh stop --tag v1
```

默认仓库为 [testdify.njueai.cn:6000](https://testdify.njueai.cn:6000)，镜像位于 `leslie2046` 命名空间。可通过 `--registry` 或 `CONSOLE_REGISTRY` 覆盖仓库前缀，设置为空时使用本地镜像名。首次部署按需追加 `--admin-subject`，接入推理网络时追加 `--network`。后续维护保留相同仓库、标签和网络参数。私有 HTTP 仓库需要在 Docker daemon 中事先配置可信的 insecure registry；脚本不会修改 Docker 配置。数据库镜像仍使用 PostgreSQL 官方镜像，数据卷不会随控制台停止而删除。

### 接入已运行的 Native Cascade

若使用 [统一推理部署](docker-compose.unified.yml) 的本地级联配置 `cascade_judge_9b`，在 `.env.console` 中启用 `OD_CASCADE_UPSTREAM=ws://omni:8090/v1/realtime`。用 `docker network ls` 查看推理项目的网络名，将下面的 `omniduplex_default` 替换为实际名称。

```bash
python3 scripts/console.py deploy --network omniduplex_default
```

只有 API 会额外加入该网络。以后每次部署都要保留 `--network`。容器内的 `127.0.0.1` 指向容器自身，不能用它连接宿主机的 Head。其他部署方式请使用 API 容器可访问的内网地址，跨不可信网络使用 `wss://`。上游路径固定为 `/v1/realtime`，不带查询参数。验证时创建本地级联应用，在 Playground 完成一轮对话并检查应用日志。

### 接入同机 AURA 2

如果 AURA 2 已通过 `sh scripts/pipeline.sh aura start` 运行，部署新版控制台时加上 `--aura-host`。脚本会迁移数据库并启用私有 Unix 套接字转发，访问仍监听宿主机回环地址的 AURA Head。若 AURA Head 的 `OMNI_PORT` 与默认的 8090 不同，在 `.env.console` 设置相同的 `OD_AURA_STAGE_PORT`。

```sh
sh scripts/console.sh pull --tag "$CONSOLE_RELEASE_TAG"
sh scripts/console.sh start --tag "$CONSOLE_RELEASE_TAG" --skip-build --aura-host
```

将 `CONSOLE_RELEASE_TAG` 设为新版控制台镜像标签。日常启停保留 `--aura-host`。AURA 运行在其他服务器时，在 `.env.console` 设置 `OD_AURA_UPSTREAM=ws://aura.internal:8090/v1/realtime`，使用控制台 API 可达的内部地址。打开「我的应用」并创建「AURA 2」应用，再从「快速接入」进入 Playground，选择「开始通话」或「文本对话」。文本需要 AURA runtime 支持独立文本轮次。

### 生产入口与日常维护

默认仅发布宿主机回环端口，数据库与 API 不发布端口。公网入口由同机 HTTPS 反向代理转发到 `http://127.0.0.1:18082`，将 `OD_ORIGIN` 改成外部 HTTPS 地址，设置 `OD_ALLOW_LOCAL_HTTP=false` 并同步修改回调。转发所有路径，保留 Host、Origin、Cookie、Authorization 和 WebSocket Upgrade 头，避免记录回调查询串、凭据和消息体。不要公开推理端口。

```bash
python3 scripts/console.py status
python3 scripts/console.py logs
python3 scripts/console.py stop
python3 scripts/console.py deploy --skip-build
```

`stop` 根据实际运行容器的 `com.docker.compose.project=omniduplex-console` 标签停止 Console 服务，包括可选 AURA 代理，不需要重复传入启动参数或读取 `.env.console`。兼容精确名称 `omniduplex-console-stage-relay` 的无项目标签旧代理，不操作其他 Compose 项目。定时备份 Worker 和一次性维护任务仍独立管理，完整维护前先执行 `backup-stop` 并确认没有正在执行的维护任务。`stop` 保留容器和数据库卷。升级前备份 PostgreSQL 和环境文件，使用新标签部署。只有数据库结构向后兼容时才能直接用旧标签加 `--skip-build` 回退应用。不要删除数据库卷或用重新生成的密码覆盖旧配置。更多配置见[后端手册](console/backend/README.md)。

## 推理运维与高可用（待验证）

控制台已实现实例归属、独立排空、可选 Cascade/AURA 多实例路由池、最少连接数分配、联合健康检查、故障摘除与恢复、Native 实际生成探测、单 Stage 逐实例自动滚动重启及停止后续任务。数据库迁移至 0031（MCP 连接加密入库）。详见[控制台部署与运维](docs/CONSOLE.md)。真实多 GPU 环境待验证。

镜像升级使用部署者固定的 digest，暂停并排空目标实例后，在该宿主机执行 `OMNI_CONFIRM_DRAINED=1 sh scripts/stages.sh aura upgrade`（或 cascade_judge_9b）。先拉取镜像，再整组重建 Head/Stage，保留数据卷，核验 image ID 和新 Head 路由就绪。完成实际文本+音频探测后手动恢复接入，再处理下一台。也支持可选 Console 自动滚动版本发布：部署者预拉取同一固定 digest、启用各 Agent 的受限发布能力并设置 OD_ROLLING_RELEASES 后，在服务详情发起整实例发布；失败保持暂停，不自动回滚。详见 [发布配置与安全边界](docs/CONSOLE.md)。

## Platform Roadmap — 管理控制台与服务化平台（规划中）

> **状态：部分实现，待验证。** 当前已有 OIDC 登录、用户/应用管理、API Key、PostgreSQL 和基础 Realtime 网关；其余平台能力仍按下列规划推进。与上面的原生 Realtime/Cascade Roadmap 并行推进；不替换现有 vLLM-Omni 引擎。

### 目标与服务边界

- **Admin Console（前端）**：基于 React + TypeScript + Vite + Ant Design 的独立控制台（[功能设计](docs/CONSOLE.md)），提供总览、用户与角色管理、API Keys、MCP Servers、模型/会话状态、Metrics/Traces 可视化及审计日志。
- **Admin API（后端）**：独立 FastAPI 服务，负责 OIDC SSO 回调、用户/角色、API Key 生命周期、MCP 注册/共享授权、系统配置、审计及观测数据查询。
- **API Gateway（客户端统一入口）**：现有 Realtime WebUI、Kwano/机器人和第三方 SDK 只连接 Gateway（HTTPS/WSS）；由 Gateway 校验 Key/短期令牌、执行权限/额度/限流，并转发标准 Realtime 协议和 WebSocket 流，不要求客户端直接访问 Admin API、数据库或 MCP Server。
- **Data Plane（保持解耦）**：继续使用原生 vLLM-Omni Head、ASR、Judge、LLM、Talker、Code2Wav Stage；MCP Executor 独立执行平台已授权的服务端工具。控制台或 Gateway 更新不应重启 GPU 模型容器。
- **存储与可观测性**：PostgreSQL 为用户、Keys、MCP、授权及审计的权威存储；Redis 可选用于缓存/限流；OpenTelemetry OTLP Metrics + Traces 接 Collector、Prometheus/Tempo/Jaeger、Grafana，并在 Console 内展示常见指标和链路瀑布图。

```text
OIDC IdP (GitLab / Keycloak / Authentik / any compliant OIDC)
                       |
Admin Web --> Admin API (OIDC / RBAC / Keys / MCP Registry / Audit)
                       |                      |
                  PostgreSQL               Redis (optional)

Realtime WebUI / Kwano / SDK
              |
          API Gateway (Auth / ACL / Quota / WSS)
              |
       vLLM-Omni Realtime Head ----> MCP Executor ----> registered MCP Servers
              |
      ASR / Judge / LLM / Talker / Code2Wav

Gateway / Head / MCP Executor --> OpenTelemetry --> Observability backends
```

### 身份、API Key 与 MCP 权限

- **通用 OIDC，不绑定 GitHub 登录**：以 `OIDC_ISSUER_URL`、`OIDC_CLIENT_ID`、`OIDC_CLIENT_SECRET`、`OIDC_REDIRECT_URI`、Scopes/Claims 等环境变量配置符合标准的 IdP；优先支持 GitLab、Keycloak、Authentik 等。通过 OIDC Discovery + Authorization Code Flow + PKCE 登录，严格校验 issuer/audience/签名/state/nonce；Admin Web 使用安全 Cookie Session，不自建密码认证。外部身份以 **(issuer, sub)** 唯一绑定用户，不以邮箱或用户名作为唯一身份。
- **账号与权限**：单实例，仅管理员（`admin`）和普通用户（`user`）两种角色。OIDC 验证身份，管理员审批新用户，平台按角色和资源归属授权。
- **API Keys**：在[应用](docs/APPS.md)内创建、继承应用授权、设置有效期/额度、轮换、吊销和查看调用统计；原文仅显示一次，数据库只持久化可检索前缀和安全哈希；一把密钥只属于一个应用。Key 不继承管理员权限；浏览器不长期保存生产 Key，使用 Gateway 签发的短期凭证。
- **MCP Registry**：可信管理员注册 Streamable HTTP MCP Server，设置全局共享或指定用户私有范围，管理工具发现、Schema、测试、启停和白名单；普通用户仅为本人应用授权可见工具。应用 Key 继承应用授权。
- **授权规则**：账号、应用、凭证和工具授权均有效时才可调用。支持 **App → MCP Server → Tool** 授权与撤销，服务端 MCP Executor 在每次执行时重新校验。敏感凭证服务端加密存储，禁止将不可信 MCP URL 直接透传给 Head；必须进行 SSRF/出站网络隔离。
- **协议**：客户端继续使用标准 Realtime WebSocket 接口；工具发现和服务端执行对客户端透明，不再要求客户端自己维护 MCP Server 地址或执行 MCP 请求。客户端本地 Function Tools 可以作为独立、明确授权的兼容机制保留。

### 分期交付（全部待开发）

| 阶段 | 状态 | 优先级 | 交付范围 | 验收要点 |
| --- | --- | --- | --- | --- |
| Platform P0 · 控制台底座 | 待开发 | P0 | 独立 Admin Web + Admin API、PostgreSQL/Alembic、通用环境变量 OIDC、用户会话、RBAC、用户列表/启停、审计日志 | 可使用替换的标准 OIDC IdP 登录；未授权账号不可访问；配置修改不重启模型 |
| Platform P1 · API Gateway | 待开发 | P0 | 应用与应用密钥创建/吊销/轮换、Gateway WSS 代理、权限缓存与限流、短期客户端凭证 | Realtime 客户端仅连 Gateway；无效/越权 Key 被拒绝，已建立的音频会话行为可回归验证 |
| Platform P2 · MCP Registry | 待验证 | P0 | MCP Server CRUD、工具发现/测试、凭证加密、Private/Global、App→Server→Tool ACL、独立 Executor | 不同用户/Key 隔离；未授权工具即使由 LLM 生成也不能执行；吊销立即生效 |
| Platform P3 · Observability | 待开发 | P1 | OTLP Metrics + Traces、会话与 Key 维度统计、请求/延迟分位、Trace 瀑布图、MCP 调用/错误可视化 | 指标与 Trace 可关联；区分服务端观测时间和客户端 TTFT/TTFA，敏感内容不进入遥测 |
| Platform P4 · 运营与可靠性 | 待开发 | P2 | 模型/Stage 状态、配额、告警、审计检索、备份恢复、权限缓存失效、发布/回滚 | 管理端单独发布不影响 GPU 模型；故障、撤销权限及回滚有集成测试 |

**建议新增目录（尚未创建）**：`admin-web/`、`services/admin-api/`、`services/api-gateway/`、`services/mcp-executor/`、`migrations/`、`deploy/platform/`，以及独立的 `docker-compose.platform.yml`。保持现有 `webui/` 为 Realtime 客户端、现有 `docker-compose.stages.yml` 为推理部署。管理后台前后端及 Gateway 应可独立构建、升级与回退。

### 会话设置

Native Cascade 设置页支持原生 Semantic VAD 灵敏度及语音打断策略，设置在重新连接后生效。构建时对固定上游版本应用最小 listen_only 兼容补丁（turn_detection.py、session/runner.py、session/emitter.py），支持 semantic_vad + interrupt_response=false + overlap_policy=listen_only。原生 Smart Turn 继续自动提交；播放期间的语音保留，待当前播报完成和最终 playback.ack 后处理。WebUI 按已播完音频包对应的服务端累计时长确认 ACK；延迟提交前保留上一轮 assistant 历史位置，避免 ACK 被判定过期；生成结束不等于播放结束。手动取消仍可用。该实现不是未经修改的官方 Runtime，尚待真实 GPU 回归。更新此功能必须重建后端镜像。WebUI 不再展示业务上下文与初始历史 JSON 输入框；保留底层协议能力。Streaming ASR 仍待原生增量音频模型接口，不将提交后转写标记为已实现。

### 原生流式 ASR 独立验证（实验性）

新增 [Qwen3ASRRealtimeGeneration 验证与实验性集成](REALTIME_ASR.md)。正式 unified/stages Compose 强制 OMNI_STREAMING_ASR=0，避免旧 .env.unified 或 shell 中的 1 意外启动实验路径。此前实验集成访问 Headless OmniStageModelConfig.hf_config 导致 Head 初始化失败；该集成冻结，独立 ASR 测试脚本保留。

### 自动化验收

本地前端和 Python 语法检查：

```sh
sh scripts/test-native.sh --frontend-only
```

使用已构建镜像执行后端单元测试（无 GPU）：

```sh
OMNI_TEST_IMAGE=testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native sh scripts/test-native.sh
```

真实 GPU 服务启动后，用独立 Realtime 客户端验证文本轮次和会话更新（需安装 Python websockets）：

```sh
python3 scripts/native-smoke.py
# 测试音频、首包延迟及提交前 ASR 转写
python3 scripts/native-smoke.py --wav sample-16k.wav --require-streaming-asr
```

第二条严格流式 ASR 验收目前预期尚不能通过；不得用提交后的转写替代。当前上游固定版本的 Cascade 是 turn-commit-only，Qwen3-ASR 尚未接入该 Runtime 的实时增量音频/转写通道。需要上游原生支持或明确设计新的模型适配，不能伪造 partial 事件。

### 验证标准

- 单卡 L20 上 native4 的 Qwen3.5-9B BF16 搭配 1.7B Judge 曾报告成功启动，Code2Wav 显存预算为 3%。升级到 Qwen3.5-4B Judge 后需重新实测。
- 启动和导入检查不能代替真实语音、协议及模型兼容性测试。
- 记录 TTFT、TTFA、ASR partial/final 延迟、打断至停止播放延迟、工具成功率、音频连续性，区分收到首音频包与实际首播。
- 实现后将对应部分移入已有功能；实测通过后再标记验收完成。

## 原生 Stage 解耦部署（实验性）

与单容器部署并存。采用 vLLM-Omni 原生 `--stage-id none`（API + Orchestrator + OmniMaster）和 `--headless --stage-id N`，不使用自定义 HTTP Stage 协议。

![独立 Stage 容器架构](docs/architecture-stages.svg)

- 原生 Cascade 运行 head、asr、judge、llm、talker、code2wav、webui 七个容器。API 配置使用 llm-api 作为 LLM 容器。
- 所有服务复用固定镜像 `testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native`，共享同一份 Pipeline YAML。head 不启动本地模型 Stage，但需要 GPU 可见以完成原生平台/配置发现。
- 同一主机使用 host network、host IPC、SharedMemoryConnector 和共享初始化锁目录。Master 与 API 绑定 127.0.0.1；WebUI 通过 WEB_BIND/WEB_PORT 决定监听地址。仅适用于可信单机部署，不能直接跨主机使用。
- **边界：** 原生 Headless 支持独立 Stage 注册和重启，但具体 Duplex 动态重注册、单卡显存及音频流需 GPU 验证。重启 Stage 前结束当前会话；重启后建立新会话。Master 拥有 deployment ID 与 ZMQ 地址，重启 Master 仍须协调重启全部 Stage；不能把容器拆分等同于 Master 无损热重启。修改模型架构、Tokenizer、Stage 数目或 Head 侧配置也须重新初始化整个 Pipeline。WebUI 修改无需重启模型。

本地主 LLM 使用 `cascade_judge_9b`，远程主 LLM 使用 `cascade_judge_api`。两者的 Judge 均使用 `Qwen/Qwen3.5-4B`，每次判定生成一个 `YES` 或 `NO` token。升级 Judge 时完整重启 Pipeline，让 Head 和 Judge 一起加载新配置。若共享 Hugging Face 缓存里还没有新模型，首次启动命令前加 `HF_HUB_OFFLINE=0` 允许下载。

如果仍在运行旧的 `cascade` 或 `cascade_judge` 分容器部署，先用旧版脚本停止原 Profile，再升级并启动 `cascade_judge_9b`。

### 首次切换

首次使用解耦部署必须先重新构建/推送镜像（沿用下方原生统一后端命令，不改变标签）。新增 headless 初始化补丁仅打开上游已有的 SH/EX 阶段锁，共享 /tmp 防止同卡模型初始化期间互相干扰。先停止原单容器部署，在 .env.unified 中确保 OMNI_EXPERIMENTAL_CASCADE=1，OMNI_IMAGE 指向所需镜像：

```sh
git pull origin main
sh scripts/unified.sh stop
sh scripts/stages.sh cascade_judge_9b config
sh scripts/stages.sh cascade_judge_9b pull
sh scripts/stages.sh cascade_judge_9b start
sh scripts/stages.sh cascade_judge_9b ps
sh scripts/stages.sh cascade_judge_9b logs head
```

等待 head 的 HTTP 健康检查通过：

```sh
sh scripts/stages.sh cascade_judge_9b verify
```

使用原 WebUI 端口；无需改变 Realtime 客户端地址。首次启动时 head 等待远程 Stage 注册，不能等待 head 健康后才启动 Stage。

### 单独更新 Stage

结束当前对话后，构建/推送镜像（如果修改了后端代码），只更新指定 Stage。例如：

```sh
git pull origin main
sh scripts/stages.sh cascade_judge_9b pull llm
sh scripts/stages.sh cascade_judge_9b restart llm
sh scripts/stages.sh cascade_judge_9b logs llm
```

命令只重建 llm 容器，不重建其他容器；如果涉及 Head 侧 Prompt、Bridge、调度、协议或模型配置，不能仅靠重启 LLM 更新 Head 中的代码。单 Stage 的重新注册与恢复目前尚未实测；如无法恢复，可完整 stop/start 回退。

服务名：head、asr、judge、llm、talker、code2wav、webui。WebUI 文件更新直接拉代码即可；如果需要重建 Nginx，执行 restart webui。

```sh
# 整体关闭
sh scripts/stages.sh cascade_judge_9b stop
```

可在 .env.unified 中设置 OMNI_MASTER_PORT（默认 29580）、OMNI_STAGE_INIT_TIMEOUT（默认 1200 秒）、OMNI_INIT_TIMEOUT（默认 1800 秒）以及 ASR_GPU_ID、JUDGE_GPU_ID、LLM_GPU_ID、TALKER_GPU_ID、CODEC_GPU_ID（缺省沿用 GPU_ID）。当前 YAML 的 devices: "0" 指每个容器中可见的单张 GPU。分容器会增加 CUDA context 等开销，单 L20 上需重新检查显存余量；不能认为单容器配置一定可原样运行。

### 验收标准

1. head 不启动本地模型进程，五个 headless Stage 正常注册。
2. 完成语音、文本、多轮、listen_only、工具调用及流式 TTS 基础验证。
3. 记录其他 Stage 容器 ID 和 GPU 进程，重启一个 Stage；其他容器和模型进程保持，重新连接后对话恢复。
4. 验证 Stage 崩溃与重注册；Master 重启保留已加载权重属于后续独立能力。

## 原生统一后端部署

需要 Linux、Docker Compose v2、NVIDIA Container Toolkit 和对应模型权重。详见[原生部署指南](deploy/native/README.md)。

### 1. 准备代码

```sh
git clone https://github.com/leslie2046/OmniDuplex.git
cd OmniDuplex
# 已有仓库执行 git pull origin main
test -f .env.unified || cp .env.unified.example .env.unified
```

在 .env.unified 中设置 HF_CACHE 为本机模型缓存目录。默认 HF_HUB_OFFLINE=1，启动前需要缓存所有模型。

### 2. 构建镜像

从官方基础镜像完整构建，脚本固定 vLLM-Omni 上游版本：

```sh
IMAGE_REPOSITORY=omniduplex \
IMAGE_TAG=0.34.0-native \
PUSH=0 \
sh scripts/unified.sh build
```

构建时执行原生接口导入检查，不代表 GPU 集成测试通过。

推送至私有仓库（按实际仓库地址调整）：

```sh
IMAGE_REPOSITORY=testdify.njueai.cn:6000/leslie2046/omniduplex \
IMAGE_TAG=0.34.0-native \
PUSH=1 \
sh scripts/unified.sh build
```

私有仓库使用 HTTPS。如需认证，先运行 `docker login testdify.njueai.cn:6000`。

**快速构建：** 若已有兼容的 0.34.0-native 镜像，且其包含固定上游版本，可复用已安装的 vLLM-Omni：

```sh
docker tag testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native omniduplex-base:native

OMNI_BASE_IMAGE=omniduplex-base:native \
OMNI_SOURCE_COMMIT="" \
IMAGE_REPOSITORY=testdify.njueai.cn:6000/leslie2046/omniduplex \
IMAGE_TAG=0.34.0-native \
PUSH=1 \
sh scripts/unified.sh build
```

基础镜像须在本地存在，否则先拉取；不确定版本时完整构建。

### 3. 配置部署

本地构建时在 GPU 服务器 .env.unified 中设置：

```dotenv
OMNI_IMAGE=omniduplex:0.34.0-native
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_INCREMENTAL_TTS=1
```

私有仓库部署使用默认值 `OMNI_IMAGE=testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native`，然后执行：

```sh
sh scripts/unified.sh pull
```

保留已有 HF_CACHE、端口和 GPU 配置。9B BF16 可能需要调整显存预算或停止其他 GPU 服务。

### 4. 启动 Pipeline

同一 GPU 切换前先停止已有服务。

| Profile | 架构 |
| --- | --- |
| `cascade_judge_9b` | 本地 ASR + Qwen3.5-4B Judge + Qwen3.5-9B BF16 + TTS |
| `minicpmo` | MiniCPM-o 4.5 原生端到端 |
| `aura` | AURA 2 融合响应判定级联（独立 Stage 容器） |

四种流水线统一入口：`sh scripts/pipeline.sh <cascade_judge_9b|cascade_judge_api|e2e|aura> start`。AURA 2 仅支持 Head + 四个独立模型 Stage。重启单个模型可用 `sh scripts/pipeline.sh aura restart aura`（或 asr/talker/code2wav）；详见 [AURA 部署](docs/NATIVE_AURA.md)。端到端模式不启动独立 ASR/Judge/LLM/TTS 容器，详见 [端到端部署](docs/END_TO_END.md)。

```sh
sh scripts/unified.sh stop
sh scripts/unified.sh start cascade_judge_9b
sh scripts/unified.sh logs
```

默认 API：http://127.0.0.1:8090；WebUI：http://127.0.0.1:18081，以 .env.unified 为准。远程麦克风访问使用 SSH 转发或经过认证的 HTTPS 反向代理。

```sh
sh scripts/unified.sh ps
curl http://127.0.0.1:8090/health
nvidia-smi
```

### 5. 增量 TTS（默认开启）

使用更新后的镜像，在 .env.unified 设置 OMNI_INCREMENTAL_TTS=1，重新启动：

```sh
sh scripts/unified.sh stop
sh scripts/unified.sh start cascade_judge_9b
sh scripts/unified.sh logs
```

默认开启；设置为 0 后重启即可回退整段文本合成。Qwen3 JSON / Qwen3.5 XML 工具轮次可播报工具标记之前的自然语言，工具结果续答继续增量合成；其他解析器仍回退整段合成。复用上游 Qwen3-TTS 历史命名的终止标记，不引入 JoyAI/AURA Plugin。Streaming TTS 已经实际部署确认可用。

### 工具解析器配置

默认根据 Qwen3 / Qwen3.5 模型选择官方解析器；可在 .env.unified 通过 OMNI_TOOL_PARSER 指定上游注册名称（例如 qwen3_json、qwen3_xml）。其他模型需显式配置兼容解析器。Function Calling / ReAct 已经实际部署确认可用。当前完整工具调用在 LLM 结束时解析，尚未实现工具参数增量输出；支持的 Qwen 工具格式可使用增量 TTS。

### 6. 更新与回退

固定标签不代表镜像内容相同。构建并推送后，部署端确认 `.env.unified` 的 `OMNI_IMAGE` 指向正确仓库，拉取并重建容器，然后执行 `sh scripts/unified.sh verify`。此命令从当前仓库向运行中的容器注入检查脚本，直接验证实际安装的 `listen_only` 协议及播放 ACK 补丁，即使容器镜像较旧也能检查。启动时亦会验证补丁，构建镜像记录 Git SHA 标签。

使用固定镜像标签；部署端先拉取新镜像（私有仓库部署），停止后重新创建容器，避免沿用旧镜像。

```sh
git pull origin main
# 按第 2 步构建/推送，同一个镜像标签保持不变
# 私有仓库部署在 GPU 主机执行 pull
sh scripts/unified.sh stop
sh scripts/unified.sh start cascade_judge_9b
sh scripts/unified.sh logs
```

固定使用 0.34.0-native 标签，不再逐次增加后缀数字。覆盖标签前，如需回退，请将当前运行镜像额外保存为本地 omniduplex:rollback（或记录镜像 digest 并确保仓库保留该镜像）。回退时临时设置 OMNI_IMAGE 指向备份，恢复部署配置、关闭实验开关并重启。WebUI 和 YAML 通过挂载加载，仅修改这些文件通常无需重新构建镜像。

### Stage 性能指标（实验性）

原生 Cascade 新增请求级单调时钟观测，复用原有 `vllm_omni.stage_metrics` 元数据。Stage 提交、首次/最后有效输出及真实终止由 Orchestrator 可见事件记录；Talker Codec 可能直接经 Connector 传输而不可见，缺失显示 —。原始上游指标仍保留，不将累计生成耗时称为纯推理时间。需要重建后端镜像并 GPU 验收；不引入 OTEL。

### 日常快速构建（本地 Runtime Base）

构建机已准备 `omniduplex-base:native` 时，直接运行 `git pull` 和 `sh scripts/unified.sh build`。默认复用本地基础镜像、跳过源码重装，并推送 `testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native`。缺少本地基础镜像时直接报错，不自动回退到联网安装。可用环境变量覆盖所有默认值（例如 `PUSH=0` 禁止推送）。需要从官方镜像重新安装固定上游版本时，显式指定 `OMNI_BASE_IMAGE=vllm/vllm-omni:v0.34.0 OMNI_SOURCE_COMMIT=01f5a2e29a4b5ee3717a152122e33ae645950a97`。

### Server input idle timeout
Native WebSocket sessions close with reason `audio_idle_timeout` after 60 seconds without a nonempty audio append or user text input. Silence PCM counts as input; control traffic does not. Active responses may finish, with at most 120 additional seconds of grace. Configure `OMNI_AUDIO_IDLE_TIMEOUT_S` in `.env.unified` (0 disables the extra guard; upstream timeouts remain). The normal upstream close path owns cancellation and resource release. This is a transport read-loop guard, not a replacement for engine lease reaping.

### 多会话并发验收（第一阶段）

三个 Cascade profile 默认 `duplex_session.max_sessions: 4`，所有 Stage 的 `max_num_seqs: 1` 保持不变。修改会话容量须协调重启整个 Pipeline；不需要重新构建镜像。先停止独立实验 ASR sidecar（如正在运行）。使用 `python3 scripts/native-bench.py --concurrency 4 --rounds 3 --output bench-text.json` 验证并发准入和独立文本轮次（随机编号探针），再使用 `python3 scripts/native-bench.py --concurrency 4 --rounds 3 --wav test.wav --output bench-audio.json` 验证音频链路。脚本采用原生 Realtime 显式 commit，不测 Smart Turn；TTFA 为首音频包到达，不是实际播放。编号匹配失败可能由模型指令遵循造成，不能单独证明串扰；相同 WAV 的测试也不能证明音频隔离。当前尚未验证并发 GPU 实测、打断、播放 ACK、Stage 排队及显存峰值。不要将 4 路准入配置等同于 4 路实时生成能力。

### Native Server-side MCP（第一版，待集成验收）

默认 Cascade WebUI 使用服务端 MCP：Head 内官方 MCP Python SDK 执行 Streamable HTTP。客户端可直接指定任意 HTTP(S) MCP URL、query token、headers 或 authorization（Bearer token），无需配置服务端环境变量。旧管理员别名仍可作为兼容回退。客户端首次 session.update 的 tools 可混合 `{type:"mcp",server_label:"juhe",server_url:"https://mcp.juhe.cn/mcp?token=YOUR_TOKEN",allowed_tools:[],require_approval:"never",timeout_ms:3000}` 和标准 function；服务端展开 MCP 工具定义，使用原生 function_call_output 准入及 response.create 续接，客户端继续执行自己的 Function。客户端指定地址由 Head 直接访问，包括内网地址；此模式仅适用于可信客户端和受控网络，不能直接暴露给不可信用户。凭据不进入模型工具定义。暂不支持审批和 SSE。MCP 注册必须在首次连接，修改需要重连。每次调用独立 SDK 会话，支持超时与取消，不保证外部副作用回滚。构建需要基础镜像已有 MCP SDK。需重建后端镜像并重启 Pipeline，尚未验证真实 GPU、混合批次与 ACK 续答。

WebUI 工具设置已拆分为 Function Calling 与 MCP 独立开关（Function 默认开启，MCP 默认关闭）。MCP 仅在 Native Cascade 模式可用，WebUI 不再执行 MCP ；连接前的检查按钮只验证 JSON 和客户端 Function，MCP 实际发现发生于首次 session.update。旧版后端的 MCP 浏览器注册入口不再提供。

## 初始本地超级管理员（待验证）

迁移 0012 增加用户 auth_source 和每 issuer 单个 local_admins 凭据。新部署的 `sh scripts/console.sh init` 生成用户名 admin 和 48 字符随机密码，写入权限 0600 的私有 .env.console，不向终端打印密码；已有 .env.console 不会覆盖，部署者可自行追加 OD_ADMIN_USERNAME 与 OD_ADMIN_PASSWORD（16–256 UTF-8 字节）。两者都空时不创建；只配置一个或格式不符时拒绝初始化。部署脚本在 Alembic upgrade head 后执行 app.local_admin，API startup 同样幂等初始化。数据库仅保存随机盐 scrypt 哈希，不保存密码原文。首次创建后修改环境变量不会自动覆盖密码；清空环境变量也不会删除已创建的本地账号。用户名变更须先显式重置。OIDC 仍需原有部署配置，但本地登录不访问 OIDC 服务，独立登录入口仅在已创建账号时显示。与 OIDC subject 完全隔离，不按姓名或邮箱合并；角色仍为 admin，用户管理显示超级管理员，不允许通过控制台禁用或降级。已有 OIDC 管理员不受影响。

修改私有 .env.console 中两项变量后，用 `sh scripts/console.sh reset-admin --tag v1` 显式重置（tag 应与实际镜像一致），随后按原部署参数重新 start --skip-build 更新容器环境。命令只在已有本地账号时生效；撤销全部该账号登录会话，原应用 API Key 仍有效，必要时另行吊销。保留部署文件访问权限，不提交、分享或记录密码。失败尝试由数据库统一限频（每 issuer 每分钟最多 8 次有效格式的尝试），未知用户名也计数；可能暂时影响合法应急登录，生产反代建议额外配置可信 IP 限速。登录成功、初始化、重置写脱敏审计，不记录密码或哈希。保护降级：存在本地账号时禁止直接 downgrade 0012，避免身份被误转换为 OIDC；需明确迁移计划。新增真实数据库及浏览器测试，生产 OIDC 故障演练仍待验证。

### 控制台 MCP 管理闭环（待验证）

Endpoint 与 Authorization 加密入 PostgreSQL，控制台直接注册、发现、读取 Schema、确认后真实测试，支持全局/指定用户私有范围、应用授权、API Key 继承和引用统计。迁移 0031 停用旧槽并清除旧目录/授权，需重新配置；不重启推理模型。详见 [控制台实施计划](docs/CONSOLE_IMPLEMENTATION.md)。

### Provider 模型级凭据与应用引用（待验证）

后端迁移 0032：模型独立加密 API Key、供应商密钥继承、单模型路由失效及应用引用计数，禁止删除被引用模型。复用 issuer 私钥卷，动态路由仍由 API LLM Stage 调用官方 API。新增 UI 待设计审核，真实模型推理探测及生产联调尚未完成。详见 [控制台实施计划](docs/CONSOLE_IMPLEMENTATION.md)。

### Provider 模型实际推理探测（待验证）

迁移 0033 持久化文本/结构化 Function Calling 探测结果。通过已有 Native API LLM Stage 和官方协议适配器执行，须先暂停并排空 API 级联服务；不执行外部工具。版本或凭据变化后旧结果标记 stale。新增 UI 待原型审核，实际供应商联调尚未完成。见 [实施说明](docs/CONSOLE_IMPLEMENTATION.md)。

### Provider 工具续轮与 Thinking（待验证）

迁移 0034：模型级 Thinking 三态配置；新增 `tool_loop` 与 `thinking` 探测模式，验证工具结果续轮及真实供应商协议中的请求级 Thinking 布尔证据，不记录思考正文。需同步更新 Native Head/API LLM Worker，真实供应商联调待验证，UI 待原型审核。详见 [实施说明](docs/CONSOLE_IMPLEMENTATION.md)。

### Provider 实际用量与余额（待验证）

迁移 0035：按已观测到的 API LLM 完成请求去重计量，保留历史模型、应用及密钥归属，缺失 token 不填零；支持查询 DeepSeek 官方账户余额，其他供应商未确认接口时明确标记不支持。统计不是供应商账单。需升级 Console 数据库与 Native Head，UI 待原型审核。详见 [实施说明](docs/CONSOLE_IMPLEMENTATION.md)。

### Provider API ASR（待验证）

迁移 0036：托管 API 级联应用可绑定独立远程 ASR 模型，新增 CPU `asr-api` Worker，支持硅基流动/vLLM/Xinference 官方整段转录接口。Gateway 验证 Native 路由确认，远程识别错误不回退本地；密钥仍由数据库加密管理。需升级匹配版本并显式启用，非流式；保留本地 ASR。UI 待原型审核。见 [实施说明](docs/CONSOLE_IMPLEMENTATION.md)。

### API ASR 指标与运维（待验证）

远程 ASR 与后续 Native stage 共用请求级时钟，记录实际识别往返耗时并持久化到 Console Trace；Monitor 独立上报 CPU Worker，Stage Control 支持维护排空后的独立重启、UDS 就绪验证和日志查询。无新增数据库迁移，无 UI 修改。实际 ASR 模型探测及语音联调仍待完成。

### API ASR 独立探测与识别尝试统计（待验证）

迁移 0037：ASR 模型通过生产 Worker 做短测试音频与参考文本比对，不触发 LLM/TTS、不保存内容。独立识别尝试账本统计成功、空结果、失败、取消及未知终态，并支持历史模型、应用、Key 筛选和会话识别 Trace。不依赖是否生成助手回复。新增 UI 待原型审核，真实语音联调待验证。见 [实施说明](docs/CONSOLE_IMPLEMENTATION.md)。

### Provider UI v1.8（已实现，待验证）

按审核通过的 v1.8 精简供应商页面、余额原位刷新、四列模型目录、启用开关、批量添加及引用应用弹层跳转；支持独立 ASR/LLM 应用配置、ASR 识别记录和 CPU Worker 运维。其他用户引用应用仅提供管理员只读详情。保留隐藏的后端能力，无新增数据库迁移。见 [实施说明](docs/CONSOLE_IMPLEMENTATION.md)。

### Console v1.9 界面精简与 MCP 全局共享（待验证）

按已审核原型移除系统设置、审计日志、MCP 和模型供应商页面的冗余说明；MCP 注册不再选择共享范围，统一由管理员注册为全局服务，同一身份域的应用按需授权开放工具，默认不授权。连接及凭据继续加密入库，执行时复核应用、密钥及工具授权。保留原数据库字段，不新增迁移。CI 与实际部署验收待完成。

### Provider 模型目录可靠性（待验证）

模型发现使用 5 秒异步总超时、1 MiB 响应上限，并在网络请求后复核管理员权限与供应商配置版本；配置已变更时拒绝返回旧目录。批量导入沿用统一事务锁顺序，拒绝未配置、停用和探测中的供应商，保留去重、500 模型上限及原子提交。未新增数据库迁移或 UI 修改；CI 与实际供应商目录联调待验证。

### Native API 传输边界与取消回归（待验证）

OpenAI-compatible 与 MiniMax SSE 共用解码后 8 MiB 总流量、1 MiB 单行及事件限制，不按固定大小累积 token delta；默认禁用环境代理，非法协议统一返回脱敏错误。ASR Worker 将非法 PCM 输入与上游故障区分，保持独立取消和资源清理。新增 CPU 测试覆盖畸形及超限 SSE、首段即时输出、LLM/ASR 取消清理。需要构建新版 Native 镜像并升级相关服务；真实供应商、GPU 与语音首包验收仍待验证。

### Native API ASR 过期轮次取消（待验证）

远程整段 ASR 提交后，Head 在识别等待期间每 50ms 检查可见的会话关闭、epoch 及固定路由变化；过期轮次取消子任务并等待清理，不提交迟到转录，不触发后续 Judge/LLM/TTS。正常完成不等待轮询周期，实际识别失败及外部任务取消沿用原语义。已经完成但随后过期的识别仍属于成功识别观测，不代表生成回复。取消 UDS 请求后 Worker 原有断开监测负责取消供应商请求；不能保证供应商已停止计费或远程运算。该机制只能感知已由 Native Runtime 更新的状态，不替代上游事件调度或语义打断。新增 CPU 回归测试，真实 Head 调度、GPU 及供应商取消验收待完成。需重建 Native 镜像，无 UI 或数据库迁移。

### Native API LLM 请求生命周期与 Worker 准入（待验证）

API Stage 收到终态即关闭生成器，未收到终态的 EOF 转为明确错误，避免请求 ID 悬挂。CPU LLM Worker 最多同时接收 4 个请求（含读取请求体、解析路由与流式生成），请求体上限 8 MiB、读取限时 5 秒；超限返回 413，容量不足返回 503，非法输入返回 400，不自动重试或回退。响应完成或断开后释放准入名额，保留 /health 传输就绪语义。新增 CPU/UDS 回归测试，实际 GPU、并发及供应商验收待完成。无 UI 或数据库迁移，需重建 Native 镜像。

### API Worker 独立并发配置（待验证）

`OMNI_ASR_API_MAX_CONCURRENT` 与 `OMNI_LLM_API_MAX_CONCURRENT` 分别控制 CPU ASR、LLM Worker 的请求准入，默认均为 4，允许整数 1–128。参数由服务端启动配置提供，不允许客户端覆盖；无效值拒绝启动。修改后需要重建对应 Worker 容器以读取新环境变量，不必重启 GPU 模型 Stage。实际可支持的端到端并发还受 Head、Judge、TTS、上游限流与 Console 配额约束。新增 CPU 配置验证测试，实际部署和容量压测待验证。

### API Worker 容量诊断（待验证）

ASR 与 LLM Worker 在私有 Unix Socket 提供 `/status`，输出进程内准入上限、在途数、剩余名额、累计接收、容量拒绝、释放次数及饱和标志；不返回音频、提示词、转录、路由或凭据。`/health` 保持独立存活检查，即使满载也不将健康容器判为故障。容器内可执行 `python -m omniduplex_native.api_asr_worker --status` 或 `python -m omniduplex_native.api_worker --status`。计数随 Worker 重启清零，accepted 包含后续校验失败的已准入请求，released 不代表推理成功。新增 CPU 测试覆盖满载、恢复及隐私边界，实际部署和压测待验证。无 UI 或数据库迁移，需重建 Native 镜像。

### API Worker 错误分类（待验证）

Head 侧区分私有 Worker 的容量耗尽（503）、请求过大（413）、非法输入（400）、远程 ASR 失败（502）和 Worker 超时；ASR Worker 外层执行期限超时返回 504，连接及读取超时单独分类。保留固定脱敏错误文本，不读取上游错误响应正文，不自动重试或回退。新增 CPU 测试覆盖状态码和 socket 超时。当前分类只保证 Native 内部错误边界，不新增 Console UI、数据库字段或公开协议错误码；实际部署与 CI 待验证。需重建 Native 镜像。

### API Worker 独立 OTEL 指标及部署诊断（待验证）

启用 `OMNI_OTEL_ENABLED=1` 时，ASR 与 LLM CPU Worker 使用独立 OTLP HTTP/protobuf metrics provider，每 15 秒导出进程准入指标 `omniduplex.api_worker.{limit,active,available,accepted,rejected,released}`；服务名分别为 `omniduplex-asr-api`、`omniduplex-llm-api`，标签仅包含固定 stage。默认关闭；Exporter 初始化故障不阻断推理，退出时尝试有界关闭。指标不包含请求内容、凭据或用户标识，计数重启清零；不等同于端到端推理成功率。通过 `sh scripts/stages.sh cascade_judge_api api-status` 查询 LLM 及已启用的 ASR Worker，也可指定 `llm-api` 或 `asr-api`。查询不重启容器；失败返回非零。CPU 回归包含真实 SDK 内存采集、禁用/启用/异常生命周期、容量同步快照；实际 OTLP Collector 联调及 GPU 部署待验证。无 UI、数据库迁移，需重建 Native 镜像。

### API Worker 请求结果与延迟指标（待验证）

独立于容量准入统计，已准入的请求在结束时记录一次 `omniduplex.api_worker.requests`（Counter）和 `omniduplex.api_worker.request_duration`（Histogram，ms），LLM 有可见文本时额外记录 `omniduplex.api_worker.first_text`（Histogram，ms）。固定标签为 stage、outcome；结果分类 success、empty、failed、cancelled、timeout、invalid、too_large。容量拒绝继续使用 rejected 指标，不计入已准入请求分母。耗时从 Worker 准入开始，包含请求体、路由解析及上游调用，LLM 总耗时还包含本地流式响应释放；first_text 是首个可见文本 delta，并非模型首 token、Head TTFT 或 TTFA。工具调用正常终态属于 success，即使无可见文本；ASR 空转录独立分类。上游与路由解析超时使用专门异常类型，保留脱敏错误。默认沿用 OMNI_OTEL_ENABLED，不新增 UI、数据库迁移或公开协议字段。跨进程 Trace、供应商 HTTP 限流细分、真实 Collector 和并发压测仍待验证或开发。

### API Worker 分阶段延迟与上游故障分类（待验证）

在请求结果指标中补充固定 outcome：rate_limited（上游 HTTP 429）、network_error（HTTP 连接或读写网络故障）、protocol_error（畸形响应、协议错误或不完整生成）。OpenAI-compatible、MiniMax、ASR 共享分类口径；路由解析错误仍沿用原有分类。ASR 上游错误继续通过内部 502 传递，不把供应商响应正文暴露给 Head；不自动重试或回退。

新增 Histogram `omniduplex.api_worker.phase_duration`（ms），固定标签 stage、outcome、phase。ASR 采集 request_parse、audio_encode、route_resolve、provider_total；LLM 采集 request_parse、route_resolve、provider_total，并在确有可见文本时补充 provider_first_text 与 provider_after_first_text。失败和取消时记录已进入阶段的实际持续时间；未进入阶段不产生样本。provider_total 包含本地流迭代与响应背压，不等于供应商 GPU 执行耗时，两个 first_text 指标也分别以 Worker 准入和 Provider 调用为起点。分阶段和总耗时属于不同统计口径，不直接将所有 Histogram 相加。新增确定性时钟、真实 SDK 内存采集、HTTP 模拟及 Worker 回归覆盖。CI 和真实 Collector/GPU 环境待验证，无 UI 或数据库迁移。

### Native API Head / Worker RPC 跨进程 Trace（待验证）

沿用 `OMNI_OTEL_ENABLED=1`、`OMNI_OTEL_SAMPLE_RATIO` 和 OTLP HTTP/protobuf 配置。Head 复用既有 tracer，在 ASR / LLM 私有 RPC 建立 CLIENT Span `omniduplex.api_rpc.asr` / `omniduplex.api_rpc.llm`，仅通过 Unix Socket HTTP header 传递合法的 W3C v00 traceparent。Worker 独立批量导出 SERVER Span `omniduplex.api_worker.asr` / `omniduplex.api_worker.llm`，服务名保持 omniduplex-asr-api、omniduplex-llm-api；合法父上下文继承采样，缺失或非法/重复 header 作为独立根 Span，不转发 baggage、tracestate 或供应商请求内容。请求结果、首可见文本及已测量阶段耗时作为固定属性，满载请求保留独立 capacity_exhausted Worker Span，不改变已准入请求指标分母。追踪初始化故障不影响推理或独立指标采集，默认关闭，队列有界。Head 的 RPC Span 与对应 Worker Span 共享 trace ID；现有 Head 请求结束时重建的 omniduplex.request Trace 仍独立，不宣称已贯通整条语音轮次、GPU Stage 或供应商内部 Trace。Head 侧仍采用现有错误传递口径，细分上游结果以 Worker Span 为准。新增真实 SDK 内存采集、ASGI 传输、取消清理及采样验证；实际 UDS/Collector/GPU 环境验收待完成。无 UI 或数据库迁移，需重建 Native 镜像。
