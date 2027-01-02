# 原生流水线跨主机部署

`sh scripts/pipeline.sh {cascade|e2e} cluster NODE ACTION [SLOT]` 是独立启用的集群入口。单机、双机固定拆分和 Python Relay 仍按[原部署方式](DEPLOYMENT.md)运行。集群不需要创建多套完整实例。应用继续绑定逻辑模型，Gateway 仍是客户端的唯一入口。下文使用[三节点示例](../deploy/native/cluster-example/cluster.json)中的名称，示例容量需要按实机校准。

| 流水线与命令 | 一个 Head 管理的原生 Stage | 可以单独放置和增减的单元 |
| --- | --- | --- |
| `cascade` | `cascade_judge_9b.yaml`，0 ASR、1 Judge、2 LLM、3 Talker、4 Code2Wav | `asr`、`judge`、`llm`、`speech`（3 和 4 同机） |
| `minicpm-o`，命令用 `e2e` | `minicpmo.yaml`，0 Thinker、1 TTS、2 Token2Wav | `thinker`、`speech`（1 和 2 同机） |

下图是示例清单的实际放置。连线表示 Head 与 Worker 的通信关系。B 和 C 只需要能通过隧道双向访问 A。

```mermaid
flowchart LR
    GW[Gateway 副本] --- DB[(PostgreSQL)]
    subgraph A["A · 10.78.0.1"]
        CH[全级联 Head]
        EH[端到端 Head]
        CJ[Judge]
        CS[Talker + Code2Wav]
    end
    subgraph B["B · 10.78.0.2"]
        ASR[ASR]
        TH[Thinker]
    end
    subgraph C["C · 10.78.0.3"]
        LLM[LLM]
        ES[TTS + Token2Wav]
    end
    GW --> CH
    GW --> EH
    CH --- CJ
    CH --- CS
    CH --- ASR
    CH --- LLM
    EH --- TH
    EH --- ES
```

- 每种流水线只启动一个 Head、一个前端和一个原生 Orchestrator。它拥有 Master、Coordinator 和独立的 Stage Pool。应用在同一条流水线内按授权和路径共享副本。两条流水线可以共用主机和 GPU，彼此不借用副本、会话或租约。没有跨流水线编排。
- 一个 `slot` 代表一个副本或强绑定组。组内每个 Stage 一个容器、一个 GPU 索引，两端可用同一张卡。按表中顺序分配。组内使用 host IPC、同一 Compose 项目的临时卷和按流水线、代次和 slot 隔离的共享内存数据与唤醒信号。跨主机边使用原生 TCP/ZMQ。禁止拆开 `speech`、复用同一 slot 身份或把共享内存跨主机挂载。
- 每台推理主机一个 Node Agent。它采集本机资源和容器状态，按已授权范围执行停止。推理请求、心跳和数据都不经 Agent。只放 Worker 的机器无需启动 Head 或 WebUI。

## 1. 准备主机、信任网络和模型

