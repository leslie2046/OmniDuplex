# 构建、部署与运维

> **Native 推理模式配置。** 当前仅支持 `cascade`（`cascade_judge_9b` 配置）与 `e2e`（MiniCPM-o）。旧模式的部署入口、专属上游环境变量、代理和配置项已删除。升级前清理旧模式的应用、监控、路由池、滚动升级和 Stage 控制配置；不需要重建其他服务或删除数据库。数据库升级发现不支持的应用或旧模式会话时会明确阻止迁移，不会隐式删除数据或切换到其他模式。已有容器、数据目录和 Git 历史不由本次清理自动移除。

## 管理控制台 Docker 构建与部署

[控制台脚本](../scripts/console.py)使用独立的 Compose 项目 `omniduplex-console`，启动 Nginx 静态站点、FastAPI 实时网关和 PostgreSQL 17。控制台本身无需 GPU。部署和停服都不会操作推理容器。仅部署控制台即可管理用户、应用和密钥，Playground 和 SDK 还需要接入 Native Cascade 或 [MiniCPM-o 端到端](END_TO_END.md)。

### 首次部署

在仓库根目录执行。主机需要 Python 3.10+、运行中的 Docker Engine（Linux 容器）、BuildKit 和 Docker Compose v2.24+。脚本只使用 Python 标准库。Windows 可以将 `python3` 换成 `python`。

```bash
python3 scripts/console.py init
```

该命令从[模板](../.env.console.example)创建已被 Git 忽略的 `.env.console`，生成随机数据库密码，不覆盖已有文件。编辑并妥善保管此文件。含有 `$` 或 `#` 的字面值用单引号包住。

| 配置项 | 填写方式 |
| --- | --- |
| `OD_OIDC_ISSUER` | 身份提供方的 HTTPS issuer，必须与 Discovery 返回值完全一致 |
| `OD_OIDC_CLIENT_ID`、`OD_OIDC_CLIENT_SECRET` | OIDC 机密客户端凭据，启用授权码、S256 PKCE 和 `openid profile email` |
| `CONSOLE_PORT`、`OD_ORIGIN` | 本机默认端口为 `18082`，访问地址为 `http://127.0.0.1:18082`。Origin 不带路径或尾斜杠 |
| `POSTGRES_PASSWORD` | 保留自动生成的十六进制值。数据库卷初始化后只改文件不会更新库内密码 |
| `OD_CASCADE_UPSTREAM` | 可选。暂不接入推理时保持整行注释，接入方法见下文 |

在身份提供方登记回调 `http://127.0.0.1:18082/auth/callback`，生产环境使用实际 `OD_ORIGIN` 加 `/auth/callback`。取得首位管理员在该客户端下的 **OIDC sub**，不要用邮箱或显示名称代替。替换下面的示例值后执行。

```bash
sh scripts/console.sh pull
sh scripts/console.sh check
sh scripts/console.sh start --admin-subject "YOUR_OIDC_SUB"
```

`check` 只校验 Compose 配置和必填项。`deploy` 先检查本地 API 和 Web 镜像，等待数据库就绪，执行 Alembic 迁移，再按需初始化首位管理员、启动服务并通过 Nginx 请求匿名 `/api/me`。该请求应返回 401，表示网关已连接数据库并拒绝匿名访问。迁移失败时脚本会停止。已有活跃管理员时初始化命令不会替换管理员。

