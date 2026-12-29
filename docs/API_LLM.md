# 级联应用的 ASR 和 LLM 选择

| 部署命令参数 | APP | ASR | LLM |
| --- | --- | --- | --- |
| cascade_judge_9b | cascade | 本地 | 本地 |
| cascade | cascade | 本地或托管 ASR | 本地或托管 LLM |

`cascade` 在同一个 Head 上运行本地 ASR、LLM、TTS Stage 和三个 API Worker。请预留本地模型显存。按下文「Console 托管 API LLM 模型」配置签名密钥及三个独立的解析令牌。升级前先排空会话并停止旧部署。

应用通过 Console 模型目录选择本地 LLM 或托管模型。`asr_model_id` 留空走本地，指定托管 ASR 时使用实际模型声明的流式或非流式模式，Head 独立决定轮次边界。直接连接 Head 且无路由签名时使用本地模型，托管模型须经 Console Gateway。

Build an image that includes `llm-api` and set `OMNI_IMAGE` to that image in
`.env.pipeline`. Before switching profiles or upgrading the former in-Head API
deployment, drain both application entry points and stop the profile currently running on the host using its original checkout/configuration. Do not use the new shared profile to stop a retired deployment.

```sh
PUSH=0 sh scripts/pipeline.sh build
sh scripts/pipeline.sh cascade start
sh scripts/pipeline.sh cascade ps
sh scripts/pipeline.sh cascade verify
```

The startup script reports elapsed time for each stage. Head waits for the GPU
workers to attach before serving Realtime requests. Container startup checks
the installed compatibility patches. The build and `verify` run the full
runtime checks.

Stage 2 routes signed LLM requests to the CPU-only llm-api worker and
uses the native GPU LLM for local sessions. API workers communicate with
Head over private Unix sockets.
API requests use standard messages and tools with SSE. Tool follow-up replays
the provider's original tool IDs and available continuation metadata. The
metadata stays in the server-side tool exchange and out of transcripts and TTS.

```sh
sh scripts/pipeline.sh cascade logs llm-api
sh scripts/pipeline.sh cascade restart llm-api
```

Restarting `llm-api` interrupts in-flight API requests. The next request
connects to the restarted worker. Startup and `verify` check the local socket.
Send a text message to verify the provider, then test voice and tool follow-up.
For HTTP 400, the worker logs the status, number of tools and the last message
role. The error can also identify recognized fields such as
`reasoning_content` or `tool_call_id`. A last role of `tool` identifies a
rejected tool follow-up.

Top-k, min-p and repetition penalty are omitted from portable API requests.
Configure application thinking overrides in the model parameter dialog for explicitly declared adapters/models.
Usage is provider-reported. Token-by-token TPS/TPOT
is unavailable. The input context guard is a byte-based approximation;
the remote service enforces its actual token limit.

Deployment testing confirmed text and voice replies, incremental TTS, and
interruption. Live tool follow-up, multiturn, failure handling, and local-profile
regression still need verification. The current WebUI targets one running
server profile.

## 旧静态路由迁移

API LLM 统一从 Console 解析供应商和模型配置。旧静态路由、默认模型、供应商地址、API Key 和 thinking 环境配置已停用。从 `.env.console` 和 `.env.pipeline` 移除这些设置，按下节配置共享签名密钥和解析令牌。

先备份旧部署配置并排空会话。旧供应商仍对应 Console 预置项时，在供应商页面填写地址及所需 API Key，然后重新保存。此操作保留供应商、模型和应用的原有绑定 ID。旧供应商无法匹配预置项时，在支持的预置供应商下登记模型，再到应用设置重新绑定。若监控仍关联已退役的 Head，将其网关地址更新为启用的 Head。验证应用的文本、语音及工具调用后恢复接入。

## Console 托管 API LLM 模型（待验证）

客户端仅使用应用 API Key 连接统一 `/v1/realtime`，可以省略 model 查询参数和 session.model。Gateway 从应用解析 Pipeline、LLM 和会话默认参数；API LLM Worker 按请求向私有 Console 解析接口读取版本固定的配置，调用对应 Provider Adapter。

一次性配置 Console 的 `.env.console`。签名密钥和三个 Worker 的解析令牌分别生成独立随机值。配置托管级联 Head 后，Console 会提供 API ASR、LLM 和 TTS 模型绑定。

