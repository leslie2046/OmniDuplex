# 推理服务与统一入口

第 04 页[交互原型](design/console/04-services.html)。以下为目标设计。[控制台网关](../console/backend/README.md)支持本地级联与 AURA 2 的固定上游路由。只读服务列表与详情已实现，待验证。实际 Stage 观测仍待接入。

| 服务 | 对外 model | 目标部署 | 原生上游 model |
| --- | --- | --- | --- |
| 本地级联 | `cascade-local` | `cascade_judge_9b` | `Qwen/Qwen3-ASR-1.7B` |
| API 级联 | `cascade-api` | `cascade_judge_api` | `Qwen/Qwen3-ASR-1.7B` |
| 端到端 | `minicpm-o` | MiniCPM-o 4.5 | `openbmb/MiniCPM-o-4_5` |
| AURA 2 | `aura` | `aura` 独立 Stage | `aurateam/AURA_2` |

每个服务对应一个独立部署，一个级联部署内部可以包含多个 Stage 容器。首版不提供流水线编排或副本调度。

## 对外协议

1. 同一域名通过 HTTPS/WSS 共用 443。调用 `GET /v1/models` 获取当前用户或 API Key 有权访问且已启用的公开标识。只返回服务级信息。
2. 建连示例为 `wss://voice.example.com/v1/realtime?model=cascade-api`。网关校验凭证和服务授权，通过[应用](APPS.md)密钥或绑定应用的短期票据解析推理服务，可省略 model。显式传入时，拒绝重复、未知或与应用不符的标识。实例不可用时报告失败，禁止自动把本地请求改送外部 API。
3. 建连时按白名单映射到固定上游地址及上游 model。两种级联的原生标识相同，不能据此反推目标实例。按[原生客户端适配器](../webui/backend-adapter.js)为这些目标补充 `duplex=1` 和 `autostart=0`，保留首次会话初始化。
4. 一个 WebSocket 固定一个服务。若 `session.update.model` 存在，须与公开标识一致，转发时改为该实例的原生值；缺省时沿用握手选择。会话事件中回传的模型标识对外保持一致，不修改工具参数和对话文本。切换服务重新建立连接。
5. 客户端按部署能力提交提示词、采样、音色及轮次策略。部分字段仅建连时有效。外部模型名、上游 URL 和凭证由服务端管理，不允许客户端覆盖。公开服务标识与供应商的模型 ID 分开记录。

## 控制台边界