1. 用相同版本的代码和固定摘要的 Native 镜像，按[原生构建说明](DEPLOYMENT.md#原生统一后端部署)构建。所有节点需要 Linux、NVIDIA Container Toolkit、本机 Docker Unix socket、Compose v2、Python 3.11+、iproute2。Head 也需要可见 GPU 做配置发现。检查各机 GPU 索引、预算、显存、共享内存、时钟同步和模型缓存。统一配置 `HF_CACHE`，各机可以使用各自的本机路径。提前缓存相同版本的模型与 tokenizer，建议 `HF_HUB_OFFLINE=1`。注册会核对配置指纹、模型标识和声明的 revision，镜像和权重文件的实际摘要由部署者核验。
2. 预先建立受控的 WireGuard 网络。每个节点使用唯一的 RFC1918 IPv4，对端密钥和 `AllowedIPs` 一一绑定到该节点的 `/32`。示例 A、B、C 分别是 `10.78.0.1`、`10.78.0.2`、`10.78.0.3`。可跨不同底层网段，保证 Head 与各 Worker 双向路由、正确源地址、有效 MTU 和稳定握手。在 B 用 `ip -j route get 10.78.0.1` 核对 WireGuard 接口及 `prefsrc`，A 反向逐台查。启动器检查接口和路由，不配置隧道、NAT 或防火墙。
3. 将节点视为同一受信任域。只允许清单内的对端经隧道访问 Master（示例 TCP 29580、29581）、Coordinator 和原生动态 TCP 端口。仅放行 Master 端口无法传输数据。禁止把内部模型 RPC 暴露到公网、共享局域网或非受信租户。不要用端口转发改写 Worker 身份。Head 的 HTTP 仅监听回环，Gateway 经下节的私网反向代理接入。
4. 各机从仓库根目录执行下列命令。修改示例以符合实际拓扑，同步同一份清单。`deploy/cluster/` 必须只含 `cluster.json`，整个目录只读挂进容器。将密钥、备份、Agent 配置放在别处。

```sh
sh scripts/pipeline.sh init
mkdir -p deploy/cluster
cp -n deploy/native/cluster-example/cluster.json deploy/cluster/cluster.json
sh scripts/pipeline.sh cascade cluster b config
sh scripts/pipeline.sh e2e cluster b config
```

`config` 校验结构和 Compose 渲染，只输出当前节点的服务名等摘要。B 应分别只有 `worker-ear-0` 和 `worker-brain-0`。不启动容器时也可以用 `--inventory deploy/native/cluster-example/cluster.json` 检查示例。实际部署使用默认路径，不要覆盖别的部署。

### 清单与容量

- `cluster` 是同一物理资源域的稳定标识。两个 Head 和所有 Gateway 必须看到相同的节点、GPU 身份及预算，使用同一个 PostgreSQL。禁止用多个域名或多份清单给同一块卡重复分配预算。`nodes.<node>.gpus` 的键为物理 GPU 索引字符串，值为允许同时占用这块卡的会话数。同一会话的多个 Stage 命中同一块卡只计一次，跨两条流水线的不同会话分别计数。显存是否足够需另行验证。
- `head`、`master_port`、`http_port`、`max_sessions` 属于一条流水线。`limits` 是每个副本各 Stage 的 `max_num_seqs`，语音组取两端较小值。MiniCPM-o 每 Stage 固定 1，通过独立副本增加并发。`workers` 中的每项只写 `unit`、`node`、`gpus`。冷启动时每个单元至少一个，首批 Worker 建立原生客户端后才能对外服务。
- `api` 仅全级联允许开启。API ASR、LLM、TTS Worker 随全级联 Head 同机部署，通过本机 Unix socket 服务。按实际授权路径占用相应的原生副本，API Worker 仍按在途任务计数。文本和语音可切换的会话保留语音资源，只有服务端锁定纯文本输出时才跳过语音组。

## 2. 打通 Gateway 和 Head

在 Head 的 `.env.pipeline` 配置下表中的左列，在 Console 的 `.env.console` 配置右列。每个密钥使用独立的随机值（例如分别执行 `openssl rand -hex 32`），允许 32–256 个字母、数字、下划线或短横线。仅需要启用的流水线填写。私有配置文件权限设为 `0600`，不要把实际值写入清单、命令历史、诊断记录或版本库。

| Head | Gateway | 用途 |
| --- | --- | --- |
| `OMNI_CLUSTER_CASCADE_KEY` | `OD_CLUSTER_CASCADE_KEY`，同值 | 级联准入和租约 |
| `OMNI_CLUSTER_E2E_KEY` | `OD_CLUSTER_E2E_KEY`，同值 | 端到端准入和租约 |
| `OMNI_CLUSTER_CASCADE_ADMIN_KEY`、`OMNI_CLUSTER_E2E_ADMIN_KEY` | 不下发 | 分别在对应 Head 容器内使用，维护和签发一次性探测凭据 |

集群不是原多实例路由池成员。启用的模式只配置一个专属上游，不同时设置该模式的 `OD_GATEWAY_ROUTE_POOLS` 或旧的实例滚动发布。外部客户端只知道 Gateway 地址。例中两个私网域名都解析到 A，分别指向两套 Head。回环以外必须用 `wss` 和 Gateway 信任的证书。容器中的回环地址属于该容器。示例将端到端上限从默认 1 提到清单中的 2。

```dotenv
OD_CASCADE_UPSTREAM=wss://cascade.internal.example/v1/realtime
OD_E2E_UPSTREAM=wss://minicpm.internal.example/v1/realtime
OD_E2E_MAX_SESSIONS=2
OD_SHARED_CASCADE=false
```

Gateway 对同一会话的 HTTPS 准入、续租、释放和 WSS 推理使用同一份系统证书信任配置，并直接连接上游。使用私有 CA 时，将根证书安装到每个 Gateway **容器内**的系统信任库，确保服务端证书包含对应的上游域名。仅安装到宿主机不会改变容器中的信任库。更新信任库后用新会话验证。

在 A 的 Nginx 创建两个仅 Gateway 可访问的独立 TLS server。以下片段对应全级联，端到端把域名与端口分别改为 `minicpm.internal.example` 和 `8091`。将[代理片段](../deploy/native/nginx-cluster.conf)复制到 include 指定的位置。替换监听地址、来源允许列表、证书和证书私钥路径。先执行 `nginx -t`，确认实际来源 IP 匹配。不要给该 server 增加兜底转发。

```nginx
server {
    listen 10.78.0.1:443 ssl;
    server_name cascade.internal.example;
    ssl_certificate /etc/nginx/tls/cascade.crt;
    ssl_certificate_key /etc/nginx/tls/cascade.key;
    allow 10.78.0.10;
    deny all;
    set $od_head_port 8090;
    include /etc/nginx/cluster.inc;
}
```

代理只放行 `/v1/realtime` WebSocket 及 `/internal/omniduplex/cluster/` 下的 `offer`、`prepare`、`renew`、`cancel` 四个 POST。禁止转发状态、排空、停止、签发探测凭据等维护入口。Gateway 获取快照，重新校验应用、凭据、参数、权限和版本，在原有准入事务里一次性预留，Head 再核对同一个分配。仅转发一次性会话凭据。浏览器 Cookie、应用 Key 和管理密钥不随 WebSocket 发给 Worker。

纯本地级联若使用本地 ASR 参数覆盖或签名 Stage 追踪，也要在 Head 和 Gateway 分别配置同值的 `OMNI_LLM_API_ROUTE_SECRET` 和 `OD_CASCADE_ROUTE_SECRET`（独立随机值，至少 32 字节）。

可选的本地/API 混用需要同时满足以下条件。

- 清单 `pipelines.cascade.api=true`，Gateway 配置 `OD_SHARED_CASCADE=true`、`OD_CASCADE_MANAGED_UPSTREAM` 与 `OD_CASCADE_UPSTREAM` 完全相同、`OD_SHARED_CASCADE_MAX_SESSIONS` 与 Head 一致。平台总上限、模式上限、原生副本和 GPU 预算均生效。
- 按[共享全级联](DEPLOYMENT.md#共享全级联)配置 `OMNI_LLM_API_ROUTE_SECRET` 与 `OD_CASCADE_ROUTE_SECRET`，以及 ASR、LLM、TTS 各自的 `OMNI_<类型>_API_RESOLVE_URL`、`OMNI_<类型>_API_RESOLVE_TOKEN` 与 `OD_API_<类型>_RESOLVE_TOKEN`。签名密钥与三个解析令牌需要相互独立，也不能和集群密钥共用。仅允许受信任 Worker 访问其解析端点，凭据仍经原有授权流程获取。两端的本地 ASR/TTS 型号声明保持一致。
- API LLM 在 Stage 2 有独立的进程内客户端。全部本地 LLM 掉线后，健康的 API 路径仍能执行，反向也独立。首次冷启动仍需要完整本地拓扑。Worker 的 `active/limit` 反映本地在途任务，不能证明供应商可用。新建或恢复会话不换模，不自动重放失败的付费任务。

先备份数据库和现有配置，使用同版本 Console API 与全部 Gateway 副本。按[控制台部署](CONSOLE.md)准备环境及镜像，执行 `sh scripts/console.sh check`、`sh scripts/console.sh deploy`。后者执行 Alembic 升级。确认 `python -m alembic current` 在 API 容器内至少包含迁移 `0055`（`realtime_sessions.native_allocation` 和活动租约索引）。只有配置更改时也要重建 API 容器，单纯拉镜像或重启旧容器不会更新环境。

## 3. 启动、探测与核对

所有节点都先检查 `config`，确认镜像、项目和本机服务列表。第一次部署可以按相同命令把 `start` 换成 `pull` 拉取镜像。先在 A 启动，随后在 B、C 启动，不要等待 A 的 HTTP 就绪才启动 Worker。每行在对应主机执行。只部署一种模式时，只保留该模式和相关节点。

```sh
# A
sh scripts/pipeline.sh cascade cluster a start
sh scripts/pipeline.sh e2e cluster a start
# B
sh scripts/pipeline.sh cascade cluster b start
sh scripts/pipeline.sh e2e cluster b start
# C
sh scripts/pipeline.sh cascade cluster c start
sh scripts/pipeline.sh e2e cluster c start
# A
sh scripts/pipeline.sh cascade cluster a ps
sh scripts/pipeline.sh cascade cluster a status
sh scripts/pipeline.sh e2e cluster a status
```

每个项目名为 `od-<cluster>-<pipeline>`。`ps` 和 `logs [slot]` 只看本机。`status` 在 Head 所在节点执行，返回 `generation`、模型、预算、API 在途量、Worker 所在节点及原生副本号、排空状态和活动租约。首次注册后等待各单元从 `missing` 或 `unavailable` 变为 `probe_required`。如果超时，查各节点 `logs`、WireGuard 路由、防火墙、模型缓存、显存及镜像摘要。不能根据进程启动或注册判断生成可用。

在 A 准备带 `websockets`（支持 `websockets.asyncio.client` 和 `proxy=None`）的 Python 3.11+ 环境，准备两段不同的非敏感问题，各为不超过 60 秒的 16 kHz 单声道 PCM16 WAV。在仓库根目录的私有 `.env.test` 设置 `OD_TEST_ENDPOINT=wss://<gateway>/v1/realtime`。`OD_PERF_LOCAL_KEY` 用全本地全级联测试应用，`OD_E2E_TEST_API_KEY` 用端到端测试应用。前者允许手动提交、覆盖会话设置和音频输出，不绑定付费模型或工具。不要把应用 Key 换成 Head 密钥。确认测试目标后执行。

```sh
OD_TEST_RUN=1 OD_TEST_CONFIRM_TARGET=1 sh scripts/pipeline.sh cascade cluster a probe --wav first.wav second.wav
OD_TEST_RUN=1 OD_TEST_CONFIRM_TARGET=1 sh scripts/pipeline.sh e2e cluster a probe --wav first.wav second.wav
sh scripts/pipeline.sh cascade cluster b verify
sh scripts/pipeline.sh e2e cluster b verify
sh scripts/pipeline.sh cascade cluster c verify
sh scripts/pipeline.sh e2e cluster c verify
sh scripts/pipeline.sh cascade cluster a verify
sh scripts/pipeline.sh e2e cluster a verify
```

一次 `probe` 仅证明这次实际选中的一组副本。若同一单元有多个副本，逐一指定 `probe SLOT`。每次需要一次性探测凭据、正常的应用授权和可用容量。两次不同响应须完成、有非零 PCM、实际返回帧覆盖所选副本，清理会话后这些副本才会变成 `ready`。首轮用于预热。模拟播放 ACK 不验证人耳听感、语义或打断。`verify` 在 Worker 节点检查真实调度进程、启动标识及当前代次，在 Head 节点还要求整条流水线的全部已声明副本和启用的 API Worker 就绪。部分降级期间整体验证可能失败，单条可用路径可以继续运行。

### 每台主机一个 Agent

按[Node Agent 部署](DEPLOYMENT.md#node-agent)准备同版镜像。以 [B 的示例](../deploy/native/node-agent-cluster.example.yaml) 为模板，给每台主机单独生成允许列表，只列本机项目。修改 `node` 后将绝对文件路径写入 `.env.pipeline` 的 `NODE_AGENT_CONFIG`。不要将该文件放入清单目录。镜像、Agent 和本机启动器须使用相同项目名及同一个维护锁文件。

```sh
sh scripts/pipeline.sh agent pull
sh scripts/pipeline.sh agent start
sh scripts/pipeline.sh agent ps
```

默认回环 `127.0.0.1:8187`。用 `sh scripts/pipeline.sh agent token od-voice-cascade monitor` 获取该项目只读凭据，控制凭据使用 `control`。分开保管，远程使用受限 HTTPS。以下路径均须加前缀 `/projects/<project>` 及对应 Bearer 凭据。

- `GET /v1/monitor/snapshot` 返回 `sampled_at`、`host_ref`、节点、GPU 和本地容器列表。用 `host_ref` 和物理卡去重。Agent 失联、数据过期或采集失败时标为未知，不据此触发切流或停止。
- `GET /v1/control/health` 检查运维能力。`POST /v1/control/cluster/stop` 只接受 JSON 对象 `{"slot":"ear","target":"<该组最新快照的 target>","generation":"<当前 Head 代次>"}`。仅限已在 Head 封存的完整 Worker 组。执行前重新核对本机容器、启动标识和 Master，拒绝过期目标、半组和 Head/API 操作。返回后核对快照及 Head 摘除状态。失联或应答丢失时先核对，禁止自动重试。该操作只停止容器。切换放置前再用下节的本机 `stop SLOT` 移除。
- 集群的 Agent 接口供运维调用。不要填进旧实例的滚动重启配置。启停、扩容及生成探测由指定主机的启动器执行。

## 4. 扩缩容和恢复

### 同代加副本

冷启动用原生拓扑每个 Stage 的首个客户端，后续按新增放置动态注册，无须在当前 Head 里预设空槽。可在线增删既有受信节点上的 `workers` 项，前提是主机、硬件预算和所用原生配置不变。以为全级联增加 B 上的第二个 LLM 为例，先确认显存和模型已就绪。

1. 在清单目录**外**制作新文件，在 `pipelines.cascade.workers` 下增加 `"chat-two":{"unit":"llm","node":"b","gpus":["1"]}`。B 的 1 号卡也运行端到端 Thinker，两个模式共用该卡会话预算，实机显存不足时另选已声明且有余量的卡。
2. 先更新 A，再同步其他节点。使用同一文件系统内的原子重命名替换 `deploy/cluster/cluster.json`，保留被挂载的目录和旧 slot。不要原地改写半份 JSON。核对 `config`，在 B 执行 `sh scripts/pipeline.sh cascade cluster b start chat-two`。命令只启动指定服务，禁止重建其他服务。
3. A 执行 `sh scripts/pipeline.sh cascade cluster a status`，核对原 `generation`、原副本和新增的 `replicas`。在 A 运行 `OD_TEST_RUN=1 OD_TEST_CONFIRM_TARGET=1 sh scripts/pipeline.sh cascade cluster a probe chat-two --wav first.wav second.wav`，然后在 B 执行 `sh scripts/pipeline.sh cascade cluster b verify chat-two`。并发验证两个副本均有实际输出。若只有一个可用语音组，请依次用定向探测让两个副本分别执行。
4. 更换单元时保持相同流程。语音组一次新增两个容器；端到端增加并发需要 Thinker 和语音组都有余量。已有会话保持原绑定。

### 单独移除与重注册

```sh
# A，先停止新分配。反复核对 leases，等目标会话主动结束
sh scripts/pipeline.sh cascade cluster a drain chat-two
sh scripts/pipeline.sh cascade cluster a status
sh scripts/pipeline.sh cascade cluster a seal chat-two
# B，确认当前 Master 已封存这次启动的进程才停止并移除
sh scripts/pipeline.sh cascade cluster b stop chat-two
# A，等待该 slot 的 replicas 清空，再修改清单
sh scripts/pipeline.sh cascade cluster a status
```

`seal` 在存在目标租约、原生请求绑定或状态不确定时拒绝。保留旧清单直到确认脱离。永久移除时删除清单中的该项并同步，保留每个单元至少一项用于下次启动。短期维修可以保留清单；在 B 重新 `start chat-two`，A 执行 `resume chat-two` 后再次定向探测。新进程会获得新的原生副本号。更换主机时先加新 slot 再缩掉原 slot，Gateway 和应用不用修改。

真实故障时，Agent 心跳不影响 Worker 选择。Head 依据 Coordinator 的 UP、客户端挂接和推理心跳共同判断，心跳超过 35 秒视为不可用。失效或被移除的副本不再分配，相关会话终止，不自动迁移；旧代注册、失效租约和错误副本的输出不会恢复会话。先隔离旧进程，确认 Master 已摘除，核实旧容器已退出后再启动对应 slot，重新探测。组内单端意外退出时先恢复缺失端，完整组通过探测后才能接流。失联状态下不能让 Agent 盲停。若旧进程状态、Head 代次或成员关系无法确认，执行整代恢复。

### 整代维护和回退

只暂停新会话可执行 `sh scripts/pipeline.sh cascade cluster a drain`，取消暂停用 `resume`。已获授权的一次性本地探测可在暂停期间运行，普通会话会被拒绝。更改节点、地址、GPU 预算、调度限制、API 拓扑、镜像或模型需要重新部署。涉及共享节点及 GPU 清单的变化，先排空所有受影响的流水线。只重建一条时保留另一条的专属项目和卷。

1. 先暂停受影响的 Gateway 入口和 Head。检查 `status`、下节的活动租约、API 在途量和另一流水线的设备占用。等待会话、请求及原生绑定归零后执行 `seal`（不带 slot）。**整代封存后不能 resume**，已有的探测凭据作废。不要独立重启 Head。
2. 保留旧清单，在仅放 Worker 的节点先 `stop`，再在 Head 节点执行同一模式的 `stop`。该命令先移除本机 Worker，Head 只有在所有 Worker 都已摘除且 API 已空闲时才关闭。若仍在等待心跳摘除，在 A 查看 `status` 后重试 `stop`。不要用 `down -v` 或自动清理其他项目。
3. 若 Master 已丢失或无法确认安全停止，保持入口隔离。按项目名、原清单和容器标签人工核对并隔离全部该代进程、未完成的 API 请求和残留端口，等待旧数据库租约到期，确认无旧进程后才允许新代启动。启动器会拒绝在 Head 已退出或只剩旧容器的项目中直接拉起新 Head。不能以超时为依据强制接管 GPU，也不保留旧 Worker 热权重。
4. 恢复已知可用的清单、镜像与密钥，重复启动、探测及验证，再恢复入口。回到单机时清空相应的 `OD_CLUSTER_*_KEY`，还原旧上游、模型和路由配置，重建 Gateway，执行[全级联单机流程](DEPLOYMENT.md#原生-stage-解耦部署)或[端到端单机流程](END_TO_END.md)。Python Relay 使用原有对照入口和独立测试应用。可保留 0055 的可空列。若必须降级数据库，先暂停写入、备份追踪记录、确认没有活动原生租约，降级会丢弃该列。

## 5. 追踪与验收

Head 通过 `status` 返回 `leases[].ref`、分配的 slot、`actual` 及关联 API 类型。`actual` 只记录实际从被选副本收到过输出的 Stage。不要把计划分配视为执行成功。Head 日志中 `native_execution` 的 `generation/request/stage/replica` 可与 Worker 的 `native_worker` 逐项匹配，`native_membership` 记录注册与摘除。`request` 与会话 `ref` 是不同的脱敏标识。在对应身份域的 Console API 容器里可用只读命令反查会话。以下示例适用默认 Compose 项目。将 `REF` 设为要查询的 32 位脱敏会话标识。

```sh
api=$(docker ps -q --filter label=com.docker.compose.project=omniduplex-console --filter label=com.docker.compose.service=api | head -n 1)
docker exec "$api" python -m app.cluster_trace --node b
docker exec "$api" python -m app.cluster_trace --pipeline minicpm-o --include-ended --limit 20
docker exec "$api" python -m app.cluster_trace --ref "$REF" --include-ended
```

Head 租约有效期 20 秒，Gateway 通常每 5 秒先续数据库再续 Head。迟到的请求不能越过上次确认时间的 25 秒上限。数据库租约 30 秒。关闭时确认 Head 已清理再交还容量，无法确认时保留到数据库租约自然过期。遇到断网或异常退出，数据库仅有最后一次已持久化的执行证据。`active=false` 不能单独证明容器可停，仍须检查 `seal`。追踪记录遵循既有会话留存策略。

### 无 GPU 的网络和契约检查

```sh
python3 -m unittest discover -s tests -p test_cluster.py
python3 -m unittest discover -s tests -p test_cluster_control.py
sh tests/test-nginx-configs.sh
sh tests/test-cluster-agent.sh "$NODE_AGENT_IMAGE"
python3 tests/cluster_profiles.py "$NATIVE_IMAGE"
sh tests/test-cluster-transport.sh "$NATIVE_IMAGE" "$(command -v wg)"
```

- 前两项需要 PyYAML，代理测试使用 Docker。Agent 测试使用本次构建的本地 Agent 镜像，在不挂 Docker 套接字、不分配 GPU 的容器中验证同机去重、凭据隔离和无法确认时拒绝控制。
- 配置测试使用本次构建的本地 Native 镜像及示例环境，分别渲染纯本地级联、启用 API 的级联和端到端。在启动模型前用原生解析器比对同一流水线各容器的声明，预期通过 6 + 6 + 4 个启动入口。
- 最后一项要求支持 WireGuard 的 Linux 内核、Docker、兼容镜像运行库的 `wg` 可执行文件以及创建隔离测试网络与临时 `NET_ADMIN` 容器的权限。在两个隔离底层网络中建立 A 到 B、C 的临时隧道，核对原生 Master、独立 IPC、注册、EngineCore 握手、Coordinator 的 UP 心跳、请求及张量往返。应分别看到全级联 6 个和端到端 4 个副本通过。测试使用 CPU 数据回送，不加载模型或调用外部供应商。

Linux 上可单独验证两个 Gateway、私网代理与 PostgreSQL 租约。安装 Console 后端测试依赖和带 TLS 的 Nginx，将 `OD_TEST_DATABASE_URL` 指向独立的 PostgreSQL 17 测试库，允许创建和删除临时 schema。在仓库根目录执行以下命令。

```sh
cd console/backend
python -m pytest -q tests/test_cluster_gateway.py tests/cluster_nginx.py
```

第二个文件是可选的长连接测试，使用临时证书和两个仅监听回环的 Nginx 进程，加载上面的代理片段。推理池和输出使用测试替身。两条流水线均需保持同一副本分配超过首个 30 秒租期，期间从另一个 Gateway 争抢末位应收到 `capacity_exhausted` 和 1013，释放后能再次接入。

### 实机验收矩阵

先用相同模型、输入、负载与版本保存单机基线。使用至少两台真实推理主机、同一身份域、共用 PostgreSQL 的两个 Gateway 和隔离测试应用。所有测试逐模式记录版本、镜像摘要、清单、并发、复现操作、预期、实测、脱敏证据和回退结果。仅用非敏感问题，在明确授权及预算内测试第三方 API。

| 项目 | 操作及预期 |
| --- | --- |
| A1 拓扑和授权 | 每种模式一个 Head，每台主机一个 Agent。用不同应用访问同一池，切换放置后不改应用。越权、错误模型或陈旧代次须拒绝。验证级联文本和语音，端到端按[能力边界](END_TO_END.md)核验语音及文本转写、拒绝不支持的输入。不能把转写算作纯文本对话。 |
| A2 跨机实推 | 首轮把本地 ASR 放 B，其他级联单元放 A。再分别迁移 LLM、Judge、语音组，以及端到端 Thinker、语音组。每种放置测两轮有声回答、播放中打断和下一轮恢复。在 Head 和目标主机匹配同一请求的执行记录与客户端结果。非法拆组须在启动前拒绝。 |
| A3 扩缩 | 每个单元分别按上一节做 1 → 2 → 1。记录两副本实推、排空中在途完成、其他 Stage 的容器启动时间及会话连续性，Head 代次不能改变。 |
| A4 容量 | 两个 Gateway 争最后一个 Talker 名额，恰好一个成功，另一方收到 `capacity_exhausted` 和 1013。跨两个 Head 再争一张卡的最后一席。保持成功方超过 30 秒，验证续租。分别注入握手失败、部分预留失败、重复关闭、断网过期和迟到续租，核对无超卖、无残留并能重新准入。 |
| A5 路径隔离 | 保留其他依赖，先建立 API LLM 会话，排空并停全部本地 LLM。验证已有和新建 API 会话均可完成语音、本地路径明确失败。恢复本地副本后反向中断 API LLM Worker，核对实际模型、用量、取消和终态，不重放。 |
| A6 故障边界 | 依次停止 Agent、隔离单 Worker、隔离整台 Worker 主机。检查资源未知与真实推理故障的区别、控制拒绝、相关会话终止和其他可执行路径连续。恢复后要求新注册、预热和探测，检查旧代心跳与迟到帧无效。 |
| A7 排空与回归 | 单独暂停一个 Head，另一模式继续。回退单机并经原 Python Gateway Relay 复测本地/API 并发、历史和音频隔离、交叉取消。按[性能对照](REALTIME_PERFORMANCE.md)记录相同负载下的成功率、TTFT/TTFA P50、P95 和失败原因；端到端单独采样并注明不适用的事件。 |