```dotenv
OD_SHARED_CASCADE=true
OD_CASCADE_UPSTREAM=ws://api-head.internal:8090/v1/realtime
OD_CASCADE_MANAGED_UPSTREAM=ws://api-head.internal:8090/v1/realtime
OD_CASCADE_ROUTE_SECRET=<route-signing-secret>
OD_API_LLM_RESOLVE_TOKEN=<separate-resolver-token>
OD_API_ASR_RESOLVE_TOKEN=<asr-resolver-token>
OD_API_TTS_RESOLVE_TOKEN=<tts-resolver-token>
```

Native 私有 .env.pipeline：

```dotenv
OMNI_LLM_API_ROUTE_SECRET=<route-signing-secret>
OMNI_LLM_API_RESOLVE_URL=http://127.0.0.1:18145/internal/omniduplex/api-llm/resolve
OMNI_LLM_API_RESOLVE_TOKEN=<separate-resolver-token>
OMNI_ASR_API_RESOLVE_URL=http://127.0.0.1:18145/internal/omniduplex/api-asr/resolve
OMNI_ASR_API_RESOLVE_TOKEN=<asr-resolver-token>
OMNI_TTS_API_RESOLVE_URL=http://127.0.0.1:18145/internal/omniduplex/api-tts/resolve
OMNI_TTS_API_RESOLVE_TOKEN=<tts-resolver-token>
```

同宿主机在 .env.console 设置 CONSOLE_PROVIDER_RESOLVER_HOST=true，再运行 `sh scripts/console.sh start`，API 端口仅绑定 127.0.0.1:18145（可用 CONSOLE_PROVIDER_RESOLVER_PORT 修改）。Head 地址须替换为实际受控私网入口。跨主机仅通过受信任的私有 HTTPS 反代暴露精确 POST 解析路径，限制来源为授权 Worker。默认公开 Console Nginx 拒绝 /internal/。Worker 拒绝非 loopback HTTP、重定向和环境代理；resolver token 与 route signing secret 分开，只交给 API Worker。

