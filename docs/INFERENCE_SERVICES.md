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

迁移 0005 新增 `model_providers` 和 `provider_models`，升级前备份 PostgreSQL。降级至 0004 会删除目录，不影响原有应用、密钥、会话。管理员按当前 OIDC issuer 管理供应商与 LLM/ASR 模型，支持增删改查、启停、版本检查、搜索、分页、目录发现与批量导入。写操作使用现有 CSRF 与审计机制。

凭据由部署者配置在 API 容器环境中，数据库只保存连接引用及 URL，不保存密钥。例如在私有 Compose 环境文件中配置：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
```

实际外部凭据使用私有环境文件并限制其权限，不提交仓库。Console 选择服务端连接；地址必须与该连接完全匹配。未绑定的供应商允许登记元数据，但禁止发起网络请求。目录发现只对已启用且已绑定的供应商执行固定服务端地址的 GET /models，不跟随重定向、不使用代理、限制响应大小与模型数量，不返回上游错误正文或凭据。模型类型由管理员确认，发现成功不代表推理能力测试通过。

接口前缀 `/api/admin/providers`，支持供应商 CRUD、`/{provider_id}/models` 模型 CRUD、`/{provider_id}/discover` 和 `/{provider_id}/import`。API LLM Worker 当前仍按启动环境读取单一模型配置，应用绑定与按会话路由尚未接入；目录启停不会改变现有 Worker 运行状态。独立模型凭据、推理能力验证、余额及引用统计待实现。OpenAPI TypeScript 类型生成及真实视觉验收仍待完成。