打开 [本机控制台](http://127.0.0.1:18082) 验证登录。未配置首位管理员时，新用户默认等待审批，可补跑 `deploy --admin-subject "YOUR_OIDC_SUB"`。登录、回调及真实推理需单独验收。

### 一键构建全部项目镜像

在构建机复制 `.env.build.example` 至 `.env.build`（已有文件保留）。填写仓库和标签，PUSH=1 表示全部构建成功后推送，PUSH=0 仅构建。执行 `sh scripts/build-all.sh`。

包括 Native Runtime（所有流水线和 Stage 共用）、Console API（与 Backup Worker 共用）、Console Web、Node Agent（Monitor + Stage Control）。Native 默认标签为 `0.36.0-native`，其余默认 `v1`。默认仓库为 `testdify.njueai.cn:6000/leslie2046`，可用 `BUILD_REGISTRY` 覆盖（空字符串表示不加仓库前缀）。Console API/Web 共用 `CONSOLE_TAG`，Node Agent 使用 `NODE_AGENT_TAG`；沿用已有 Native 构建参数、`IMAGE_REPOSITORY`、`IMAGE_TAG`、`CONSOLE_REGISTRY` 等覆盖项。标签和仓库应与目标部署配置一致；脚本不读取或改写部署环境文件。

构建机需 Docker、Python 3、可获取官方 `vllm/vllm-omni:v0.36.0` 镜像，推送时须有目标仓库权限。构建阶段任一步失败即停止，不开始推送；推送不是跨镜像原子事务，中途失败时可能已有部分镜像上传。不会启动部署服务、迁移数据库、重新创建运行容器或重启模型。PostgreSQL、Nginx 等第三方基础镜像由 Docker 按需获取，不作为项目自建镜像重复构建或推送。编排回归不需要 Docker daemon；实际构建、推送和部署结果须分别检查，不以编排测试代替。

### 同机一键启动、停止、升级

仅用于同一 Linux 宿主机上的 Console、Node Agent 和一条目标推理流水线，默认全级联 `cascade`。先按上面的说明准备 `.env.console`、`.env.pipeline` 和已有镜像；新脚本不会初始化配置、构建镜像、创建管理员或修改数据库配置。

```sh
# 已准备好镜像的正常启动：Agent → Console → 全级联 → verify
sh scripts/start-all.sh

# 先在 Console 暂停接入、确认所有受影响实例/直连客户端与运维任务排空
sh scripts/stop-all.sh --drained

# 日常标签镜像升级：先预拉取全部项目镜像，再由原入口按镜像 ID 升级
sh scripts/upgrade-all.sh --drained

# 其他正式 profile 或 Node Agent 中已有的明确项目
sh scripts/upgrade-all.sh --instance my-project --drained
```

`--drained` 是操作者已经完成暂停和排空的确认，**不是自动排空或解除维护**。无确认不停止或升级；升级仅用于运行中的目标部署，不用于首次安装。启动已完整运行的目标仅执行配置/Native 检查，不重建容器；部分运行时先按原运维路径核对，确已排空再传 `--drained`。启动/升级在 Agent 和 Console 已有 Docker 健康检查真正通过后才继续启动流水线；健康检查不等于 Console 到各 Agent 的授权正常，登录后仍须检查监控和运维状态。正常启动/升级执行已有 `pipeline.sh ... verify`（仍需实际登录和文本/音频探测）；共享级联或带 API TTS 的配置在同一 Head HTTP 就绪后额外用最多120秒等待同一代、完整拓扑的 Stage 路由快照。短暂不可用、尚在预热、过期或零可路由副本允许有界复查；Stage ID/数量/运行模式/副本计数不符、时钟异常、Head 代际变化立即失败并显示具体原因。超时仍失败，不重新启动或重复升级，不自动回滚或恢复接入。

这些入口只编排已有 `console.sh` 和 `pipeline.sh`，不会遍历远程节点，也不默认停止其他本机推理项目；检测到其他正在运行的本机项目时拒绝操作。Console/Agent 是共享组件，跨机或多流水线部署请继续用原分组件命令逐节点运维，操作者需自行核实所有共享依赖。停止顺序为目标流水线、Console、Agent，沿用原命令保留持久卷；独立备份任务仍按 `console.sh backup-start/backup-stop` 管理。若 Backup Worker 或一次性维护容器正在运行，涉及 Console 的启停/升级会拒绝执行，先用原备份入口停止或等待任务完成；需要时由操作者用原配置单独重启备份，不隐式启停或删除数据。

日常 `upgrade-all` 仍采用已配置标签的常规更新，原有按不可变 digest 且 `OMNI_CONFIRM_DRAINED=1` 的受控发布继续使用 `pipeline.sh <profile> upgrade`，不是一键包装的替代。所有命令必须通过本机 Unix Docker socket 执行。无新增环境变量或配置文件。

### 镜像与部署配置

构建机的 `.env.build` 供 build-all、单独 build 和 push 使用，Shell 显式覆盖优先。Console 继承 BUILD_REGISTRY，也可单独设置 CONSOLE_REGISTRY。构建机无需部署凭据。

部署机使用以下两份配置。迁移时只更新已有变量或补入缺失项，保留其余配置和密钥。旧版使用 local 的机器请显式保留原标签。下例适用于 Console、Node Agent 和托管 API Worker 同机部署，Agent 先启动以创建网络。

```dotenv
# .env.console
CONSOLE_REGISTRY=testdify.njueai.cn:6000/leslie2046
CONSOLE_TAG=v1
CONSOLE_OMNI_NETWORK=omniduplex-node-agent_default
CONSOLE_PROVIDER_RESOLVER_HOST=true

# .env.pipeline
OMNI_IMAGE=testdify.njueai.cn:6000/leslie2046/omniduplex:0.36.0-native
NODE_AGENT_IMAGE=testdify.njueai.cn:6000/leslie2046/omniduplex-node-agent:v1
```

Console 部署读取文件中这五项的单行字面值，忽略同名 Shell 变量。仅 API 加入指定的外部网络。无需额外网络时留空。两个开关默认关闭，允许 true/false 或 1/0。解析服务打开后仅绑定宿主机回环地址。若用无前缀本地镜像，在构建和部署文件都设置 CONSOLE_REGISTRY=，用 docker save/load 分发。

```sh
# 构建机单独构建 Console，.env.build 中 PUSH=1 时同时推送
sh scripts/console.sh build

# 部署机首次安装
sh scripts/console.sh pull
sh scripts/console.sh start
# 日常升级
sh scripts/console.sh upgrade
sh scripts/console.sh ps
sh scripts/console.sh logs
sh scripts/console.sh stop
```

Console、备份与推理服务启动均不构建镜像。Console API、Web 和备份使用同一仓库与标签，备份复用 API 镜像。`upgrade` 拉取 API 和 Web 镜像。拉取成功且镜像 ID 与现有容器不同时，执行 `stop` 再执行 `start`。首次部署和单独修改配置后使用 `start`。备份服务独立执行 `backup-start`。首次指定管理员仍可传 `--admin-subject`。

### 生产入口与日常维护

默认仅发布宿主机回环端口，数据库与 API 不发布端口。公网入口由同机 HTTPS 反向代理转发到 `http://127.0.0.1:18082`，将 `OD_ORIGIN` 改成外部 HTTPS 地址，设置 `OD_ALLOW_LOCAL_HTTP=false` 并同步修改回调。转发所有路径，保留 Host、Origin、Cookie、Authorization 和 WebSocket Upgrade 头，避免记录回调查询串、凭据和消息体。不要公开推理端口。

```bash
python3 scripts/console.py status
python3 scripts/console.py logs
python3 scripts/console.py stop
python3 scripts/console.py deploy
```

`stop` 根据实际运行容器的 `com.docker.compose.project=omniduplex-console` 标签停止 Console 服务，包括既有 Compose 项目内代理，不需要重复传入启动参数或读取 `.env.console`。兼容精确名称 `omniduplex-console-stage-relay` 的无项目标签旧代理，不操作其他 Compose 项目。定时备份 Worker 和一次性维护任务仍独立管理，完整维护前先执行 `backup-stop` 并确认没有正在执行的维护任务。`stop` 保留容器和数据库卷。升级前备份 PostgreSQL 和环境文件，使用新标签部署。只有数据库结构向后兼容时才能直接在 .env.console 恢复旧标签并重新 start 回退应用。不要删除数据库卷或用重新生成的密码覆盖旧配置。更多配置见[后端手册](../console/backend/README.md)。

## 推理运维与高可用

控制台已实现实例归属、独立排空、可选 Cascade 多实例路由池、最少连接数分配、联合健康检查、故障摘除与恢复、Native 实际生成探测、单 Stage 逐实例自动滚动重启及停止后续任务。数据库按 Alembic head 迁移；数据库版本以仓库迁移链为准。详见[控制台部署与运维](CONSOLE.md)。真实多 GPU 环境待验证。

镜像升级使用部署者固定的 digest，暂停并排空目标实例后，在该宿主机执行 `OMNI_CONFIRM_DRAINED=1 sh scripts/pipeline.sh cascade_judge_9b upgrade`。先拉取镜像，再整组重建 Head/Stage，保留数据卷，核验 image ID 和新 Head 路由就绪。完成实际文本+音频探测后手动恢复接入，再处理下一台。也支持可选 Console 自动滚动版本发布：部署者预拉取同一固定 digest、启用各 Agent 的受限发布能力并设置 OD_ROLLING_RELEASES 后，在服务详情发起整实例发布；失败保持暂停，不自动回滚。详见 [发布配置与安全边界](CONSOLE.md)。

<a id="原生-stage-解耦部署实验性"></a>

## 原生 Stage 解耦部署

全级联和端到端的多主机、多副本部署见[原生流水线跨主机部署](NATIVE_CLUSTER.md)。以下介绍原有的单机和双机固定拆分入口。

与单容器部署并存。采用 vLLM-Omni 原生 `--stage-id none`（API + Orchestrator + OmniMaster）和 `--headless --stage-id N`，不使用自定义 HTTP Stage 协议。

![独立 Stage 容器架构](architecture-stages.svg)

- 原生 Cascade 运行 head、asr、judge、llm、talker、code2wav、webui 七个容器。共享 `cascade` 还启动独立 asr-api、llm-api、tts-api CPU Worker；本地模型容器仍保留。同一 Head 按应用绑定选择对应路径。 [API TTS Stage](API_TTS.md)
- 所有服务复用固定镜像 `testdify.njueai.cn:6000/leslie2046/omniduplex:0.36.0-native`，共享同一份 Pipeline YAML。head 不启动本地模型 Stage，但需要 GPU 可见以完成原生平台/配置发现。
- 同一主机使用 host network、host IPC、SharedMemoryConnector 和共享初始化锁目录。Master 与 API 绑定 127.0.0.1；WebUI 通过 WEB_BIND/WEB_PORT 决定监听地址。默认使用可信单机部署。全级联可显式启用[跨主机 ASR 和 LLM](#remote-native-stages)。
- **边界：** 原生 Headless 支持独立 Stage 注册和重启，但具体 Duplex 动态重注册、单卡显存及音频流需 GPU 验证。重启 Stage 前结束当前会话；重启后建立新会话。Master 拥有 deployment ID 与 ZMQ 地址，重启 Master 仍须协调重启全部 Stage；不能把容器拆分等同于 Master 无损热重启。修改模型架构、Tokenizer、Stage 数目或 Head 侧配置也须重新初始化整个 Pipeline。WebUI 修改无需重启模型。

纯本地使用 `cascade_judge_9b`，共享部署使用 `cascade`（其启动脚本自动设置实验级联开关）。两者的 Judge 均使用 `Qwen/Qwen3.5-4B`，每次判定生成一个 `YES` 或 `NO` token。升级 Judge 时完整重启 Pipeline，让 Head 和 Judge 一起加载新配置。若共享 Hugging Face 缓存里还没有新模型，首次启动命令前加 `HF_HUB_OFFLINE=0` 允许下载。

如果仍在运行早期版本的同名 `cascade` 或 `cascade_judge` 分容器部署，先用原版本脚本停止原 Profile，再升级并启动 `cascade_judge_9b`。

### 首次切换

首次使用解耦部署必须先重新构建/推送镜像（沿用下方原生统一后端命令，不改变标签）。新增 headless 初始化补丁仅打开上游已有的 SH/EX 阶段锁，共享 /tmp 防止同卡模型初始化期间互相干扰。先停止原单容器部署，使用 `cascade_judge_9b` 时在 .env.pipeline 中设置 OMNI_EXPERIMENTAL_CASCADE=1，OMNI_IMAGE 指向所需镜像；共享 `cascade` 由启动脚本设置开关：

```sh
git pull origin main
sh scripts/pipeline.sh e2e stop
sh scripts/pipeline.sh cascade_judge_9b config
sh scripts/pipeline.sh cascade_judge_9b pull
sh scripts/pipeline.sh cascade_judge_9b start
sh scripts/pipeline.sh cascade_judge_9b ps
sh scripts/pipeline.sh cascade_judge_9b logs head
```

等待 head 的 HTTP 健康检查通过：

```sh
sh scripts/pipeline.sh cascade_judge_9b verify
```

使用原 WebUI 端口；无需改变 Realtime 客户端地址。首次启动时 head 等待远程 Stage 注册，不能等待 head 健康后才启动 Stage。

<a id="remote-native-stages"></a>

### 全级联跨主机 ASR 和 LLM（实验性）

本节的双机固定拆分仅支持 `sh scripts/pipeline.sh cascade`。A 始终运行唯一的 Head、Judge、Talker、Code2Wav、三个 API Worker 和 WebUI。两端通过 `OMNI_REMOTE_STAGES` 指定移到 B 的本地模型 Worker。应用仍按原来的绑定接入 A。Talker 和 Code2Wav 依赖共享内存，必须留在一起。

| 两端的 `OMNI_REMOTE_STAGES` | A 另外运行 | B 运行 |
| --- | --- | --- |
| 不配置双机参数 | ASR、LLM | 无 |
| `asr` | LLM | ASR（Stage 0） |
| `llm` | ASR | LLM（Stage 2） |
| `asr,llm` | 无 | ASR 和 LLM，各一个容器 |

**先准备两台受信 Linux GPU 主机。** 使用支持 `!reset` 的 Docker Compose v2（已用 v2.26.1 检查配置）、Python 3、iproute2 和 NVIDIA Container Toolkit。为这两台机器建立专用的双端 WireGuard 隧道，每端的对端 AllowedIPs 限定为对方的 /32。只允许来自该隧道对端的推理流量，防火墙拒绝从其他接口访问隧道地址。原生 ZMQ 通道没有应用层认证和加密，不能直接暴露给公网、普通局域网或多租户网络。除了 Master 端口，B 还要能连接 A 隧道地址上的动态 TCP 端口（握手、数据、协调器）。不得将 Head HTTP 或 API Worker 的本机接口转发给 B。脚本检查隧道路由、源地址和接口类型，密钥、AllowedIPs 和防火墙由部署者核对。

两端检出相同版本，使用[同一次构建的 Native 镜像](#2-构建镜像)，分别运行 `sh scripts/pipeline.sh init` 并编辑各自的 `.env.pipeline`。A 保留原有应用和 API 配置。B 从模板起步，不复制 A 的凭据。B 需要独立的模型缓存，A 仍需模型配置与预处理文件。两端的项目名、部署 YAML、本地 ASR 型号、远端各阶段的模型、容量和采样默认值须一致。B 的各容器还需要主模型元数据。切换放置、镜像或容量配置前先排空。已有单机部署先暂停接入、排空并用原配置执行 `sh scripts/pipeline.sh cascade stop`。

两端填写以下配置，仅角色不同。每个键只保留一行，格式为 `KEY=value`。启动脚本优先读取同名进程环境变量。地址应替换为各自实际的私有 IPv4 隧道地址。

```dotenv
OMNI_NATIVE_ROLE=head
OMNI_NATIVE_HEAD_IP=10.96.0.1
OMNI_NATIVE_WORKER_IP=10.96.0.2
OMNI_REMOTE_STAGES=llm
OMNI_MASTER_PORT=29580
OMNI_LOCAL_ASR_MODEL=Qwen/Qwen3-ASR-0.6B
```

B 把 `OMNI_NATIVE_ROLE` 改为 `worker`。示例只迁移 LLM。要同时迁移两个阶段，在两端都改为 `OMNI_REMOTE_STAGES=asr,llm`。按模型所在主机设置 `ASR_GPU_ID`、`LLM_GPU_ID`，两者默认沿用本机 `GPU_ID`。若 B 使用两张卡，可分别填 0 和 1。

兼容早期 ASR 单独部署的 `OMNI_ASR_ROLE`、`OMNI_ASR_HEAD_IP`、`OMNI_ASR_WORKER_IP` 三项，等价于只迁移 ASR。升级前先用原版本脚本和配置停止两端，更新脚本和镜像。迁移到新写法时删除这三项，禁止两套混填。

两台主机都使用本机 Docker Unix 套接字。在 A 运行 `ip route get 10.96.0.2`，B 运行 `ip route get 10.96.0.1`，核对路由都使用 WireGuard 且源地址正确。两端运行 `sh scripts/pipeline.sh cascade config`，核对 `services` 下 B 只有表中所选服务，A 没有这些本地 Worker，仍保留 `head`、`asr-api` 和 `llm-api`。配置输出可能含凭据，不要上传。容器入口根据角色替换原生命令的 Master 地址和 B 的副本地址，HTTP 仍绑定 `127.0.0.1`。

```sh
# A 先启动，在另一个终端观察 Head，不要等 A 的 start 返回才启动 B
sh scripts/pipeline.sh cascade start
sh scripts/pipeline.sh cascade logs head

# B 在 A 等待注册期间启动
sh scripts/pipeline.sh cascade start
sh scripts/pipeline.sh cascade ps
sh scripts/pipeline.sh cascade logs

# A 的 start 成功后在 B 和 A 分别执行
sh scripts/pipeline.sh cascade verify
```

B 的 `start` 只拉起所选容器，`verify` 逐个核对调度器进程、阶段身份和当前 Head 代次。B 的 `logs` 和 `pull` 默认覆盖所有选中阶段，也可追加本机的服务名。A 在同一代次的六个阶段都可路由并完成预热后启动 WebUI。经 Gateway 使用绑定本地 ASR 和 LLM 的应用完成文本、两轮语音、打断及下一轮恢复。结合两端 GPU 进程、同一请求的脱敏执行记录和客户端结果，逐项核实 B 执行了选定的识别或生成任务。不要直接相减两台主机上的单调时钟读数。

**故障和回退。** 隔离测试时停止 B，等心跳过期后，A 的 `verify` 应失败，本地请求不能静默切到 API 模型。当前本地 LLM 不可用时，同一 Stage 的 API 路径也可能受影响。B 缺席时 A 启动超时，已启动的容器保留供排查。每个 Head 代次对每个远端阶段只接受一次注册，已注册的 B 退出、升级或更改放置时，先暂停接入并排空，依次在 B、A 用原配置运行 `sh scripts/pipeline.sh cascade stop`，再按上述顺序重建。回退单机时保持 B 停止，A 删除 `OMNI_NATIVE_ROLE`、`OMNI_NATIVE_HEAD_IP`、`OMNI_NATIVE_WORKER_IP` 和 `OMNI_REMOTE_STAGES`（旧写法删除原三项），确认 A 的模型缓存和显存足够，再执行 `sh scripts/pipeline.sh cascade start` 和 `sh scripts/pipeline.sh cascade verify` 并复测语音。此双机固定拆分不支持单独重启远端阶段、原地升级、同机一键脚本或通过 Agent 管理远端 Worker。

### 单独更新 Stage

结束当前对话后，构建/推送镜像（如果修改了后端代码），只更新指定 Stage。例如：

```sh
git pull origin main
sh scripts/pipeline.sh cascade_judge_9b pull llm
sh scripts/pipeline.sh cascade_judge_9b restart llm
sh scripts/pipeline.sh cascade_judge_9b logs llm
```

命令只重建 llm 容器，不重建其他容器；如果涉及 Head 侧 Prompt、Bridge、调度、协议或模型配置，不能仅靠重启 LLM 更新 Head 中的代码。单 Stage 的重新注册与恢复目前尚未实测；如无法恢复，可完整 stop/start 回退。

本地服务名：head、asr、judge、llm、talker、code2wav、webui。共享部署另有 asr-api、llm-api、tts-api。WebUI 文件更新直接拉代码即可；如果需要重建 Nginx，执行 restart webui。

```sh
# 整体关闭
sh scripts/pipeline.sh cascade_judge_9b stop
```

可在 .env.pipeline 中设置 OMNI_MASTER_PORT（默认 29580）、OMNI_STAGE_INIT_TIMEOUT（默认 1200 秒）、OMNI_INIT_TIMEOUT（默认 1800 秒）以及 ASR_GPU_ID、JUDGE_GPU_ID、LLM_GPU_ID、TALKER_GPU_ID、CODEC_GPU_ID（缺省沿用 GPU_ID）。当前 YAML 的 devices: "0" 指每个容器中可见的单张 GPU。分容器会增加 CUDA context 等开销，单 L20 上需重新检查显存余量；不能认为单容器配置一定可原样运行。

### 单机验收标准

1. head 不启动本地模型进程，五个 headless Stage 正常注册。
2. 完成语音、文本、多轮、listen_only、工具调用及流式 TTS 基础验证。
3. 记录其他 Stage 容器 ID 和 GPU 进程，重启一个 Stage；其他容器和模型进程保持，重新连接后对话恢复。
4. 验证 Stage 崩溃与重注册；Master 重启保留已加载权重属于后续独立能力。

## 原生统一后端部署

需要 Linux、Docker Compose v2、NVIDIA Container Toolkit 和对应模型权重。详见[原生部署指南](../deploy/native/README.md)。

### 1. 准备代码

```sh
git clone https://github.com/leslie2046/OmniDuplex.git
cd OmniDuplex
# 已有仓库执行 git pull origin main
test -f .env.pipeline || cp .env.pipeline.example .env.pipeline
```

在 .env.pipeline 中设置 HF_CACHE 为本机模型缓存目录。默认 HF_HUB_OFFLINE=1，启动前需要缓存所有模型。

### 2. 构建镜像

在构建机的 `.env.build` 设置 BUILD_REGISTRY、IMAGE_TAG 和 PUSH。单独构建 Native 和全量构建共用这些设置。IMAGE_REPOSITORY 可指定完整 Native 仓库名，优先于 BUILD_REGISTRY。默认保留官方镜像内的 vLLM 和 vLLM-Omni 0.36.0。已有构建机请检查 Shell 和 `.env.build`，移除旧的 `OMNI_WHEEL`，按下列值替换旧镜像、标签和源码覆盖。

```dotenv
OMNI_BASE_IMAGE=vllm/vllm-omni:v0.36.0
OMNI_SOURCE_COMMIT=
IMAGE_TAG=0.36.0-native
```

本地基础镜像必须使用同版推理栈。构建成功后将推理机 `.env.pipeline` 的 `OMNI_IMAGE` 指向实际产物。用 `sh scripts/pipeline.sh cascade config` 或 `sh scripts/pipeline.sh e2e config` 核对镜像。停流后统一替换 Head 和全部 Worker，回退时一并还原原镜像、配置和脚本。需要推送时先登录对应仓库并设置 PUSH=1，然后执行以下命令。

```sh
sh scripts/pipeline.sh build
```

构建时执行原生接口导入检查，GPU 集成测试需在推理机单独执行。

### 3. 配置部署

本地构建时在 GPU 服务器 .env.pipeline 中设置：

```dotenv
OMNI_IMAGE=omniduplex:0.36.0-native
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_INCREMENTAL_TTS=1
```

私有仓库部署使用默认值 `OMNI_IMAGE=testdify.njueai.cn:6000/leslie2046/omniduplex:0.36.0-native`，然后执行：

```sh
sh scripts/pipeline.sh e2e pull
```

保留已有 HF_CACHE、端口和 GPU 配置。两个 Cascade 入口的本地 ASR 和 TTS 默认改为 0.6B；在推理主机 `.env.pipeline` 与 Console 主机 `.env.console` 使用相同显式选型（未设置取下列默认）：

```dotenv
OMNI_LOCAL_ASR_MODEL=Qwen/Qwen3-ASR-0.6B
OMNI_LOCAL_TTS_MODEL=Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice
```

也可分别选择 `Qwen/Qwen3-ASR-1.7B` 和 `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice`，无须另改 YAML；Talker 和 Code2Wav 强制选用同一 TTS 模型。0.6B CustomVoice 支持预置音色和语言，但不支持风格提示词；历史应用显式设置的风格参数不自动删除，升级前请核对，保留该能力时选择 1.7B，否则明确清除应用（及服务默认）的风格设置。未安装权重时先在维护窗口预下载。切换须排空会话、更新 Native 与 Console API/Web 镜像、整组 stop/start，不允许独立重启某个模型 Stage 混用新旧选型。端到端、独立实验与 API 供应商绑定不变。9B BF16 可能需要调整显存预算或停止其他 GPU 服务。

### 4. 启动 Pipeline

同一 GPU 切换前先停止已有服务。

| 命令参数 | 架构 |
| --- | --- |
| `cascade_judge_9b` | Qwen3-ASR-0.6B + Qwen3.5-4B Judge + Qwen3.5-9B BF16 + TTS |
| `cascade` | 全级联共享部署（本地与 API 来源） |
| `e2e` | MiniCPM-o 4.5 原生端到端 |

统一入口：`sh scripts/pipeline.sh <cascade_judge_9b|cascade|e2e> start`。全级联的独立 Stage 控制见上文；端到端不启动独立 ASR/Judge/LLM/TTS 容器，详见 [端到端部署](END_TO_END.md)。

日常升级执行 `sh scripts/pipeline.sh <profile> upgrade`。实例和 Node Agent 分别使用 `sh scripts/pipeline.sh instance <project> upgrade` 和 `sh scripts/pipeline.sh agent upgrade`。命令拉取当前部署配置的镜像，拉取成功且镜像 ID 与现有容器不同时才执行 `stop` 和 `start`。

```sh
sh scripts/pipeline.sh e2e stop
sh scripts/pipeline.sh cascade_judge_9b start
sh scripts/pipeline.sh cascade_judge_9b logs head
```

默认 API：http://127.0.0.1:8090；WebUI：http://127.0.0.1:18081，以 .env.pipeline 为准。远程麦克风访问使用 SSH 转发或经过认证的 HTTPS 反向代理。

```sh
sh scripts/pipeline.sh cascade_judge_9b ps
curl http://127.0.0.1:8090/health
nvidia-smi
```

### 5. 增量 TTS（默认开启）

全级联使用 `OMNI_INCREMENTAL_TTS`。在 `.env.pipeline` 设置，更新后端镜像并重建所选流水线容器后生效。

- `1`（默认）让 Qwen3-TTS CustomVoice 在收到可朗读文本时启动一次 Talker，后续追加文本，标点不重置提示词。最后一次追加携带结束标记。
- `0` 等完整回复后一次合成。两种模式都可流式返回音频。

仅收到最终文本、未知工具解析器或不支持增量的音色任务使用整段合成。工具参数不朗读。原生增量输入要求 Talker 使用单卡、关闭前缀缓存和投机解码。验收时用多句长回答核对首音、末句和打断后下一轮，确认每轮只提交一次 Talker 提示词。


### 工具解析器配置

Native LLM 的工具解析器由部署 YAML 中 LLM Stage 的 `hf_overrides.omniduplex_tool_parser` 显式声明，默认 Qwen3.5-9B 配置为 `qwen3_xml`。已有 `.env.pipeline` 的 `OMNI_TOOL_PARSER` 非空值优先于 YAML；启动时校验是否为上游注册的解析器。自定义旧 YAML 若依赖按模型名称自动选择，升级时须添加与真实 chat template 匹配的声明（例如 Qwen3 JSON 模板用 `qwen3_json`）或沿用显式环境变量。没有声明且无覆盖时，不推测解析器，工具调用请求明确拒绝；无工具对话不受影响。只有已验证的解析器格式允许增量语音，其他已注册解析器需等待完整输出。Function Calling / ReAct 已经实际部署确认可用。当前完整工具调用在 LLM 结束时解析，尚未实现工具参数增量输出；支持的 Qwen 工具格式可使用增量 TTS。

### 6. 更新与回退

固定标签不代表镜像内容相同。构建并推送后，部署端确认 `.env.pipeline` 的 `OMNI_IMAGE` 指向正确仓库，拉取并重建容器，然后执行 `sh scripts/pipeline.sh <profile> verify`。此命令从当前仓库向运行中的容器注入检查脚本，直接验证实际安装的 `listen_only` 协议及播放 ACK 补丁，即使容器镜像较旧也能检查。启动时亦会验证补丁，构建镜像记录 Git SHA 标签。

使用固定镜像标签；部署端先拉取新镜像（私有仓库部署），停止后重新创建容器，避免沿用旧镜像。

```sh
git pull origin main
# 按第 2 步构建/推送，同一个镜像标签保持不变
# 私有仓库部署在 GPU 主机执行 pull
sh scripts/pipeline.sh e2e stop
sh scripts/pipeline.sh cascade_judge_9b start
sh scripts/pipeline.sh cascade_judge_9b logs head
```

固定使用 0.36.0-native 标签，不再逐次增加后缀数字。覆盖标签前，如需回退，请将当前运行镜像额外保存为本地 omniduplex:rollback（或记录镜像 digest 并确保仓库保留该镜像）。回退时临时设置 OMNI_IMAGE 指向备份，恢复部署配置、关闭实验开关并重启。WebUI 和 YAML 通过挂载加载，仅修改这些文件通常无需重新构建镜像。

### Stage 性能指标

原生 Cascade 使用请求级单调时钟观测，复用原有 `vllm_omni.stage_metrics` 元数据。Stage 提交、首次/最后有效输出及真实终止由 Orchestrator 可见事件记录；Talker Codec 可能直接经 Connector 传输而不可见，缺失显示 —。原始上游指标仍保留，不将累计生成耗时称为纯推理时间。需要重建后端镜像并 GPU 验收；不引入 OTEL。

### 日常快速构建（本地 Runtime Base）

沿用[构建镜像](#2-构建镜像)的命令和 `.env.build`。模板 PUSH=0 仅构建；未配置文件或变量时，单独 Native 构建脚本默认 PUSH=1，须显式确认。默认按需拉取官方镜像，显式选择本地 `omniduplex-base:native` 时若缺失则报错。

### Server input idle timeout
Native WebSocket sessions close with reason `audio_idle_timeout` after 60 seconds without a nonempty audio append or user text input. Silence PCM counts as input; control traffic does not. Generation alone retains at most 120 additional seconds of grace. For ACK-only playback, Native tracks the response/epoch and server-sent audio cursor. Only validated, strictly advancing actual played-millisecond acknowledgements protect an outstanding response beyond the original absolute grace, until 120 seconds without effective progress. A fully played current audio chunk is not a final acknowledgement while the same response is still generating; final completion requires generation to end and the playback cursor to catch up. A first outstanding playback with no advancing ACK remains bounded by the original absolute grace and the 120-second stall window. Repeated, stale, invalid, out-of-bound acknowledgements, output generation and heartbeats do not renew progress. Once a naturally completed response has a validated final playback ACK, the configured idle window starts again at the later of generation completion and final playback confirmation, independently of the last-input clock. Explicit clear, cancellation, failure, duplicate/late ACK and stale owners do not restart the idle window. The generation/no-progress protection remains bounded; completion of an independent response does not expand another response’s protection budget. Configure `OMNI_AUDIO_IDLE_TIMEOUT_S` in `.env.pipeline` (0 disables the extra guard; upstream timeouts remain). The normal upstream close path owns cancellation and resource release. This is a transport read-loop guard, not a replacement for engine lease reaping.

### 多会话并发验收

两个级联入口使用同一 `cascade_judge_9b.yaml`，仓库默认 `duplex_session.max_sessions: 4`；实际容量可由实例覆盖，须核对生效配置，每 Stage 的 `max_num_seqs` 与会话容量独立。修改会话容量须协调重启整个 Pipeline；不需要重新构建镜像。先停止独立实验 ASR sidecar（如正在运行）。使用 `python3 scripts/native-bench.py --concurrency 4 --rounds 3 --output bench-text.json` 验证并发准入和独立文本轮次（随机编号探针），再使用 `python3 scripts/native-bench.py --concurrency 4 --rounds 3 --wav test.wav --output bench-audio.json` 验证音频链路。脚本采用原生 Realtime 显式 commit，不测 Smart Turn；TTFA 为首音频包到达，不是实际播放。编号匹配失败可能由模型指令遵循造成，不能单独证明串扰；相同 WAV 的测试也不能证明音频隔离。当前尚未验证并发 GPU 实测、打断、播放 ACK、Stage 排队及显存峰值。不要将 4 路准入配置等同于 4 路实时生成能力。

### Native 直连 WebUI 的 Server-side MCP

此段仅面向受控网络中的原生直连 WebUI：Head 内 MCP Python SDK 执行 Streamable HTTP。Console SDK/Playground 使用服务器托管 MCP 授权与目录，详见 [APPS](APPS.md) 和 [Realtime API](../console/src/realtime-api.md)，不得把 Native 私有直连参数作为公开网关能力。客户端可直接指定任意 HTTP(S) MCP URL、query token、headers 或 authorization（Bearer token），无需配置服务端环境变量。旧管理员别名仍可作为兼容回退。客户端首次 session.update 的 tools 可混合 `{type:"mcp",server_label:"juhe",server_url:"https://mcp.juhe.cn/mcp?token=YOUR_TOKEN",allowed_tools:[],require_approval:"never",timeout_ms:3000}` 和标准 function；服务端展开 MCP 工具定义，使用原生 function_call_output 准入及 response.create 续接，客户端继续执行自己的 Function。客户端指定地址由 Head 直接访问，包括内网地址；此模式仅适用于可信客户端和受控网络，不能直接暴露给不可信用户。凭据不进入模型工具定义。暂不支持审批和 SSE。MCP 注册必须在首次连接，修改需要重连。每次调用独立 SDK 会话，支持超时与取消，不保证外部副作用回滚。构建需要基础镜像已有 MCP SDK。需重建后端镜像并重启 Pipeline，尚未验证真实 GPU、混合批次与 ACK 续答。

WebUI 工具设置已拆分为 Function Calling 与 MCP 独立开关（Function 默认开启，MCP 默认关闭）。MCP 仅在 Native Cascade 模式可用，WebUI 不再执行 MCP ；连接前的检查按钮只验证 JSON 和客户端 Function，MCP 实际发现发生于首次 session.update。旧版后端的 MCP 浏览器注册入口不再提供。

## 初始本地超级管理员

私有 `.env.console` 配置 `OD_ADMIN_USERNAME` 和 `OD_ADMIN_PASSWORD`。已有账号不被环境变量自动覆盖；需要修改时使用 `sh scripts/console.sh reset-admin`，再启动 Console。此操作撤销该管理员的登录会话而非应用 API Key。完整初始化、限频、权限、备份及降级边界见 [Console 后端手册](../console/backend/README.md#初始本地超级管理员)，不要提交或回显密码。

## Node Agent

每台推理主机只启动一个 Agent。它与 Console 分离，Console 不挂 Docker Socket。

```mermaid
flowchart LR
  C[Console API / DB] -->|HTTPS + Monitor token| M
  C -->|HTTPS + Control token| S
  subgraph Host[推理宿主机]
    subgraph A[omniduplex-node-agent]
      M[Monitor 只读采样]
      S[Stage Control 受限运维]
    end
    M --> P[流水线项目 A]
    M --> Q[流水线项目 B]
    S --> P
    S --> Q
  end
```

1. 构建端使用 `sh scripts/build-all.sh`；部署端使用 `sh scripts/pipeline.sh init`，配置 .env.pipeline。
2. 编辑 `deploy/native/node-agent.yaml`（JSON 是 YAML 1.2 的子集），键是实际 Compose project，值是正式 profile（也可使用包含 profile 和 environment 的对象）。实例级 GPU、端口等非敏感参数可写入 environment；通过 pipeline.sh instance PROJECT start/stop/ps 读取。默认示例包含 cascade_judge_9b 和 e2e；仅列出实际部署的项目，全级联共享部署需修改为对应的物理 profile。
3. 对多流水线使用不同的 `OMNI_PROJECT`、GPU、OMNI_PORT、OMNI_MASTER_PORT、WEB_PORT；显式设置 OMNI_ALLOW_CONCURRENT=1 仅在已确认资源不冲突时使用。同一宿主机所有项目共享维护锁。每个项目仍需独立的原生 stage YAML 和足够 GPU 显存。
4. `sh scripts/pipeline.sh agent pull` 后执行 `sh scripts/pipeline.sh agent start`。停止流水线不会停止 Agent。服务默认仅绑定 127.0.0.1:8187。
5. 分别通过 `sh scripts/pipeline.sh agent token omniduplex-stages monitor` 和 `sh scripts/pipeline.sh agent token omniduplex-stages control` 取得凭据，私下填入 .env.console 中现有 OD_INFERENCE_MONITORS / OD_STAGE_CONTROLS 的对应实例。路径分别为 `/projects/omniduplex-stages/v1/monitor/snapshot` 和 `/projects/omniduplex-stages/v1/control`（HTTPS 可信反代，限制来源）。每个项目 token 和 journal 独立。E2E 支持监控连接，不提供独立 Stage 控制；Console E2E UI 展示未验证。

Docker socket 即使以 :ro 挂载也等价宿主机高权限。读写隔离为 HTTP scope 与不同 token，不是容器或 OS 级安全隔离；不得部署在公网。远程整组发布仍只支持默认 omniduplex-stages 项目的本地级联 profile，且必须显式 opt-in（CONTROL_RELEASE_ENABLED=1）。

共享级联的 Node Agent 会分别采集 API ASR、LLM、TTS 容器。Head 就绪快照中的 API TTS 本地适配 Stage 由采集器单独校验，GPU Stage 就绪快照仍对应 ASR、Judge、LLM、Talker、Code2Wav。升级时先更新 Console API 和 Web，再执行 `sh scripts/pipeline.sh agent pull` 和 `sh scripts/pipeline.sh agent start`。可用 `sh scripts/pipeline.sh cascade verify` 检查 Head 和各个 Worker 的实际就绪情况。

### 宿主机网络 I/O 部署与核对

升级 Console API/Web（数据库迁移 0053，增加独立网络历史及最新快照表）后，在每台推理宿主机执行：

```sh
sh scripts/pipeline.sh agent pull
sh scripts/pipeline.sh agent start
```

Agent Compose 挂载宿主机 /proc/1/net/dev 和 /sys/class/net 只读 bind mounts（不新增环境变量、不加入 host 网络、不增加 capability）；如已有外部反向代理严格限制 Monitor 路径，需按相同内部 HTTPS 鉴权策略允许 /projects/<project>/v1/monitor/host-network 的 GET。控制口与 Monitor ACL 不改变。不需要重启任何推理 Stage，升级 Agent 前须确认无正在执行的维护操作。现有 CPU/内存采集及历史保持原接口；旧 Agent 尚未升级时网络面板显示缺测。

在目标 Linux 主机运行 `cat /proc/net/dev`，并比较 `sar -n DEV 1`（主机已安装 sysstat 时）的对应网卡收发速率（kB/s 转 Mbps 按工具实际单位换算）；在资源页按网卡选择观察既有业务负载，注意分钟峰值、页面约一分钟刷新和监控计量时间差。若只有虚拟网卡、首次采样或挂载不可用，显示 —；不为获得测试数据主动测速或改变公网带宽。

### 配置迁移（从旧版）

- 构建配置放 .env.build（可选，按 .env.build.example；不含业务凭据）、Console 放 .env.console、推理放 .env.pipeline。构建和推理配置允许 Shell 覆盖。模型参数保留在 deploy/native 的 profile YAML。
- 在升级前备份原 .env.unified、.env.monitor、.env.stage-control、Console 数据库和原 Compose 文件。先确认没有正在执行的 Stage 操作，使用旧脚本停止旧 Monitor / Stage Control（不要删除旧卷）。推理无需为 Agent 替换而停机。
- 若 .env.pipeline 尚不存在，将旧 .env.unified 私下复制为 .env.pipeline（权限 0600），按新模板核对；将旧 MONITOR_BIND/PORT/INTERVAL 和镜像版本转为 NODE_AGENT_BIND/PORT/INTERVAL/IMAGE。项目与 profile 填入 node-agent.yaml。不要将旧 token、业务凭据写入 Git。原 Console DB 不变。
- Agent 创建新的项目粒度 token 和 journal；旧 journal 仍保留在旧 control-state 卷作为历史。更新 Console 对应实例 URL 和 token 前确保旧任务已经结束，旧 token 不自动迁移。确认新快照和控制 health 正常后才恢复运维操作。
- 旧 `scripts/unified.sh`、`scripts/stages.sh` 不再是公共入口；使用 `pipeline.sh <profile> <action>`。若仍运行历史单容器级联，先用旧版部署工具排空并停止再切换。实验 Pipecat 私有入口仍保留，配置合入 .env.pipeline；它不是正式四种流水线之一。
- 目前尚需真实 Docker、GPU、多项目并发及升级测试；不要在生产会话中直接验证重启。

多实例示例（仅按实际 GPU/端口修改）：

```json
{
  "omni-a": {"profile":"cascade_judge_9b","environment":{"GPU_ID":"0","OMNI_PORT":"8090","OMNI_MASTER_PORT":"29580","WEB_PORT":"18081","OMNI_ALLOW_CONCURRENT":"1"}},
  "omni-b": {"profile":"cascade_judge_9b","environment":{"GPU_ID":"1","OMNI_PORT":"8091","OMNI_MASTER_PORT":"29680","WEB_PORT":"18082","OMNI_ALLOW_CONCURRENT":"1"}}
}
```

执行 `sh scripts/pipeline.sh instance omni-a start` 等；项目参数在每次维护时一致加载。远程整组发布暂不支持实例级 environment 覆盖（避免与已准备的 release 配置冲突）。

<a id="cascade_shared"></a>

## 共享全级联

本节的启动和单槽位限制适用于原有部署。使用 [cluster 入口](NATIVE_CLUSTER.md) 时，API LLM 有独立槽位，按集群流程扩缩和探测。

已有共享部署更新脚本后可直接使用 `sh scripts/pipeline.sh cascade pull`，沿用现有 Compose 项目和实例配置。

全级联应用经 Console Gateway 连接配置的 Native Head。共享部署中，每个应用独立选择本地或 API ASR、LLM、TTS。非流式 ASR 在整段提交后识别；已声明并实现的流式 API ASR 在说话时持续上传 PCM，Head 判停后确认最终转写。不同模型组合共用 Response Judge，本地 TTS 使用 Talker、Code2Wav，API TTS 使用独立 Worker。文本输入直接进入逻辑 Stage 2。每个会话由应用选择本地 GPU LLM 或托管 API Worker。DeepSeek 和 Qwen 是后者的供应商选项。Gateway 在首个 session.update 后等待 Head 确认绑定，再放行输入。签名、绑定或供应商失败时禁止改走另一条路径。

### 配置与切换

启用共享级联时部署版本兼容的 Native、Node Agent 和 Console API 镜像。先暂停两个应用入口并排空会话，按原 Profile 执行 stop。保留原配置用于回滚。按[托管模型说明](API_LLM.md)配置 Console 凭据加密、供应商、模型和 Worker 的内部解析接口。以下地址为示例，Head 反向代理仅允许 Gateway 访问，不向客户端开放。确认 Console 容器可达该地址，Worker 能访问解析接口。

```dotenv
# .env.console
OD_SHARED_CASCADE=true
OD_SHARED_CASCADE_MAX_SESSIONS=4
OD_CASCADE_UPSTREAM=ws://inference.internal:18081/v1/realtime
OD_CASCADE_MANAGED_UPSTREAM=ws://inference.internal:18081/v1/realtime
OD_API_ASR_RESOLVE_TOKEN=<independent-asr-token>
OD_API_TTS_RESOLVE_TOKEN=<independent-tts-token>

# .env.pipeline
OMNI_ASR_API_RESOLVE_URL=http://127.0.0.1:18145/internal/omniduplex/api-asr/resolve
OMNI_ASR_API_RESOLVE_TOKEN=<independent-asr-token>
OMNI_TTS_API_RESOLVE_URL=http://127.0.0.1:18145/internal/omniduplex/api-tts/resolve
OMNI_TTS_API_RESOLVE_TOKEN=<independent-tts-token>
NODE_AGENT_CONFIG=./deploy/native/node-agent.shared.yaml
```

私有 API Resolver 配置缓存可选 `OMNI_API_RESOLVER_CACHE_TTL_S`，建议在 `.env.console` 与 `.env.pipeline` 设置同值（不设默认600秒）。修改后重建 Console API 和三个 API Worker；其它缓存/连接超时不受影响。详见 [缓存行为、范围及安全边界](OPENTELEMETRY.md)。


共享模式下，所有 Gateway 副本须使用同一个 PostgreSQL、身份域、完全一致的 Head 地址和相同的 OD_SHARED_CASCADE_MAX_SESSIONS。默认 4，按 Head 的实际会话上限和实测可承载并发取较小值。只验证单路时设为 1。网关在鉴权事务内统计该地址的有效会话租约，本地与 API 合计计数，文本会话也预留名额。平台总上限仍独立生效。满额返回 capacity_exhausted 和 WebSocket 1013。变更只影响新连接。按地址预留覆盖该 Head 的整套共享 Stage，不能跨别名、跨独立数据库或约束绕过网关直连的流量。更新前排空并统一重建 Console API，避免混用新旧准入逻辑。仅更新此网关逻辑无需重新加载推理模型。

按 [托管级联配置](API_LLM.md#console-托管-api-llm-模型)填写共享签名密钥和三个独立的解析令牌。启用共享级联前移除原本地级联路由池。升级旧共享部署需补齐 Worker 解析配置并停止旧实例后再启动。`cascade` 会启动三个 API Worker，保留原本地模型的显存预算。

```sh
sh scripts/pipeline.sh cascade pull
sh scripts/pipeline.sh cascade start
sh scripts/pipeline.sh cascade ps
sh scripts/pipeline.sh cascade verify
sh scripts/pipeline.sh cascade api-status
```

重建 Console 容器使变量生效。共享 Stage 维护前暂停全级联接入并等待所有共享会话排空。实例映射使用 [node-agent.shared.yaml](../deploy/native/node-agent.shared.yaml)（内部容量/profile 标识仍为 `cascade_shared`，不是公开 model 或 pipeline.sh 命令），重建 Agent。Console 的监控配置使用 `service: cascade` 与 `profile: cascade_judge_9b`。共享实例禁用整实例滚动发布。

同一个 Head 可并行提供本地和 API TTS，应用在模型配置中选择合成模型。 [API TTS 配置](API_TTS.md)

### 验收与回退

1. 记录 Head 与各 Worker 的容器 ID、StartedAt 和 GPU 进程。确认每个共享 Stage 只有一个容器。verify 检查注册、预热和套接字，生成效果需用真实请求验证。
2. 保持原会话上限，通过 Gateway 分别测试全级联的四种 ASR/LLM 绑定（本地/本地、本地/API、API/本地、API/API），最后再次测试本地/本地。每种绑定使用新会话，先发送 session.update 并等待确认。分别验证文本、语音、Judge 拒答、打断和下一轮；非流式 API ASR 只在音频提交后执行，流式 API ASR 在用户说话时发送音频并在最终轮次边界确认；文本输入不触发 ASR。核对对应 Worker 用量及完成标记（本地路径不得增加对应 API Worker 计数），助手音频及上下文无串线。该试验不提高并发容量。
3. 排空后逐个执行 `sh scripts/pipeline.sh cascade restart asr`，将 asr 依次替换为 judge、talker、code2wav、llm、llm-api、asr-api 和 tts-api。每次重新 verify 并复测两种应用。只允许目标容器改变。llm-api 故障时验证本地仍可响应，API 失败不得触发本地生成。
4. Stage 2 共用本地注册槽位，本地 LLM 脱离期间两条路径都可能不可用。Head 仍持有 Master 和通信资源。禁止独立重启 Head。若 Head 代次改变、恢复超时或对话异常，保持排空，执行 `sh scripts/pipeline.sh cascade stop`，恢复原配置、镜像和独立 Profile，关闭 OD_SHARED_CASCADE 并重建 Console，验证后恢复流量。

### 同机 Agent 连接

先用 `sh scripts/pipeline.sh agent start` 启动 Agent。在 .env.console 中设置 `CONSOLE_OMNI_NETWORK=omniduplex-node-agent_default`，监控和控制地址均使用 `http://agent:8187/projects/omniduplex-stages/v1/` 前缀，分别接 `monitor/snapshot` 和 `control`。运行 `sh scripts/console.sh start` 时，Compose 将 API 接入已有网络。无需手动创建网桥或给 API 添加 agent 别名。启动检查会在 API 容器内分别请求监控快照和控制健康接口，预期均为 HTTP 200。连接失败会提示检查网络，401 时核对对应令牌。诊断告警不阻止 Console 启动。

### 单命令交叉语音验收

在同机部署的项目根目录运行。使用默认 Console 容器名和 Compose 单副本，宿主机需要 Python 3、Docker 和 nvidia-smi。准备两个无工具的测试应用，都使用全级联。分别配置本地 ASR + 本地 LLM、本地 ASR + API LLM，允许手动提交语音和音频输出。此 smoke 只验证本地 ASR 的两条 LLM 路径；其他绑定按上面的四组合验收执行。测试期间暂停其他请求。使用 API ASR 时音频也会发送至配置的 ASR 供应商；上述 smoke 的托管应用仅向所选 LLM 供应商提交识别后的问题，可能计费，请使用非敏感测试语料。

```sh
sh scripts/pipeline.sh cascade smoke
# 或指定 30 秒以内的 16 kHz 单声道 PCM16 录音
sh scripts/pipeline.sh cascade smoke /tmp/question.wav
```

按提示隐藏输入两个应用 Key。默认先通过本地应用合成一句问题，再将相同音频按本地、API、本地顺序经 Console Gateway 发送。若本地应用没有按要求朗读或 Judge 选择聆听，请使用明确提问的录音。测试不重启服务，可能在 Console 留下测试会话。

PASS 要求每轮有完成的音频回复和五个 Stage 的执行指标，API 完成标记与 Worker 计数增量 0、1、0 一致，前后每个原生 Stage 均唯一可路由且容器和 GPU PID 保持稳定。以上是交叉证据，无法直接追踪每条请求的进程 PID。指标不足、其他流量干扰或 PID 无法匹配时返回非零，请查看 CHECK 提示。每轮成功接收后更新临时私有目录中的 report.json 和回复 WAV，按需清理。自动合成轮不计入报告。

## 升级：全级联只接受一个公开模式

`cascade` 是新应用配置、SDK 查询参数 `model` 和 `session.update.session.model` 的唯一全级联标识。旧客户端需同时更新这两处；查询参数省略时仍依据应用绑定。旧标识不再提供运行时别名。

1. 备份数据库、现行部署配置及旧镜像清单；停止接入并排空全级联，确认滚动任务和 Stage 运维无未解决操作，停止旧 Console 副本。不要混用新旧 Console API / Web。
2. 迁移配置。把 `OD_SESSION_DEFAULTS` 中原本地级联的键收敛为 `cascade`，原托管级联默认值单独放到 `OD_CASCADE_HOSTED_SESSION_DEFAULTS`（未设置保持原透传）。`OD_GATEWAY_ROUTE_POOLS`、`OD_ROLLING_RELEASES` 的全级联键及 `OD_INFERENCE_MONITORS` 的 service、Webhook 的 services 改为 `cascade`。实例 ID、端点、Token 与物理 profile 不变；同一物理端点只保留一个 Monitor。
3. 使用 API 模型时，按[托管级联配置](API_LLM.md#console-托管-api-llm-模型)设置 Head、签名密钥及解析令牌。旧静态部署按[迁移步骤](API_LLM.md#旧静态路由迁移)将模型接入 Console。
4. 使用当前 Console 部署入口执行 Alembic upgrade head 后启动 API 与 Web（0040 是历史全级联合并迁移，不是当前目标版本），复核已有应用的 ID、API Key、模型和 ASR 绑定，以及两种来源的真实调用。原托管模式完全没绑 LLM 的旧应用保持不可接入（迁移时停用），不会自动开始本地推理。原两种模式的服务级暂停按保守规则合并：任一路原先暂停则统一服务仍暂停；管理员核验后再恢复。
5. 回滚应恢复升级前数据库备份与两端配置和镜像；不尝试用一个合并后的状态猜恢复旧独立策略。原来以模式命名的监控指纹可能重建，既有历史不会被自动挂到未确认的新实例。验证维护及监控后再放量。