初次启用需要协调升级 Console 和 Native 服务。管理员在预置供应商的连接配置中填写地址和 API Key，添加或导入并启用 LLM，随后在应用设置选择模型。模型和应用参数的变更由 Worker 在后续请求中解析。启用共享全级联时，本地与托管级联使用同一个 Head 地址。[共享全级联部署](DEPLOYMENT.md#cascade_shared)

应用的 LLM 选项和显示名称由 `GET /api/me/apps/available-api-models` 提供。共享 Head 只返回一个本地选项，保存为 `provider_model_id: null`，已有 `local-llm` 绑定仍能识别。使用两个独立 Head 时，服务端默认路由和托管 Head 的本地模型分别列出，绑定 API ASR 或 TTS 的应用使用托管 Head。目录为空、读取失败或绑定已失效时，控制台展示对应状态。升级此目录需要同时更新 Console API 和 Web。

托管供应商固定为 siliconflow/deepseek/xinference/vllm/qwen/minimax，按稳定预置身份选择适配器。云服务只接受官方 HTTPS API 根和非空密钥；自托管地址由管理员配置。API Key 使用 RSA-OAEP + AES-GCM 加密存入 PostgreSQL，私钥存于独立 providerkeys Volume（/srv/console/keys），必须与数据库分别安全备份并配套恢复，勿执行删除该 Volume 的 down -v。密钥轮换不需要重启 Worker；留空保留原密钥，显式清除会使云供应商不可绑定。

版本身份使用服务端 HMAC 绑定身份域、供应商/模型版本及实际配置。签名描述不含供应商密钥。Worker 每轮仍向 Console 权威校验版本/权限；配置/凭据缓存为进程内有界短租约（默认600秒，见 OMNI_API_RESOLVER_CACHE_TTL_S），命中不重复解密或传回完整凭据。停用、删除、变更或解析失败时拒绝，不回退到其他模型。已发生的上游副作用无法撤销；Gateway 原有持续鉴权会关闭失效会话。解析增加一次私网 HTTP 往返（3 秒上限），真实云 API / GPU 延迟及并发优化效果按实际部署测试。数据库迁移 0030 保留已有主键并增加固定预置身份和密文字段，公开管理接口仅返回 has_api_key 而非凭据。

## API Worker 运行约束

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

### API Worker 内部准入计数与部署诊断

ASR 与 LLM CPU Worker 保留进程级准入计数 limit、active、available、accepted、rejected、released、saturated；重启时清零。通过 `sh scripts/pipeline.sh cascade api-status` 查询已启用的 Worker，也可指定 llm-api 或 asr-api；查询不重启容器。查询不重启容器；失败返回非零。Worker 私有 /status 与准入逻辑不依赖 OTEL，不等同于端到端推理成功率。外部 OTEL metrics 导出已移除，不再定时导出进程容量直方图或计数；Console 当前不是全量 Worker 进程指标时序库。

### API Worker 请求局部观测与安全日志

保留请求准入后的单调时钟、可见文本起点与已进入阶段的局部观测：ASR（request_parse、audio_encode、route_resolve、provider_total）和 LLM（request_parse、route_resolve、provider_total，确有可见文本时 provider_first_text / provider_after_first_text）。失败、取消只记录已进入的阶段，不补造样本；阶段数据不新增数据库或外部指标导出。provider_total 包括本地流迭代与响应背压，不等同供应商 GPU 时间。固定结果分类 success、empty、failed、cancelled、timeout、invalid、too_large、rate_limited（上游429）、network_error（连接/读写故障）、protocol_error（畸形响应/不完整生成）不变，容量拒绝不计入已准入请求。工具调用正常终态属于 success，即便无可见文本；ASR 空转录单独分类，first_text 并非模型首 token、Head TTFT 或 TTFA。上游和路由解析超时仍用固定脱敏异常，未自动重试或回退。启用 OMNI_OTEL_ENABLED 时，只输出原有白名单 request.finished（结果、总耗时）及 worker.capacity_rejected 等运行日志，详见 [OTEL Logs](OPENTELEMETRY.md)。

Head 的 ASR/LLM 私有 Unix Socket 仍按现有 JSON/NDJSON 协议调用 Worker，移除外部 OTEL CLIENT/SERVER Span 及 traceparent 注入/解析，不改变真实响应或取消边界。原生 StageTiming、独立 request trace 元数据、API ASR 尝试事件及 Console Trace/Token/延迟统计保持原样。平台并不完整拥有过去的跨进程 RPC Span 或 Worker 级细分时序；如需补充，另行设计。无需新增 UI、数据库迁移或环境变量。

### 模型参数声明与实际发送

Console 选定模型的 YAML 参数规则（含版本别名、供应商已声明回退及思考模式）用于保存应用配置和 Gateway 显式请求校验。不支持或越界的明确用户参数被拒绝，不静默删除。Native Worker 使用同一打包目录构建模型规则并与实际 API 适配器 wire key 交集验证；无法区分来源的未声明或越界 Stage 隐式默认值不发送，合法值原样保留。供应商必需的协议字段仍按已验证规则补齐。此机制不改变现有上下文预算、协议端点或凭据。新增规则须验证同时得到 Console 和真实 Worker 支持，而非仅添加名称。


<a id="provider-connection-lifecycle"></a>

## 新 API LLM Provider / Model 接入规则：缓存、流式生成与连接生命周期（强制）

新增 LLM Provider/Model 必须遵守 [ASR／LLM／TTS 通用性能、缓存与连接生命周期规则](API_PROVIDER.md#provider-connection-lifecycle)，每个模型/实际接口都填写[接入清单](API_PROVIDER.md#provider-acceptance-checklist)。凡协议支持且安全可实现，以下三项必须落实；确实不可实现或未获协议证据时按通用规则记录例外、替代与验证，不得省略。

1. **凭据/配置缓存。** 使用当前 API Worker 的进程内有界版本化 Resolver cache（已有 `OMNI_API_RESOLVER_CACHE_TTL_S` 默认600秒、0禁用、允许0–3600），每个真实任务仍需权威校验授权与版本；命中不重复完整解析、解密或传输凭据。使用现有失效机制，不缓存秘密到磁盘、不绕过失效检查。
2. **同会话跨轮 transport 复用。** 现有主流 OpenAI-compatible / MiniMax SSE 是 HTTP请求级有状态生成，使用下节 Worker 生命周期 HTTP/1.1 Client pool 的安全作用域，不复用上一次生成、SSE流、工具任务ID或用户请求内容。每请求独立headers、授权、输入和输出；供应商支持 keepalive 时必须使用有界安全连接池，完整成功 body/明确终态后按协议回收；断流/超时/取消不能污染下一请求，未经确证不自动重试。不得为复用未经协议与安全证据擅自开启HTTP2，或引入代理、重定向和cookie共享；条件不适用时按需新建并记录证据。若未来接入复用状态的WS模型，须增加同会话任务终态/独占借用、路由和版本隔离测试。
3. **预连接。** 对真实支持连接级握手/ready且不发送推理文本的未来 LLM WS/Realtime 模型，必须复用现有授权会话异步预连原则并支持关闭；不得阻塞 session ready 或提前执行工具/请求。当前 HTTP SSE LLM 仅使用真实请求建立的 TCP/TLS keepalive，不主动发送 HEAD/GET/OPTIONS/空 POST/占位推理作“预连接”，不虚构已预连。只有官方有独立不会触发推理或副作用的受控 transport 初始化路径且安全证据明确时才可考虑。

### LLM 额外性能与正确性要求

- 优先使用模型真实支持的增量生成协议（SSE 等）；按收到首个有效可见文本立即交付，不等整个答案或人为囤积全部 delta。区分文本、reasoning、空帧、工具调用及终态，不将隐藏思考/控制事件、空 delta 当用户回复或首 token。正确保存工具续推的原生 tool IDs/必要私有 metadata，避免重复执行工具；按实际协议识别取消、错误及正常终态，迟到输出不得串入下一轮。非流式模型必须明确其限制，不能伪造首字性能。
- 非阻塞 HTTP/WS I/O，有界 SSE/body、队列及背压，按官方连接/读取/生成/终态截止，前台不等无关的慢清理；核对上下文/工具参数及输出限额，避免重复复制长提示词、重复编码/解析、无意义增量包。不为性能擅自截断有效用户输入、减小业务上下文或改变思考/工具策略。传输版本、压缩、合并等仅按真实协议/权限/实测评估并声明，不能无条件开启。
- 性能计量区分授权/Resolver、pool checkout、TCP/TLS/request_sent、响应 headers、首有效 SSE/可见文本、终态/取消与总耗时；可观测 token usage 与字符数/推测token、首可见文本与实际模型首 token/TTFT 分开，不将 provider/network 等待全部归为平台内部耗时。覆盖普通文本、语音级联、纯工具及工具续推、断流/429/取消、实际连接复用和失效后的新请求。按通用规则记录固定输入、实际C1/C5/C10（预算与容量允许）、cache/connection状态、成功/失败/缺测和独立 Provider 真实验证结果。

### 外部 LLM HTTP 连接复用和分段耗时

LLM Worker 在实际授权任务中复用 HTTP/1.1 Client（OpenAI-compatible、MiniMax Anthropic SSE）。不是凭据缓存，不改变每个实际任务的 Resolver 权威校验，也没有主动预连、空请求或自动重试。签名 route 包含 issuer/provider/model 及版本，更精确地按该 route 和实际 endpoint/provider/model/凭据摘要隔离连接池，单次请求仍新建 auth headers；禁止 cookies、环境代理、重定向，不启用额外 HTTP2。每 Worker 最多8个保留作用域，每作用域空闲连接最多 min(16, Worker capacity)，connect 上限为 Worker capacity，实际请求仍受全 Worker Admission 约束；所有作用域忙时回退原按请求建立连接，不增加队列。HTTPX keepalive 30秒、整个闲置作用域定期回收，作用域最长300秒（正在生成的退役作用域保留至其有限在途任务完成，数量受 Worker 准入上限约束），Worker 停止释放。新版本/同模型新配置或旧 route 真实校验失败后淘汰相应旧作用域；未完成的旧 Resolver 结果不能重填；不改变已授权正在生成的任务及其原取消机制。没有后台主动查权或远程立即撤销 TCP 的承诺，未再次使用的闲置连接由定期回收限制。完整成功的 HTTP body 才可安全复用 socket；明确终态后最多25ms 尝试消费 EOF，失败/被取消/过长尾包关闭响应、不重播；不等待无限尾包。实际服务是否支持 keepalive 取决于供应商。

每个真实请求一条 `API LLM timing` JSON，Head、Worker 用私有 UDS 请求头携带的随机 request_ref 关联（不传上游，非客户端/会话 ID，无授权意义）。Head offsets 从 Native adapter add_request_async 开始：head_dispatch/task_start/rpc_start/request_sent/headers/first_text/terminal/rpc_end，以及 first_output/terminal_enqueued 与 first_output/terminal_dequeued（仅 Native API Stage 队列，非 Gateway 发包、也非 SharedClient 下游消费）。Head total 以实际 Stage 队列终态消费、错误或取消为结束；取消未启动时 task_start 等缺失，终态消费先于 RPC 清理时 rpc_end 缺失。Head 固定字段一条 stdout（不依赖 VLLM 模块 INFO 级别），Worker 仍沿用 uvicorn.error；Worker offsets 从准入开始：request_parse_end、resolver_start/end、pool_start/end（作用域 checkout）、http_start、TCP/TLS start/end、http_headers_send_start/request_sent/http_headers、first_sse/first_text、provider_terminal/drain_end/total。每个进程各自单调时钟；不能跨时钟直接相减。未观察字段 null、HTTP body send 有真实 trace 且未发生 TCP connect 才标 reused=true，未观察则 null；不能把 pool checkout 当 httpcore 内部等待或把 HTTP headers 到首文本全算纯推理。现有 `API resolver timing` 同 request_ref 可关联权威验证、缓存命中等。无新增环境变量、数据库或 UI 变化。


### 应用级深度思考参数

模型 YAML 以 `model_properties.app_thinking: {mode: toggle|fixed, adapter: <provider preset>}` 与 `scope: thinking` 明确声明能力，当前允许 `enable_thinking`（boolean）、`reasoning_effort`（enum）、`thinking_budget`（int，模型声明范围和步长）。固定模式不能关闭。参数未声明不显示，未设置不改变旧请求；显式关闭必须原样下发。依赖思考开启的参数仅在实际生效模式开启时允许。对 DeepSeek 思考模式，原采样限制及缺乏推理历史时禁止 tools 的防护不变。

选中的 API 路由在 Gateway 鉴权后将应用参数放入独立签名 claim，Head 校验并在同一会话固定，Worker 每次都以实际已解析模型重新校验，在仅该请求的配置副本上合并，禁止修改共享 Resolver 缓存。未配置或清除后保留现有 DeepSeek/Qwen/SiliconFlow/MiniMax wire 默认；实际思考输出不进入可见回答/TTS。仅支持明确声明并实现 wire 适配的模型；本地 Native prompt 当前禁用思考，尚未有安全的 reasoning-aware streaming/tool parser 验证，因此不开放本地思考覆盖。通用 vLLM/Xinference 和未确认能力的自定义模型不宣称支持。真实供应商请求仍由负责人实机验证。

接口参考：[DeepSeek thinking](https://api-docs.deepseek.com/guides/thinking_mode/)、[Qwen OpenAI-compatible](https://help.aliyun.com/en/model-studio/qwen-api-via-openai-chat-completions)、[SiliconFlow reasoning](https://docs.siliconflow.cn/docs/userguide/capabilities/reasoning)、[MiniMax text generation](https://platform.minimax.io/docs/guides/text-generation)。

### 独立公开思考摘要展示

思考参数的支持与可展示思考摘要是两项独立能力。只有模型 YAML 明确声明，并且实际官方端点/适配器与供应商文档确认为面向调用者展示的字段，才可选择性转发；目前候选字段为 DeepSeek、阿里云千问与硅基流动官方文档的独立 `reasoning_content` 用户展示字段。参见 [DeepSeek 对话示例](https://api-docs.deepseek.com/guides/build_a_chatbot/)、[千问深度思考](https://www.alibabacloud.com/help/en/model-studio/deep-thinking)、[硅基流动流式调用](https://docs.siliconflow.cn/docs/userguide/capabilities/stream-mode)。未明确支持、代理端点、普通回答中的 `<think>`、签名块和 redacted/encrypted 块，一律不推断、不转发；MiniMax 工具续推所需的私有签名内容仍仅按原协议内部保留。

公开摘要通过独立 Realtime 事件按授权订阅交付（[OD-v2 线协议](REALTIME_WIRE.md)），仅当前响应临时展示，不合成语音、不记入普通会话记录、调试事件导出或日志、不参与下一轮普通上下文，也不计入 TTFT 首个有效回答文本。思考时长仅为本平台观察到的公开摘要流持续时间，不等同于供应商内部计算时长。仅设置已开启不能证明供应商实际产生可见思考摘要；无内容时不得生成占位的假思考，不额外发起模型调用。

新增适配器须以官方协议及真实字段为依据，离线覆盖公开摘要与普通文本交错、空增量、终态/取消、跨响应隔离、大小限制、无订阅以及私有块和代理端点不得外泄，真实供应商展示由负责人授权实测。
