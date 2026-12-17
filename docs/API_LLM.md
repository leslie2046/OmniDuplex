# Experimental API LLM pipeline

Run only the native split-stage deployment. Configure `.env.pipeline` on the server:
```dotenv
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_LLM_API_BASE_URL=http://127.0.0.1:8099/v1
OMNI_LLM_API_KEY=
OMNI_LLM_API_MODEL=qwen3.5-9b
```
Use the exact model ID advertised by the remote router. The root must include
`/v1` if the provider uses that prefix. Do not enter credentials in WebUI.

Build an image that includes `llm-api` and set `OMNI_IMAGE` to that image in
`.env.pipeline`. Before switching profiles or upgrading the former in-Head API
deployment, stop the profile currently running on the host.

```sh
PUSH=0 sh scripts/pipeline.sh build
sh scripts/pipeline.sh cascade_judge_api stop    # For an existing API deployment
sh scripts/pipeline.sh cascade_judge_api start
sh scripts/pipeline.sh cascade_judge_api ps
sh scripts/pipeline.sh cascade_judge_api verify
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
sh scripts/pipeline.sh cascade_judge_api logs llm-api
sh scripts/pipeline.sh cascade_judge_api restart llm-api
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

## Console 托管 API LLM 模型（待验证）

客户端仅使用应用 API Key 连接统一 `/v1/realtime`，可以省略 model 查询参数和 session.model。Gateway 从应用解析 Pipeline、LLM 和会话默认参数；API LLM Worker 按请求向私有 Console 解析接口读取版本固定的配置，调用对应 Provider Adapter。

一次性配置 Console 私有 .env.console（分别生成两个至少 32 字节的独立随机值）：

```dotenv
OD_CASCADE_API_DYNAMIC_UPSTREAM=ws://api-head.internal:8090/v1/realtime
OD_CASCADE_API_ROUTE_SECRET=<route-signing-secret>
OD_API_LLM_RESOLVE_TOKEN=<separate-resolver-token>
```

Native 私有 .env.pipeline：

```dotenv
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_LLM_API_ROUTE_SECRET=<route-signing-secret>
OMNI_LLM_API_RESOLVE_URL=http://127.0.0.1:18145/internal/omniduplex/api-llm/resolve
OMNI_LLM_API_RESOLVE_TOKEN=<separate-resolver-token>
```

同宿主机在 .env.console 设置 CONSOLE_PROVIDER_RESOLVER_HOST=true，再运行 `sh scripts/console.sh start`，API 端口仅绑定 127.0.0.1:18145（可用 CONSOLE_PROVIDER_RESOLVER_PORT 修改）。Head 地址须替换为实际受控私网入口。跨主机仅通过受信任的私有 HTTPS 反代暴露精确 POST 解析路径，限制来源为授权 Worker。默认公开 Console Nginx 拒绝 /internal/。Worker 拒绝非 loopback HTTP、重定向和环境代理；resolver token 与 route signing secret 分开，只交给 API Worker。

初次启用需要协调升级 Console API/UI、Native Head 和 llm-api 镜像。此后管理员在预置供应商的连接配置中填写地址和 API Key、添加/导入并启用 LLM，应用模型下拉即可选择；增改模型及应用参数无须逐模型修改 OD_CASCADE_API_ROUTES 或 OMNI_LLM_API_ROUTES，也无须重启 GPU stages 或 Worker。已有静态模型路由优先，不会自动迁移。默认仍禁止托管与固定模式共用端点。仅 [双级联部署](DEPLOYMENT.md#cascade_shared) 允许本地级联和托管 API 使用相同地址，静态 API 路由不可混用。

托管供应商固定为 siliconflow/deepseek/xinference/vllm/qwen/minimax，按稳定预置身份选择适配器。云服务只接受官方 HTTPS API 根和非空密钥；自托管地址由管理员配置。API Key 使用 RSA-OAEP + AES-GCM 加密存入 PostgreSQL，私钥存于独立 providerkeys Volume（/srv/console/keys），必须与数据库分别安全备份并配套恢复，勿执行删除该 Volume 的 down -v。密钥轮换不需要重启 Worker；留空保留原密钥，显式清除会使云供应商不可绑定。旧 OD_PROVIDER_CONNECTIONS 仅用于已部署静态路由；已有预置记录重新保存后切换为托管配置，须先配置托管 Head。ASR 模型不参与 LLM 路由。

版本身份使用服务端 HMAC 绑定身份域、供应商/模型版本及实际配置。签名描述不含供应商密钥。Worker 每次重新解析，不缓存凭据；停用、删除、变更或解析失败时拒绝，不回退到其他模型。已发生的上游副作用无法撤销；Gateway 原有持续鉴权会关闭失效会话。解析增加一次私网 HTTP 往返（3 秒上限），真实云 API / GPU 联调、连接池及延迟优化待验证。数据库迁移 0030 保留已有主键并增加固定预置身份和密文字段，公开管理接口仅返回 has_api_key 而非凭据。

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

### API Worker 独立 OTEL 指标及部署诊断（待验证）

启用 `OMNI_OTEL_ENABLED=1` 时，ASR 与 LLM CPU Worker 使用独立 OTLP HTTP/protobuf metrics provider，每 15 秒导出进程准入指标 `omniduplex.api_worker.{limit,active,available,accepted,rejected,released}`；服务名分别为 `omniduplex-asr-api`、`omniduplex-llm-api`，标签仅包含固定 stage。默认关闭；Exporter 初始化故障不阻断推理，退出时尝试有界关闭。指标不包含请求内容、凭据或用户标识，计数重启清零；不等同于端到端推理成功率。通过 `sh scripts/pipeline.sh cascade_judge_api api-status` 查询 LLM 及已启用的 ASR Worker，也可指定 `llm-api` 或 `asr-api`。查询不重启容器；失败返回非零。CPU 回归包含真实 SDK 内存采集、禁用/启用/异常生命周期、容量同步快照；实际 OTLP Collector 联调及 GPU 部署待验证。无 UI、数据库迁移，需重建 Native 镜像。

### API Worker 请求结果与延迟指标（待验证）

独立于容量准入统计，已准入的请求在结束时记录一次 `omniduplex.api_worker.requests`（Counter）和 `omniduplex.api_worker.request_duration`（Histogram，ms），LLM 有可见文本时额外记录 `omniduplex.api_worker.first_text`（Histogram，ms）。固定标签为 stage、outcome；结果分类 success、empty、failed、cancelled、timeout、invalid、too_large。容量拒绝继续使用 rejected 指标，不计入已准入请求分母。耗时从 Worker 准入开始，包含请求体、路由解析及上游调用，LLM 总耗时还包含本地流式响应释放；first_text 是首个可见文本 delta，并非模型首 token、Head TTFT 或 TTFA。工具调用正常终态属于 success，即使无可见文本；ASR 空转录独立分类。上游与路由解析超时使用专门异常类型，保留脱敏错误。默认沿用 OMNI_OTEL_ENABLED，不新增 UI、数据库迁移或公开协议字段。跨进程 Trace、供应商 HTTP 限流细分、真实 Collector 和并发压测仍待验证或开发。

### API Worker 分阶段延迟与上游故障分类（待验证）

在请求结果指标中补充固定 outcome：rate_limited（上游 HTTP 429）、network_error（HTTP 连接或读写网络故障）、protocol_error（畸形响应、协议错误或不完整生成）。OpenAI-compatible、MiniMax、ASR 共享分类口径；路由解析错误仍沿用原有分类。ASR 上游错误继续通过内部 502 传递，不把供应商响应正文暴露给 Head；不自动重试或回退。

新增 Histogram `omniduplex.api_worker.phase_duration`（ms），固定标签 stage、outcome、phase。ASR 采集 request_parse、audio_encode、route_resolve、provider_total；LLM 采集 request_parse、route_resolve、provider_total，并在确有可见文本时补充 provider_first_text 与 provider_after_first_text。失败和取消时记录已进入阶段的实际持续时间；未进入阶段不产生样本。provider_total 包含本地流迭代与响应背压，不等于供应商 GPU 执行耗时，两个 first_text 指标也分别以 Worker 准入和 Provider 调用为起点。分阶段和总耗时属于不同统计口径，不直接将所有 Histogram 相加。新增确定性时钟、真实 SDK 内存采集、HTTP 模拟及 Worker 回归覆盖。CI 和真实 Collector/GPU 环境待验证，无 UI 或数据库迁移。

### Native API Head / Worker RPC 跨进程 Trace（待验证）

沿用 `OMNI_OTEL_ENABLED=1`、`OMNI_OTEL_SAMPLE_RATIO` 和 OTLP HTTP/protobuf 配置。Head 复用既有 tracer，在 ASR / LLM 私有 RPC 建立 CLIENT Span `omniduplex.api_rpc.asr` / `omniduplex.api_rpc.llm`，仅通过 Unix Socket HTTP header 传递合法的 W3C v00 traceparent。Worker 独立批量导出 SERVER Span `omniduplex.api_worker.asr` / `omniduplex.api_worker.llm`，服务名保持 omniduplex-asr-api、omniduplex-llm-api；合法父上下文继承采样，缺失或非法/重复 header 作为独立根 Span，不转发 baggage、tracestate 或供应商请求内容。请求结果、首可见文本及已测量阶段耗时作为固定属性，满载请求保留独立 capacity_exhausted Worker Span，不改变已准入请求指标分母。追踪初始化故障不影响推理或独立指标采集，默认关闭，队列有界。Head 的 RPC Span 与对应 Worker Span 共享 trace ID；现有 Head 请求结束时重建的 omniduplex.request Trace 仍独立，不宣称已贯通整条语音轮次、GPU Stage 或供应商内部 Trace。Head 侧仍采用现有错误传递口径，细分上游结果以 Worker Span 为准。新增真实 SDK 内存采集、ASGI 传输、取消清理及采样验证；实际 UDS/Collector/GPU 环境验收待完成。无 UI 或数据库迁移，需重建 Native 镜像。

### API 级联的整段语音识别

仅适用于独立的 `cascade_judge_api`。使用现有托管 LLM 路由，先配置专用 Head、路由签名密钥与 LLM Resolver。当前版本两端分别读取部署配置，请按同一行配置。

| .env.pipeline 中 OMNI_ASR_API_ENABLED | .env.console 中 OD_API_ASR_ENABLED | ASR 容器 | 应用选择 |
|---|---|---|---|
| local 或 0（默认） | false | asr | 本地 |
| hybrid 或 1 | true | asr、asr-api | 本地或托管模型 |
| api | api | asr-api | 必须绑定托管模型 |

Pipeline 使用不加引号的单行值。实例或 shell 中的显式值优先。保留原有级联配置（包括 OMNI_EXPERIMENTAL_CASCADE=1）。远端模式需设置 OMNI_ASR_API_RESOLVE_URL 指向推理主机可访问的 Console 私有 /internal/omniduplex/api-asr/resolve，OMNI_ASR_API_RESOLVE_TOKEN 与 OD_API_ASR_RESOLVE_TOKEN 一致，使用独立的 32–256 位 URL 安全随机串。供应商地址、密钥、模型由 Console 管理。

建议先用 hybrid，在「我的应用 → 模型配置」选择 API 级联、托管 LLM 和语音识别模型，保存会断开该应用现有连接。确认全部 API 级联应用已绑定 ASR 后再切到 api。旧界面仍显示本地选项，纯 API 下保存该选项会收到 422，未绑定的旧应用无法建立连接。切换部署模式前先排空会话，使用原配置 stop，再更新两端配置并重建相关容器。仅切换已绑定的远端模型无需重启流水线。

```sh
sh scripts/pipeline.sh cascade_judge_api start
sh scripts/pipeline.sh cascade_judge_api ps
sh scripts/pipeline.sh cascade_judge_api verify
sh scripts/pipeline.sh cascade_judge_api api-status asr-api
```

纯 API 模式保留 Stage 0 的模型配置和处理器元数据，离线部署仍需缓存相关文件。Head 不等待本地 ASR GPU 副本。会话提交时通过 Unix Socket 将整段语音交给 asr-api，单段最多 30 秒，Worker 发送 WAV 到供应商的 /audio/transcriptions，成功后直接调度 Stage 1。失败不自动切换供应商。监控中 Stage 0 的 local 表示 Head 内部适配器，远端可用性应另查 Worker 和实际转录结果。

上线验收时确认 ps 中没有 asr 容器，检查 GPU 进程和实际显存。分别用两个应用绑定不同模型，交替提交多轮录音，核对供应商请求、ASR 耗时、Judge 判定、listen_only 与打断后的过期结果。排空后单独 restart asr-api，确认 Head、Judge、Talker 和 Code2Wav 容器未重建，再次提交语音。