- 推理服务页按模式展示实例健康、连接数、首音延迟、连接示例、实际运行结构和能力。管理员查看 API 级联引用的供应商。从服务卡片进入详情，按实例查看模型与 Stage、资源、耗时与实时日志。切换实例只改变查看对象，不重启或重新配置服务。
- 模型供应商页维护连接和可选模型。预设目录和管理流程参考 [PrismLab 的供应商管理](https://github.com/leslie2046/PrismLab/blob/main/frontend/src/components/ProviderManager.tsx)与[余额说明](https://github.com/leslie2046/PrismLab/blob/main/docs/provider-balances.md)。供应商和模型分别控制启用状态。模型可沿用供应商凭据或单独设置。API 级联仅列出已配置且双方均已启用的 LLM。供应商仅支持 LLM 与 ASR。ASR 登记不改变当前部署的语音识别阶段。批量获取不保存连接，确认导入后一起保存，跳过已添加项及其他类型。别名在同一供应商内唯一。
- 当前 [API LLM Worker](API_LLM.md) 在启动时读取配置。当前仅能选择已加载的模型，变更需单独应用并提示重启及在途请求影响。目标是按应用解析每个会话的模型绑定，需先改造 Worker。注册供应商不会产生新的对外 model。
- 普通用户试通话时选择自己的应用。每把 API 密钥归属于一个应用，继承该应用绑定的服务。会话、用量、审计按公开标识关联，后台记录实际部署及模型版本。

## 部署与验收

[分阶段部署](../docker-compose.stages.yml)与[统一部署](../docker-compose.unified.yml)默认都可能占用宿主机 8090。多实例同机时需隔离监听端口、主控通信端口、Compose 项目与套接字、GPU 资源和共享目录。不同主机或网络命名空间可复用内部端口。仅对外暴露统一入口。

验收时同时建立三条连接，核对两个级联请求分别到达本地及 API worker，端到端使用自身的初始化参数。覆盖错误标识、跨服务越权、会话中途改 model、目标离线和身份过滤。当前 WebUI 的直连 URL 仍按原配置工作，设计稿不改变运行行为。

## 推理服务只读管理（待验证）

新增管理员接口 `GET /api/admin/inference/services` 和推理管理侧栏，按当前 OIDC issuer 统计四种模式的应用绑定。仅本地级联与 AURA 2 已有网关路由，API 级联和 MiniCPM-o 标记待接入。对已配置固定上游的 HTTP(S) `/health` 发起两秒超时探测，不跟随重定向、不使用代理、不读取响应正文或返回内部地址。HTTP 200 仅表示健康端点正常，不等同于实际模型就绪；其他 HTTP 状态标记未知，连接失败标记探测失败。无新增数据库迁移。实际 Stage、GPU、活动会话、历史模式、首音及日志仍待运行时观测接口；参考架构明确标注，不提供虚假运行值。公开标识对话框不是 `/v1/models` 接口。新增权限和探测单元测试，待 CI 与实际视觉验收。OpenAPI 类型生成待同步。

## 模型供应商目录（待验证）

迁移 0006 新增 `model_providers` 和 `provider_models`，升级前备份 PostgreSQL。降级至 0005 会删除目录，不影响原有应用、密钥、会话。管理员按当前 OIDC issuer 管理供应商与 LLM/ASR 模型，支持增删改查、启停、版本检查、搜索、分页、目录发现与批量导入。写操作使用现有 CSRF 与审计机制。

凭据由部署者配置在 API 容器环境中，数据库只保存连接引用及 URL，不保存密钥。例如在私有 Compose 环境文件中配置：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
```

实际外部凭据使用私有环境文件并限制其权限，不提交仓库。Console 选择服务端连接；地址必须与该连接完全匹配。未绑定的供应商允许登记元数据，但禁止发起网络请求。目录发现只对已启用且已绑定的供应商执行固定服务端地址的 GET /models，不跟随重定向、不使用代理、限制响应大小与模型数量，不返回上游错误正文或凭据。模型类型由管理员确认，发现成功不代表推理能力测试通过。

接口前缀 `/api/admin/providers`，支持供应商 CRUD、`/{provider_id}/models` 模型 CRUD、`/{provider_id}/discover` 和 `/{provider_id}/import`。API LLM Worker 当前仍按启动环境读取单一模型配置，应用绑定与按会话路由尚未接入；目录启停不会改变现有 Worker 运行状态。独立模型凭据、推理能力验证、余额及引用统计待实现。OpenAPI TypeScript 类型生成及真实视觉验收仍待完成。

## Console API 级联应用绑定（待验证）

迁移 0013 增加 apps.provider_model_id 和 realtime_sessions.llm_model。当前阶段沿用每个 API LLM Worker 的启动时固定配置，采用部署者声明的独立 API 级联 Head 路由，不修改 Native Worker 传输或注入运行时外部凭据。一个固定实例对应一个 provider slot + 模型 ID；需要多个模型时使用隔离的独立 API 级联部署（端口、Compose 项目、通信地址、GPU 等隔离）。这不是单个 Worker 按会话动态切换模型。部署者必须核实每个 Head 的实际 Worker 模型及凭据与声明一致，当前未实现远程身份/模型版本认证。

在私有 .env.console 中配置，例如：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
OD_CASCADE_API_ROUTES='{"qwen":{"connection_ref":"internal","model_id":"qwen3.5-9b","upstream":"ws://api-head.internal:8090/v1/realtime"}}'
```

API Head 需事先按 cascade_judge_api 启动，Worker 使用匹配的 OMNI_LLM_API_*。Console API 与 Head 之间保持私网连通；不得直接暴露未认证 Head。Console 重建 API 容器使环境生效。管理员在供应商目录绑定 internal 连接并启用对应 LLM，普通已启用用户从 GET /api/me/apps/available-api-models 获得不含 URL/凭据的模型选项。应用创建/更新可传 provider_model_id，缺省兼容原有未绑定草稿；实际连接必须绑定有效 LLM。浏览器/SDK 通过 model=cascade-api 或省略 model 接入，网关只转发原生 Qwen/Qwen3-ASR-1.7B 及公开会话参数。禁止客户端覆盖外部模型、URL、凭据或 Top K/Min P/Repetition Penalty（通用远端协议不支持）。模型/供应商停用、删除、版本修改或应用绑定更新使已有连接在鉴权复核时关闭；不自动回退本地或其他模型。供应商管理员修改已绑定记录后新连接使用修改后的有效绑定。历史记录保存配置声明的模型 ID，不代表独立测量出的模型身份。支持会话默认值、全局并发、MCP 原有权限检查及 Playground；实际多模型、远端 SSE、工具续轮和语音压测仍需实机验收。服务页无路由显示未配置，多实例聚合健康暂显示未知，避免以单个 Head 健康代表全体。OpenAPI 类型生成与单 Worker 按会话选模型仍待开发。

## 共享 API LLM Worker：按应用/会话路由（待验证）

在上一阶段固定实例路由基础上，新增兼容模式，不需要数据库迁移。多个 API 级联模型可以共享同一 Native Head、ASR、Judge、llm-api、Talker 和 Code2Wav。每条会话绑定一个模型，不在正在运行的会话中切换；修改应用绑定后重新连接。Worker 仍通过同一个 Unix Socket 接收请求，每个请求从服务端白名单选定独立的 OpenAI-compatible 配置；不创建新的 GPU stage，不把 API key 或外部 URL 放入用户消息、工具上下文或 Realtime 事件。

部署前生成随机签名密钥（例如 openssl rand -hex 32，保存在私有配置文件中，勿提交或分享）。Console 和 Native Head 使用同一个密钥，Head 不持有 Worker 的供应商密钥。下面的占位值必须替换为真正随机密钥。

Native 私有 .env.unified：
```dotenv
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_LLM_API_ROUTE_SECRET=<same-random-secret>
OMNI_LLM_API_ROUTES='{"qwen9b":{"connection_ref":"internal","base_url":"http://127.0.0.1:8099/v1","model":"qwen3.5-9b","api_key":""},"qwen4b":{"connection_ref":"internal","base_url":"http://127.0.0.1:8099/v1","model":"qwen3.5-4b","api_key":""}}'
```

Console 私有 .env.console：
```dotenv
OD_CASCADE_API_ROUTE_SECRET=<same-random-secret>
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router.internal:8099/v1","api_key":""}}'
OD_CASCADE_API_ROUTES='{"qwen9b":{"connection_ref":"internal","model_id":"qwen3.5-9b","upstream":"ws://api-head.internal:8090/v1/realtime","worker_route":"qwen9b"},"qwen4b":{"connection_ref":"internal","model_id":"qwen3.5-4b","upstream":"ws://api-head.internal:8090/v1/realtime","worker_route":"qwen4b"}}'
```

示例地址需替换为实际各容器可达的地址；Console 与 Worker 对同一供应商的地址和凭据由部署者分别配置，当前不能自动证明两边实际指向同一服务。Head 默认 loopback 监听，必须经受控私网入口或反代连接，禁止公开 Head；跨主机必须使用受信任的加密通道（wss 或私有加密网络）。双方时钟需同步。配置中最多 16 条路由。相同 Head 的多条路由必须均声明 worker_route，且不能重复别名；原有不含 worker_route 的固定实例方式保留。共享模式的 Head 和 Worker 都需要新镜像，统一升级 Console 后端、Head 和 Worker；不能混跑旧版本。修改白名单需重建/重启 Worker，修改签名密钥需同步更新 Console 和 Head。共享模式下直接 WebUI 无签名凭证，不能生成回复，请使用 Console Playground 或应用 SDK；旧固定模式直连保持原样。

管理员启用目录模型后，用户在应用模型配置中选择；Gateway 鉴权后签发短期 HMAC 凭证（60 秒初始验证窗口，私有传输，不是一次性或通道绑定凭证），客户端不能指定内部路由字段，Head 验证并锁定路由描述，原生请求在文本、ASR/Judge 转接及工具续轮中传递同一描述。Worker 校验别名、供应商 slot 和模型 ID 一致才选择配置；缺失、不匹配或无效时失败，不回退到其他模型。签名密钥不是 API key，凭证的常见原生回显由网关过滤。现有应用版本、模型/供应商权限复核和全局并发租约仍生效。已有会话不因目录配置自动切换到新模型；更新运行环境应结束现有连接。真正的 GPU 阶段容量仍由 Native 控制。

新增 Native API transport CPU CI（真实 Unix Socket、并行路由、取消、签名与 Console/Native 互操作、工具续轮）。完整原生 vLLM-Omni runtime、ASR/Judge/Talker 的实机转接、音频并发及工具续轮需要新镜像及实际部署验证，不能仅凭 CPU CI 标为已完成。

## 推理主机实时监控（待验证）

新增独立只读采集器 `scripts/inference-monitor.py`（Python 3.10+ 标准库），不要求重建 Native 模型镜像或修改推理协议，也无需数据库迁移。支持现有分阶段部署 profile：cascade_judge_9b、cascade_judge_api、aura。MiniCPM-o 暂不支持采集。采集器必须部署在推理主机而不是 Console 容器中，读取本机 Docker Unix socket（需要既有 Docker 读取权限，docker 组等同高权限，不能将 socket 交给 Console）与宿主机 nvidia-smi。默认每 15 秒采样，HTTP 请求只读取最新内存快照，不执行命令、不读取日志/容器环境、不提供重启或控制入口。

先本地检查（以 API 级联为例）：

```sh
python3 scripts/inference-monitor.py --profile cascade_judge_api --once
```

准备独立监控密钥，保存在权限 0600 的文件，不打印或提交：

```sh
umask 077
mkdir -p "$HOME/.config/omniduplex"
openssl rand -hex 32 > "$HOME/.config/omniduplex/monitor.token"
python3 scripts/inference-monitor.py --profile cascade_judge_api \
  --token-file "$HOME/.config/omniduplex/monitor.token"
```

默认 127.0.0.1:8187。实际部署使用 systemd 等进程管理器（ExecStart 使用 Python 及脚本绝对路径、固定 profile 和私有 token 文件绝对路径）。跨主机通过受控 HTTPS 反代暴露唯一 GET /v1/monitor/snapshot，限制来源为 Console API 主机并转发 Authorization。默认不监听公网；不要将 Docker socket、采集器或明文 token 暴露给公网。仅受信任加密私网内才可显式设置 allow_http=true。不同主机需时钟同步。

Console 私有 .env.console 中加入与采集器一致的 token：

```dotenv
OD_INFERENCE_MONITORS='{"gpu-node-a":{"service":"cascade-api","profile":"cascade_judge_api","endpoint":"https://monitor.internal/v1/monitor/snapshot","token":"<random-token>"}}'
```

service/profile 对应关系：cascade-local/cascade_judge_9b、cascade-api/cascade_judge_api、aura/aura。可配置最多 8 个独立采集器，不接受重复 endpoint。重建 Console API 容器使配置生效；无配置时保持原有健康检查。采集器必须匹配真实部署（默认项目 omniduplex-stages，可用 --project 指定合法 Compose 项目）。若运行了其他 profile，明确显示不匹配；不把该部署当作目标实例。

仅管理员可 GET /api/admin/inference/runtime，固定部署端点并行读取（3 秒总超时/端点，64 KiB 响应上限，禁用代理与重定向，严格响应校验；不会返回 URL、token、容器环境或命令）。页面每 30 秒刷新，超过 120 秒的采样不显示为实时值。Docker 状态与 GPU 采集状态独立，缺失、退出、无健康检查、认证失败、过期、不匹配均明确区分。容器运行不等于模型加载/原生 membership 就绪，Head 与 Stage 按实际容器及副本显示；阶段计数包含 Head，所有副本 running 才计入，不代表健康。GPU 为主机级物理设备采样（MiB、利用率、温度、功耗），包含其他进程，N/A 显示空，不跨实例累加，也不推断每 Stage 显存。支持多个采集器按实例分别查看。

推理服务列表新增当前 issuer 的有效网关租约数量、过去滚动 24 小时已完成响应的 TTFA 均值/P95（仅有样本时）、已完成或失败响应的失败率（不含取消和未完成，非全量 HTTP/连接失败率）。旧未采集记录不推算，历史清理会影响统计。暂无逐时趋势、GPU 历史、每 Stage 实际加载模型/成员注册、进程级 GPU 归属、日志和远程维护动作。GPU 厂商扩展（昇腾等）待后续。测试使用模拟 Docker/nvidia-smi 数据和真实本地 HTTP 采集端点、PostgreSQL 指标、桌面/移动端回归；真实 GPU、跨主机部署与原生就绪语义仍需实机验证。

## GPU 历史趋势（待验证）

Console API 在 lifespan 启动后台采集，每约 60 秒读取已有 OD_INFERENCE_MONITORS 私有采集器快照，不依赖浏览器打开、OTEL、Prometheus 或额外服务。迁移 0017 新增 gpu_history_samples，按身份域、监控实例配置指纹与 UTC 分钟去重，每主机每分钟最多一份快照，重复/并发写入保留同一分钟较新的实际采样。失败、超时、过期、无设备引用的快照不写入，不使用上次值或补零。传感器 N/A 保留 null。只存有稳定设备引用的物理 GPU 指标（显存总量/占用、利用率、温度、功耗、当时 index/name），不存容器环境、进程信息、凭据或原始硬件 UUID。每个配置实例最多 64 GPU，最多 8 个监控实例；固定 7 天保留，后台每次最多删除 1000 个本身份域过期快照，与会话留存设置独立。多 API worker 可并行探测，写入/清理由 PostgreSQL try-lock 与 UPSERT 去重，不阻塞实时音频链路。

升级时先升级 Console API/UI 及数据库，再在各推理主机更新并重启 scripts/inference-monitor.py（只读采集脚本，不需要重建/重启模型 Stage）。采集器新增 nvidia-smi uuid 查询，对物理 UUID 做 SHA-256 得到 device_ref，避免 GPU index 变化或两张同型号卡混淆。旧采集器仍能在新版 Console 实时展示 GPU，但不能产生稳定设备历史；新采集器的额外字段可能不被旧版严格校验的 Console 接受，因此按上述升级顺序。监控地址/profile/ID 变化会产生新配置指纹；仅 token 轮换不丢历史。若同一地址实际更换物理卡，以设备引用区分，不跨主机或同名卡合并。

默认启用（只有配置采集器才有采样）；可在 .env.console 设置 OD_GPU_HISTORY_ENABLED=false 并重建 API 容器，关闭新采集、保留已有历史到七天自然过期。清理仍运行。未配置、采集不可用、旧脚本、无有效观测均不会产生虚假数据。历史查询不访问采集器。

管理员可在推理服务详情的每个监控实例展开 GPU 历史趋势，即使该实例当前不可达仍可读取 PostgreSQL。支持最近 1/6/24 小时（分钟原始快照）及 7 天（每五分钟最后一条真实样本，不是均值/峰值）；返回设备选项、四类指标、实际采样时间与最新值/样本范围。查询接口 GET /api/admin/inference/gpu-history?monitor_id=host-a&hours=6&device_ref=...，仅当前身份域管理员及部署中已配置的监控实例，选项来自范围内最近存储的 GPU 快照，显式选择曾经存在的设备时仍可查询其历史；没有配置的实例不对外暴露旧数据。图表不跨缺失采样桶或 N/A 连线。即时监控与历史值明确区分。这里是主机级物理 GPU 数据，不代表单 Stage 显存归属或模型就绪状态。实际 L20/A100/H100 与长时间负载/容量需部署验证。


## 推理服务详情新版（已实现，待 CI 与实机视觉验证）

[审核通过的原型](design/console/inference-detail-approved.html)为当前详情设计。/services/{service} 默认运行概览；其下 /performance、/alerts、/operations 分别展示性能资源、告警与运维。页面顶部指标注明当前实例或服务级口径，采集器可切换；部署信息、容器详情与日志按需打开，告警规则使用弹窗。保留原 API、权限、日志读取、排空与运维确认，不把 Docker 运行、Native 可路由或 API 适配器就绪当作实际模型健康。缺失或过期采样不补零。仅需重新构建 Console Web 镜像。
