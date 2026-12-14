# Experimental API LLM pipeline

Run only the native split-stage deployment. Configure `.env.unified` on the server:
```dotenv
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_LLM_API_BASE_URL=http://127.0.0.1:8099/v1
OMNI_LLM_API_KEY=
OMNI_LLM_API_MODEL=qwen3.5-9b
```
Use the exact model ID advertised by the remote router. The root must include
`/v1` if the provider uses that prefix. Do not enter credentials in WebUI.

Build an image that includes `llm-api` and set `OMNI_IMAGE` to that image in
`.env.unified`. Before switching profiles or upgrading the former in-Head API
deployment, stop the profile currently running on the host.

```sh
PUSH=0 sh scripts/unified.sh build
sh scripts/stages.sh cascade_judge_api stop    # For an existing API deployment
sh scripts/stages.sh cascade_judge_api start
sh scripts/stages.sh cascade_judge_api ps
sh scripts/stages.sh cascade_judge_api verify
```

The startup script reports elapsed time for each stage. Head waits for the GPU
workers to attach before serving Realtime requests. Container startup checks
the installed compatibility patches. The build and `verify` run the full
runtime checks.

Stage 2 runs in the CPU-only `llm-api` container, which owns the provider
credentials and streams results to Head over a private Unix socket. Head
routes requests through the native StagePool, forwards sentences to TTS and
handles the tool ledger. It reuses the Judge model configuration as ingress
metadata. The remaining model stages use their normal headless containers.
API requests use standard messages and tools with SSE. Tool follow-up replays
the provider's original tool IDs and available continuation metadata. The
metadata stays in the server-side tool exchange and out of transcripts and TTS.

```sh
sh scripts/stages.sh cascade_judge_api logs llm-api
sh scripts/stages.sh cascade_judge_api restart llm-api
```

Restarting `llm-api` interrupts in-flight API requests. The next request
connects to the restarted worker. Startup and `verify` check the local socket.
Send a text message to verify the provider, then test voice and tool follow-up.
For HTTP 400, the worker logs the status, number of tools and the last message
role. The error can also identify recognized fields such as
`reasoning_content` or `tool_call_id`. A last role of `tool` identifies a
rejected tool follow-up.

Top-k, min-p, repetition penalty and thinking controls are not forwarded in
this portable mode. Usage is provider-reported; token-by-token TPS/TPOT
is unavailable. The input context guard is a byte-based approximation;
the remote service enforces its actual token limit.

Deployment testing confirmed text and voice replies, incremental TTS, and
interruption. Live tool follow-up, multiturn, failure handling, and local-profile
regression still need verification. The current WebUI targets one running
server profile.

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

## Console 托管 API LLM 模型（待验证）

客户端仅使用应用 API Key 连接统一 `/v1/realtime`，可以省略 model 查询参数和 session.model。Gateway 从应用解析 Pipeline、LLM 和会话默认参数；API LLM Worker 按请求向私有 Console 解析接口读取版本固定的配置，调用对应 Provider Adapter。

一次性配置 Console 私有 .env.console（分别生成两个至少 32 字节的独立随机值）：

```dotenv
OD_CASCADE_API_DYNAMIC_UPSTREAM=ws://api-head.internal:8090/v1/realtime
OD_CASCADE_API_ROUTE_SECRET=<route-signing-secret>
OD_API_LLM_RESOLVE_TOKEN=<separate-resolver-token>
OD_PROVIDER_CONNECTIONS='{"deepseek":{"provider":"deepseek","base_url":"https://api.deepseek.com","api_key":"<private-key>","enable_thinking":false},"vllm":{"provider":"vllm","base_url":"http://router.internal:8099/v1","api_key":""}}'
```

Native 私有 .env.unified：

```dotenv
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_LLM_API_ROUTE_SECRET=<route-signing-secret>
OMNI_LLM_API_RESOLVE_URL=http://127.0.0.1:18145/internal/omniduplex/api-llm/resolve
OMNI_LLM_API_RESOLVE_TOKEN=<separate-resolver-token>
```

同宿主机运行 `sh scripts/console.sh start --provider-resolver-host --tag v1 --skip-build`，API 端口仅绑定 127.0.0.1:18145（可用 CONSOLE_PROVIDER_RESOLVER_PORT 修改；后续运维保持同一 flag）。Head 地址须替换为实际受控私网入口。跨主机仅通过受信任的私有 HTTPS 反代暴露精确 POST 解析路径，限制来源为授权 Worker。默认公开 Console Nginx 拒绝 /internal/。Worker 拒绝非 loopback HTTP、重定向和环境代理；resolver token 与 route signing secret 分开，只交给 API Worker。

初次启用需要协调升级 Console API/UI、Native Head 和 llm-api 镜像。此后管理员绑定已批准的连接、添加/导入并启用 LLM，应用模型下拉即可选择；增改模型及应用参数无须逐模型修改 OD_CASCADE_API_ROUTES 或 OMNI_LLM_API_ROUTES，也无须重启 GPU stages 或 Worker。已有静态模型路由优先，不会自动迁移。托管 Head 不可与固定模式 Head 共用端点。

凭据仍由部署者通过 OD_PROVIDER_CONNECTIONS 管理，增加连接或轮换其环境凭据仍需重建 Console API 容器。可显式设置 provider（openai/siliconflow/deepseek/xinference/vllm/qwen/minimax）和可选 enable_thinking；已知官方云 API 根自动选择适配器，其他地址默认 openai。不从展示名称猜测协议。云服务需要 HTTPS 及非空密钥，私有连接地址须与批准 slot 完全匹配。ASR 模型不参与 LLM 路由。

版本身份使用服务端 HMAC 绑定身份域、供应商/模型版本及实际配置。签名描述不含供应商密钥。Worker 每次重新解析，不缓存凭据；停用、删除、变更或解析失败时拒绝，不回退到其他模型。已发生的上游副作用无法撤销；Gateway 原有持续鉴权会关闭失效会话。解析增加一次私网 HTTP 往返（3 秒上限），真实云 API / GPU 联调、连接池及延迟优化待验证。公开 OpenAPI 和数据库迁移无变化。
