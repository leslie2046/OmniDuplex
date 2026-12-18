# 推理服务与统一入口

第 04 页[交互原型](design/console/04-services.html)。以下为目标设计。[控制台网关](../console/backend/README.md)支持本地级联与 AURA 2 的固定上游路由。只读服务列表与详情已实现，待验证。实际 Stage 观测仍待接入。

| 服务 | 对外 model | 目标部署 | 原生上游 model |
| --- | --- | --- | --- |
| 本地级联 | `cascade-local` | `cascade_judge_9b` | `Qwen/Qwen3-ASR-1.7B` |
| API 级联 | `cascade-api` | `cascade_shared` | `Qwen/Qwen3-ASR-1.7B` |
| 端到端 | `minicpm-o` | MiniCPM-o 4.5 | `openbmb/MiniCPM-o-4_5` |
| AURA 2 | `aura` | `aura` 独立 Stage | `aurateam/AURA_2` |

纯本地部署使用 `cascade_judge_9b`；共享部署使用 `cascade_shared`，同一个 Head 服务两类应用，监控沿用 `cascade-local / cascade_judge_9b` 的原生 Stage 标识。API 级联应用可独立绑定本地或 API ASR、本地或 API LLM；本地级联只允许本地模型。Provider 绑定只约束可用模型与授权范围，调度时还需匹配实例能力。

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

详见 [console/backend/README.md](../console/backend/README.md)。

## 模型供应商目录（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

凭据由部署者配置在 API 容器环境中，数据库只保存连接引用及 URL，不保存密钥。例如在私有 Compose 环境文件中配置：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
```

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## Console API 级联应用绑定（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

在私有 .env.console 中配置，例如：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
OD_CASCADE_API_ROUTES='{"qwen":{"connection_ref":"internal","model_id":"qwen3.5-9b","upstream":"ws://api-head.internal:8090/v1/realtime"}}'
```

详见 [console/backend/README.md](../console/backend/README.md)。

## 共享 API LLM Worker：按应用/会话路由（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## 推理主机实时监控（待验证）

详见 [console/backend/README.md](../console/backend/README.md)。

先本地检查（以 API 级联为例）：

```sh
python3 scripts/inference-monitor.py --profile cascade_judge_9b --once
```

准备独立监控密钥，保存在权限 0600 的文件，不打印或提交：

```sh
umask 077
mkdir -p "$HOME/.config/omniduplex"
openssl rand -hex 32 > "$HOME/.config/omniduplex/monitor.token"
python3 scripts/inference-monitor.py --profile cascade_judge_9b \
  --token-file "$HOME/.config/omniduplex/monitor.token"
```

详见 [console/backend/README.md](../console/backend/README.md)。

Console 私有 .env.console 中加入与采集器一致的 token：

```dotenv
OD_INFERENCE_MONITORS='{"gpu-node-a":{"service":"cascade-local","profile":"cascade_judge_9b","endpoint":"https://monitor.internal/v1/monitor/snapshot","token":"<random-token>"}}'
```

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

详见 [console/backend/README.md](../console/backend/README.md)。

## GPU 历史趋势（待验证）

Console API 在 lifespan 启动后台采集，每约 60 秒读取已有 OD_INFERENCE_MONITORS 私有采集器快照，不依赖浏览器打开、OTEL、Prometheus 或额外服务。迁移 0017 新增 gpu_history_samples，按身份域、监控实例配置指纹与 UTC 分钟去重，每主机每分钟最多一份快照，重复/并发写入保留同一分钟较新的实际采样。失败、超时、过期、无设备引用的快照不写入，不使用上次值或补零。传感器 N/A 保留 null。只存有稳定设备引用的物理 GPU 指标（显存总量/占用、利用率、温度、功耗、当时 index/name），不存容器环境、进程信息、凭据或原始硬件 UUID。每个配置实例最多 64 GPU，最多 8 个监控实例；固定 7 天保留，后台每次最多删除 1000 个本身份域过期快照，与会话留存设置独立。多 API worker 可并行探测，写入/清理由 PostgreSQL try-lock 与 UPSERT 去重，不阻塞实时音频链路。

升级时先升级 Console API/UI 及数据库，再在各推理主机更新并重启 scripts/inference-monitor.py（只读采集脚本，不需要重建/重启模型 Stage）。采集器新增 nvidia-smi uuid 查询，对物理 UUID 做 SHA-256 得到 device_ref，避免 GPU index 变化或两张同型号卡混淆。旧采集器仍能在新版 Console 实时展示 GPU，但不能产生稳定设备历史；新采集器的额外字段可能不被旧版严格校验的 Console 接受，因此按上述升级顺序。监控地址/profile/ID 变化会产生新配置指纹；仅 token 轮换不丢历史。若同一地址实际更换物理卡，以设备引用区分，不跨主机或同名卡合并。

默认启用（只有配置采集器才有采样）；可在 .env.console 设置 OD_GPU_HISTORY_ENABLED=false 并重建 API 容器，关闭新采集、保留已有历史到七天自然过期。清理仍运行。未配置、采集不可用、旧脚本、无有效观测均不会产生虚假数据。历史查询不访问采集器。

管理员可在推理服务详情的每个监控实例展开 GPU 历史趋势，即使该实例当前不可达仍可读取 PostgreSQL。支持最近 1/6/24 小时（分钟原始快照）及 7 天（每五分钟最后一条真实样本，不是均值/峰值）；返回设备选项、四类指标、实际采样时间与最新值/样本范围。查询接口 GET /api/admin/inference/gpu-history?monitor_id=host-a&hours=6&device_ref=...，仅当前身份域管理员及部署中已配置的监控实例，选项来自范围内最近存储的 GPU 快照，显式选择曾经存在的设备时仍可查询其历史；没有配置的实例不对外暴露旧数据。图表不跨缺失采样桶或 N/A 连线。即时监控与历史值明确区分。这里是主机级物理 GPU 数据，不代表单 Stage 显存归属或模型就绪状态。实际 L20/A100/H100 与长时间负载/容量需部署验证。

## 推理服务详情新版（已实现，待 CI 与实机视觉验证）

[审核通过的原型](design/console/inference-detail-approved.html)为当前详情设计。/services/{service} 默认运行概览；其下 /performance、/alerts、/operations 分别展示性能资源、告警与运维。页面顶部指标注明当前实例或服务级口径，采集器可切换；部署信息、容器详情与日志按需打开，告警规则使用弹窗。保留原 API、权限、日志读取、排空与运维确认，不把 Docker 运行、Native 可路由或 API 适配器就绪当作实际模型健康。缺失或过期采样不补零。仅需重新构建 Console Web 镜像。
