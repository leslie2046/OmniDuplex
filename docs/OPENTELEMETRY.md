# OmniDuplex OpenTelemetry Logs

OmniDuplex 的外部 OpenTelemetry 出口仅采集 **Logs**。项目不初始化或导出 OTEL Trace、Metrics，不再通过 Head/ASR/LLM Worker 私有 RPC 注入或处理 OTEL traceparent，也不会向 Collector 的 /v1/traces 或 /v1/metrics 发送项目遥测。

Console 的会话、响应性能、Token、MCP 调用、客户端首播和原生 StageTiming/request trace 元数据依然由自身 PostgreSQL 保存和查询，与 OTEL 开关及 Collector 完全独立。禁用日志不影响平台自己的 Trace；保留 Node Agent 资源采集、API Worker 内部准入计数及请求局部观测。Worker 进程级 limit/active/available/accepted/rejected/released 仍可通过私有 /status 或 [api-status](API_LLM.md) 查询；不再导出独立外部进程时序、跨进程 RPC Span 或阶段直方图，不能声称当前 Console 已完整覆盖这些信号。

## 启用与升级

部署配置使用 .env.pipeline（默认不采集外部日志）；如接收端需要鉴权，另外配置下面的可选标准 OTLP Headers。日志内容采集另设显式开关：

```dotenv
OMNI_OTEL_ENABLED=1
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
# 默认为 0：运维事件、错误信息及结果类型/音频大小等元数据仍采集；可见结果文本不采集。
OMNI_OTEL_CONTENT_LOGS_ENABLED=0
```

`OMNI_OTEL_ENABLED` 仅控制 Logs，仍使用 OTLP HTTP/protobuf（固定协议）。日志请求在基础地址追加 /v1/logs，带路径的地址如 https://collector.example/otlp 对应 /otlp/v1/logs。Stages 宿主机网络可使用 http://127.0.0.1:4318；Unified bridge 网络使用 http://host.docker.internal:4318，Collector 须配置相应可信监听地址。HTTPS 校验 CA，定制部署可继承已有标准 OTEL_EXPORTER_OTLP_CERTIFICATE。

**可选 Collector 鉴权：** 标准 `OTEL_EXPORTER_OTLP_HEADERS` 仅作用于 Logs，也可指定 `OTEL_EXPORTER_OTLP_LOGS_HEADERS`：

```dotenv
# 保持通用变量为空，仅为 Logs 配置接收端要求的凭据（二选一）
OTEL_EXPORTER_OTLP_HEADERS=
OTEL_EXPORTER_OTLP_LOGS_HEADERS=Authorization=Bearer%20YOUR_COLLECTOR_TOKEN
```

也可在 `OTEL_EXPORTER_OTLP_HEADERS` 中设置同样的 header，若 Logs-specific 非空则整组覆盖通用变量，不合并。两者默认均为空。若升级前仍保留旧通用变量，要先确认它只用于当前 Collector、值确实应重新启用；不用鉴权时显式清空两项。具体格式及网络约束见下方接收配置。

**可选结果文本采集：** `OMNI_OTEL_CONTENT_LOGS_ENABLED=1` 仅在 `OMNI_OTEL_ENABLED=1` 且目标是经证书校验的 HTTPS 或本机回环 HTTP 时开启。它可能采集用户的 ASR 可见转写、LLM 可见输出（含部分中间结果），属于敏感业务信息；启用前由运维方确认租户、用户数据授权、保留期限、访问权限和删除机制。默认仍关闭，关闭后新日志不再有可见结果文本，但不会删除此前已存入 Loki/JSONL 的内容。建议使用独立受保护的日志租户。Collector 与 Loki 之间也应使用可信私网/受保护传输；切忌公网开放匿名接收、查询或向不受信方展示整段对话。该开关不采集音频或 Base64，不能用于合规审计或完整会话归档。

**不支持的旧项目环境变量：** OMNI_OTEL_SERVICE_NAME、OMNI_OTEL_SAMPLE_RATIO、OMNI_OTEL_INCLUDE_REQUEST_ID；这些旧配置不再传入 Native 容器。日志服务名仍为固定组件名；原 Trace 采样、原始请求 ID 和服务名自定义不再适用。synthetic request_ref 仅用于对应运维链路关联，不恢复原始 ID。其他进程的 OTel 配置不由 OmniDuplex 管理。

使用现有 Native 构建流程构建新镜像，按实例维护/排空后协调重建对应 Head、GPU Stage 和 API Worker（共用该镜像）。旧镜像仍可能导出旧 Trace/Metrics，升级前核查依赖这些指标的 Grafana/Prometheus/Tempo 告警；外部历史数据不删除、不迁入 Console。外部 Logs 配置本身不需要数据库迁移或更新 Console API/Web。

## 安全日志范围

覆盖 Cascade/AURA Head、ASR/Judge/LLM/Talker/Code2Wav 原生 GPU Stage（AURA 无独立 Judge），以及已启用的 ASR、LLM、TTS API Worker。不接 Console/WebUI/Node Agent/第三方 stdout、stderr，也不采集 GPU Stage 的通用日志；现有 Node Agent Docker 尾读不变。

- 发送固定生命周期（启动入口、开始退出）、请求结束、Worker 满载，以及 Provider 请求、连接、返回结果及错误事件和 Native Stage/Head 已观测到的错误。正文始终是固定事件描述；细节在白名单结构化字段中。Provider 请求开始/结束是实际 HTTP 或 WebSocket 合成/识别/生成请求的生命周期，不代表每次都新建 TCP/WebSocket。适配器只有实际观测到 WebSocket 打开、复用、关闭或失败时才记相应连接事件。
- `provider.error` / `provider.connection.failed` 提供实际供应商、模型、协议、阶段、HTTP 状态（仅收到时）、供应商错误码、错误类型及有界脱敏信息（仅已有且可安全公开时）。缺字段不是成功或失败的推断。GPU Stage 记录启动、同容器重启、退出，原固定失败码 `stage_nonzero_exit` / `stage_uncaught_error` 仍保留；`stage.error` / `runtime.error` 表示实际观测到的异常而非原始 traceback。进程启动不代表就绪，SIGKILL / 主机掉电无法补报。服务名保持固定。
- `provider.result` 的 `partial` / `final` 结果在文本内容采集显式开启时可携带最多 2048 UTF-8 字节的可见文本；只发送确实取得的文本，不伪造内容。中间结果在高频时可能合并/限流，不保证每个 token。`audio_first` / `audio_progress` / `audio_final` 仅有实际音频字节数、耗时等元数据（progress 为实际收到的累计字节数，至少间隔 1 秒）；`tool_calls` 仅元数据，不发送工具参数。音频原始字节、Base64、音频 data URL、PCM/编码 blob、原始请求/响应对象、堆栈、系统提示、隐藏推理、请求头、凭据和原始 session/request/trace ID 均不进入 OTEL。脱敏错误信息最多 512 UTF-8 字节；超长/不可安全发送字段会被截断或省略，截断标识在相应记录可见。Synthetic `provider_<16 hex>` / `native_<16 hex>` 只用于有限生命周期内关联，不能反查平台原始请求 ID。对 Seed TTS 3 可记录实际观测到的供应商支持 `error.request_id` 和 WebSocket 握手的 `X-Request-Id`（连接内稳定、重连改变），仅接受严格有界格式，不采集任意请求头、会话 ID 或伪造缺失值；供应商请求 ID 与连接 ID、当前本地 attempt 的 synthetic request_ref 各自独立。脱敏无法保证任意用户文本不含个人信息，故结果文本仍须按敏感数据处理。既有通用容器日志未接入，仍需单独管理轮转。
- Seed TTS 3.0 的 `provider.request.finished` 按尝试汇总 WebSocket 时序。以下字段在 Loki 均带 `omniduplex_` 前缀。相对时间从本次尝试开始按单调时钟计毫秒，缺失表示未观测。成功发送的文本统计为 `text_chunks`、`text_chars`、`first_text_ms`、`last_text_ms`。收到并解码的非空音频统计为 `audio_bytes`、`first_audio_ms`、`last_audio_ms`，不能证明客户端播放。结束指令 `end_command` 为 flush 或 close，`end_start_ms` 和 `end_sent_ms` 分别表示调用发送和本地发送返回。收到 final 或 error 时记录 `terminal_ms`、`terminal`（flushed、closed、invalid_final、error）和 `end_state_at_terminal`（not_started、sending、sent）。同毫秒时以状态区分。用同一 `request_ref` 对照 provider.error 和 outcome，不能从客户端接收时间推断上游出错时间。
- API TTS Worker 每个已接纳请求（含失败、取消、空输入）另有一条固定字段 `API TTS timing` JSON 日志及可选 OTLP `provider.request.timing.finished`，使用同一随机 `request_ref` 关联本次 Provider 请求；成功建立或复用后含 `connection_id`（Seed3 为实际升级请求 ID，其他适配器为本地随机 socket ID，不可作上游工单号）。字段不包含会话 ID、文本、音色、凭据、音频。Docker 中未观察的阶段是 null，Loki 中对应属性缺失，不代表 0。日志经现有有界异步 OTLP 与速率限制，不能保证每条都到达。
  - Worker 基准为接纳请求后的 monotonic 时钟：`accepted_ms`、`first_frame_ms`；`resolver_start_ms/end_ms`（私有 Console 请求全程）；`pool_start_ms/end_ms`；`first_effective_text_ms`（清洗/分段后队列首非空文本）；`adapter_start_ms/adapter_ready_ms`（adapter.start 前后）；`ws_open_start_ms/end_ms`（实际 WS connect，仅新建）；`provider_connected_ms`（协议有初始连接 ACK 才记录）；`provider_init_start_ms/sent_ms`（初始化消息发送）；`provider_ready_ms`（确认初始化 ACK）；`append_start_ms/end_ms`（适配器首次逻辑 append 进入/返回，MiniMax 等待分段完成、讯飞缓存行为仍保留）；`wire_text_start_ms/sent_ms`（实际首文本消息本地发送进入/返回，非上游收件时间）；`first_pcm_ms`（首次合法非空 PCM 准备转发）；`total_ms`（清理结束）。复用无实际握手/初始化 ACK 时对应字段缺失；不等待额外确认、不改变复用策略。首音相关事件允许发送与接收重叠，因此不得强制把 send-return 和 first-PCM 串行相减。
  - Console 私有解析器在成功响应中附带独立服务端 monotonic **持续时间**，不是 Worker 时间点：`resolver_queue_ms`（线程池排队）、`resolver_available_ms`（查询/可用性；旧版和完整目录路径含目录检查，紧凑路径仅绑定和适配器）、`resolver_choice_ms`（紧凑路径为默认音色和选定音色成员校验；完整目录路径为 ID 投影；更早版本含第二次目录及 UI 参数构建）、`resolver_config_ms`（尚未读取的凭据/配置生成、校验及最新版本轻量查询）、`resolver_lookup_ms`（整个线程池 lookup，含 Session 退出）。完整解析同一请求内复用已检查目录及 Seed3 凭据，出参之前再读当前版本、发行域和启用状态；跨请求缓存命中走下一条描述的轻量权威验证，不重复完整解密。并发更新若在出口检查前提交则拒绝旧绑定，已开始的操作不保证瞬间撤销。旧 Console 不提供这些字段则缺失；不能把不同机器的时间点相减。
  - TTS Worker 通过私有 HTTP 请求头协商紧凑响应：保留原始授权描述符、默认音色 env 及单个已确认选定音色，不返回整个目录；仍从权威版本化目录及隐藏记录验证默认/成员资格，旧数据格式不确定时使用原目录逻辑。旧 Worker 不发送请求头，继续得到原完整响应；新 Worker 遇旧 Console 返回完整目录时正常校验，401/409 等失败不重试、不退回旧凭据。三类 Worker 的私有 Console HTTP 客户端在进程生命周期复用 TCP 连接，不保留 Cookie；每轮仍独立 POST 并检查当前授权与版本。完整解析与轻量验证见下节。LLM/ASR 的回显 route/model/stream 参数属于一致性验证，不删减；不改变真实上游连接、重试策略或 Realtime 公共协议。
  - 私有 Resolver 配置缓存：三类 Worker 进程内按精确签名 route、模型及实际 ASR 参数/TTS 选定音色隔离，最多256项、绝对TTL 默认600秒（`OMNI_API_RESOLVER_CACHE_TTL_S`，整数0–3600，0禁用）、每2秒清理（命中不续期，进程退出清空）。在 `.env.console` 和 `.env.pipeline` 设置相同值并重建对应容器；未设置默认600秒，非法值启动失败。Worker 缓存期限取本地与 Console 签发期限较小值；Console 当前期限变化强制完整刷新，旧版60秒证明不延长。同一绑定跨会话复用的是 Provider 配置而非应用/用户/会话授权；Gateway 仍每秒权威检查，独立 Provider WS 池仍按会话隔离。首次完整解析返回绑定请求、当前 Provider/Model 版本、元数据、私钥文件字节指纹和部署策略内容的签名证明。后续每个新任务向私有 Console POST 验证，命中仅执行一次新鲜权威标量查询和必要的私钥文件指纹读取，不构建目录/解密，204 + X-OD-Resolver-Validated:1（响应体0字节）；过期或可疑同版配置/密钥/部署策略变化必须完整授权解析；版本/启停/issuer/签名拒绝及网络失败丢弃旧缓存、不自动使用旧结果。旧 Console 仍返回完整配置，不发行证明则不缓存；旧 Worker 不发送证明，继续每轮完整解析。同一精确签名路由的冷配置填充 single-flight，等待者仍各自做权威POST且等待计入原3秒期限；并发失效 fences 阻止迟到结果复填，失效时不取旧会话空闲 Provider WS；已开始的生成不保证瞬间撤销，Gateway 原周期撤销机制不变。任何凭据更新都必须通过原版本化管理事务；TTL不负责授权撤销。仅固定分类日志 `API resolver cache kind=... action=hit|full`，不记录证明、缓存内容、密钥、route或音色。TTS 命中 `resolver_body_bytes=0`；不重放上次完整解析的阶段耗时。
  - Native 已确认签名路由的会话在启动或更新后，向三类私有 Unix Worker socket 发送机会式配置预热：每 Head 最多6个后台任务，每 Worker 最多2个，不排队，不驱逐现有凭据；已有缓存/首次加载中跳过，TTL=0时 Worker 不预热。预热用隔离的单项临时缓存；只有原缓存槽代际未被真实任务触碰才发布，前台请求不等待预热、预热失败/取消不能清除前台缓存，实际模型请求仍独立权威核验。真实会话关闭取消在途预热；旧 Worker 404/超时无影响，无自动重试。预热不创建外部连接、不发送音频/文本、不调用或计费推理。配置预热和供应商连接预连是独立机制；支持的流式 API ASR 与 API TTS 会话可按协议异步预连接，详情见 [API ASR](API_ASR.md#realtime-会话级预连接) 和 [API TTS](API_TTS.md#realtime-会话-api-tts-预连接)。前台缓存日志保持 `API resolver cache kind=... action=...`，背景填充单独记 `API resolver prewarm lookup`。
  - TTS 的 `resolver_cache_wait_start_ms/end_ms` 与 `resolver_http_dispatch_ms` 明确区分首次缓存等待与真正发起 HTTP；204 与完整响应都可回传 Console 自身 `queue/lookup/input/return/handler` 有界持续时间，空响应无 encode。ASR/LLM 同样记录 `API resolver timing`（`purpose=task|prewarm`、`outcome=hit|full|not_completed`），通过既有有界 OTLP 事件 `provider.resolver.timing.finished` 发送固定字段。没有可观测阶段保持缺失，不能把 lookup 持续时间相减推断网络或 CPU 原因。
  - Stage5 完成消息随同一私有 Stage 请求携带真实的 `omni_api_tts_config_cache_hit`、`omni_api_tts_ws_reused`、`omni_api_tts_ws_preconnected`（bool，未观测不填）以及同一 Worker monotonic 起点的 `omni_api_tts_provider_first_text_ms`、`omni_api_tts_provider_first_audio_ms`、其差值 `omni_api_tts_provider_text_to_audio_ms`。实际成功的 API ASR Stage0 可标 `omni_asr_streaming`，没有该标志不推断 batch。现有 TTFT/TTFA、协议及权限不变；这些字段经已有 request trace allowlist 按请求关联，不记录正文、ID、凭据或音频。
  - HTTP RPC 细分用同一 Worker offset：`resolver_http_start_ms`、`resolver_tcp_start_ms/end_ms` 和 `resolver_tls_start_ms/end_ms`（确实观察到 httpcore 新连接或 TLS 时，连接复用缺失不为 0）、`resolver_request_sent_ms`（本地 HTTP request body 发送完成）、`resolver_headers_ms`（收到响应头）、`resolver_body_ms`（收到并解码完整响应体）、`resolver_json_ms`（JSON 解析完成）、`resolver_validated_ms`（绑定/配置校验完成）；`resolver_body_bytes` 仅记录解码后字节总数，无凭据、音色目录或正文。Console 服务器额外持续时间：`resolver_server_input_ms`（进入 handler 至提交线程池）、`resolver_server_return_ms`（线程返回到 event loop）、`resolver_server_encode_ms`（只构造一次 JSONResponse）、`resolver_server_handler_ms`（handler 入口至 JSONResponse 构造完成，经私有响应头传回）。这些持续时间不可与 Worker 时间点直接混算；HTTP、调度、中间件及发送开销仍可能重叠。旧 Console/旧 transport 无新增记录仍兼容。
  - Gateway 每次会话首次授权仍完整检查模型可用性及音色目录；其后保持原 1 秒周期和超时/撤销机制，每次检查实时查询应用/用户/API Key（或浏览器登录会话）以及绑定的 Provider、模型版本/发行域/启用状态与签名路由。音色管理操作（刷新、增删、隐藏）必须在同一事务递增模型版本。已验证的相同版本不重建音色目录；流式 ASR/Seed3 仅保留首次成功解密时的私钥文件指纹及绑定元数据指纹（不保留凭据明文），每次新读核对，无法验证则退回完整解析。私有 Worker Resolver 每次仍独立鉴权；配置按上文的 Worker 缓存规则复用。版本改变或权限撤销仍由下一次权威检查关闭相应会话，不保证瞬时撤销；数据库不可用仍 fail closed。
  - Gateway 对 API TTS 会话仍按原 cadence 鉴权，未订阅共享性能诊断时每会话结束发一条 `API TTS gateway authorization timing` 的 Docker 聚合日志；已订阅时合并进共享热路径摘要的 authorization 字段，含检查启动/完成次数、线程排队 queue、实际检查 run、线程返回 return、定时唤醒 wake_lag 的 total/max 毫秒，仅用于定位进程/线程压力，不代表 DB 查询的独立耗时；不记录会话/应用/凭据，不影响授权失败处理。
  - 如果 Collector 使用本仓库的严格 allowlist，诊断增加或修改时同步维护两份 Collector 配置模板的固定事件、固定 body 和数值字段（不放宽其他日志允许范围），并更新 Grafana dashboard 的 event 选项。现有自行维护的 Collector 若无相同过滤则不必须修改。ASR/LLM 诊断可通过 `{service_name=~"omniduplex-(asr|llm)-api"} | omniduplex_event="provider.resolver.timing.finished"` 查询。
  - Loki 查询：`{service_name="omniduplex-tts-api"} | omniduplex_event="provider.request.timing.finished"`；属性名为 `omniduplex_tts_<字段>`。用同一 request_ref 与 Seed3 的原有结束时序、错误和连接事件关联；原有 stage 指标口径及公共协议不变。开启现有 Logs 即可，无新环境变量。若 Collector 使用仓库中的严格事件／属性过滤器，须同步更新 `deploy/otel/native-logs*.yaml`；已有接收端没有该过滤器则无需调整。Grafana 旧 Dashboard 可继续使用 Explore 查询，重新导入新版仅更新现有事件筛选项。
- Head 和 GPU 的运行错误从 Python 日志记录额外提取 `omniduplex_source`（仅 vllm 或 vllm_omni）和 `omniduplex_source_line`（行号），不含文件路径。行号仅辅助对照部署版本，不能唯一确定源文件。
- `stage.routable` 是 Head 的私有就绪查询看到 GPU Stage 已附着、心跳新鲜并实际可路由后才发出的阶段级事件；等待 Head 预热完成，排除本地 CPU 适配器，同一阶段可路由期间不重复发送。没有就绪查询就没有这条日志；这不是逐副本证明，也不是生成/模型准确性探测。
- `stage.restarted` 只在容器私有 `/run/omniduplex-otel` 的上次启动标记仍在时记录，证实该 Stage 进程在同一容器内再次启动；新建/重建容器或标记不可读时只报启动，既不猜重启原因，也不补写上一次退出。
- 使用显式开启的独立 SDK 日志管线，不挂载 Python 全局日志处理器。每进程每组件最多缓冲 256 条，每批 32 条，序列化大于 64 KiB 时分批（对已尝试的批次不重发）。原生命周期事件约 20 条/秒（突发 40 条），新普通/优先事件分别使用同等级别的限流桶，partial 使用独立桶（约 5 条/秒，突发 10 条），同一运维引用的 partial/audio_progress 共用计数，至少间隔 200ms 且最多 12 条（audio_progress 自身至少间隔 1 秒）；超出会丢弃。发送异步，Collector 未运行不影响推理或网关。该管线不作为审计或计费数据源。
- 支持运维配置的 HTTP/HTTPS Collector 基础地址；私网 HTTP 只用于可信网络，跨主机优先 HTTPS 并校验证书。Logs 不跟随重定向、不走代理、不复用客户端私钥。只从显式配置的 Logs-specific 或通用 Headers 读取已校验的额外传输字段，不接入会话请求头或供应商密钥。带额外 header 的非回环连接必须采用 HTTPS。导出错误只记录无敏感内容的固定提示或数字 HTTP 状态，不打印上游响应正文或 header；日志发送为有界的异步单次尝试，Collector 下游重试独立配置。不要为接 Logs 关闭已有认证。若接收端拒绝 Logs，推理继续；不能把失败导出当作日志已送达。

**已有 Collector：** 把样例中的 filter/native_logs、transform/native_logs、batch/native_logs、file/native_logs 与 logs/native 合并进去，使用已有 OTLP/HTTP receiver。只有确认所有生产者已切换且相关 traces/metrics pipelines 不被其他服务使用时才移除旧 pipeline；不要额外启动占用同一端口的 receiver，也不要直接覆盖现网配置。

**没有 Collector：** deploy/otel/native-logs.yaml 是独立本机试运行样例，仅监听回环4318并输出安全日志 JSONL，不处理或导出 Trace、Metrics。按宿主机策略创建只有 Collector 用户可访问的输出目录 /var/lib/omniduplex/otel（或直接在 YAML 中设定私有路径），再执行：

```sh
otelcol-contrib validate --config deploy/otel/native-logs.yaml
otelcol-contrib --config deploy/otel/native-logs.yaml
```

样例每16 MiB轮转并最多保留3份轮转文件；轮转文件7天是轮转清理条件，不是按条准时到期，当前文件和低日志量场景需额外托管清理。为日志目录设置单独的磁盘限额和磁盘告警。不要把文件导出当强一致归档：限流、网络故障或进程退出时允许丢失。


## 接收、写入 Loki 和 Grafana 日志查询

推荐链路：**OmniDuplex Native → OpenTelemetry Collector（OTLP/HTTP 4318）→ Loki（原生 OTLP/HTTP 3100）→ Grafana**。

这里使用 Loki 原生 OTLP 写入接口，不使用旧版 Loki exporter（旧版 JSON 封装的 `job`/`level` 查询口径与本方案不同）。Collector 的排队和重试只用于外部日志投递，不进入任何推理请求路径。

### 1. Loki 服务端准备

要求 Loki 3.x（当前生效存储时期为 TSDB、schema v13）。在已有 Loki 配置中合并以下设置，**保留已有存储、认证、租户及保留策略**：

```yaml
limits_config:
  allow_structured_metadata: true
```

确认 `schema_config.configs` 中当前生效的条目为 `store: tsdb` 和 `schema: v13`。若仍是旧 schema，请按 Loki 官方 [Schema 配置](https://grafana.com/docs/loki/latest/operations/storage/schema/) 规划迁移（新增未来 UTC 日期的 period，保留历史 period，不直接覆盖既有 schema）。不要为使旧版本启动而关闭 structured metadata，否则原生 OTLP 写入不可用。

默认 OTLP 映射应保留 `service.name` 为 index label；其余 OmniDuplex 属性作为 structured metadata。如部署曾自定义 OTLP 映射，确认 `service.name` 未被 drop，也未把动态字段提升至 index label。只需为本方案保留固定的低基数服务索引，不需要全局重写所有租户的映射。

```sh
# 在 Loki 服务器检查自身实际配置（替换真实配置路径）
loki -config.file=/etc/loki/config.yaml -verify-config=true
curl -fsS http://127.0.0.1:3100/ready
```

预期配置验证成功、就绪探针返回 ready。使用容器时在容器中执行相应命令，或访问服务的私有地址。保留策略由 Loki 存储和 compactor 配置负责，不由仪表盘时间筛选或 Collector 队列控制。Loki 不应直接裸露在公网；按已有反代/租户机制控制读写权限。

### 2. 配置 OTEL Collector

仓库新增 [deploy/otel/native-logs-loki.yaml](../deploy/otel/native-logs-loki.yaml)，是独立部署模板，默认从 `127.0.0.1:4318` 接收 OTLP/HTTP，在与 Loki 同机时向 `http://127.0.0.1:3100/otlp` 导出。现有文件烟测模板仍保留。最重要的 exporter 配置如下：

```yaml
exporters:
  otlphttp/native_loki:
    endpoint: http://127.0.0.1:3100/otlp
service:
  pipelines:
    logs/native:
      receivers: [otlp]
      processors: [memory_limiter, filter/native_logs, transform/native_logs, batch/native_logs]
      exporters: [otlphttp/native_loki]
```

使用模板中的全部 processor 定义：固定 scope、component、event/body 对应白名单和属性裁剪，保留新的细节字段；可见文本只保留于 API ASR/LLM `provider.result` 的 `partial` / `final`，不是 TTS/音频事件。模板不会把其他应用的 stdout 或原始完整会话传给 Loki。已经部署旧模板时须替换已有同名 processor 定义，否则新事件会被原白名单丢弃、字段会被裁掉；不要另外增加一条重复消费日志的 pipeline。生产者仍负责内容显式开启与脱敏；如中央 Collector 禁止保存任何可见业务文本，可额外取消 transform 中 `delete_key(attributes, "omniduplex.text")` 注释。Exporter 基础地址是 `/otlp` 而非 `/otlp/v1/logs`，Collector 自动追加 `/v1/logs`。不要使用 `/loki/api/v1/push` 接收 OTLP 请求。模板用兼容已有 Collector 版本的 `otlphttp` 类型；若所部署新版仅接受 `otlp_http` 类型，同时修改 exporter 定义和 pipeline 中的引用，再验证配置。

- **已有 Collector：** 在备份的现网 YAML 内合并专用 exporter 与日志管线，不直接替换全局配置。已有 `logs/native` 时复用它、替换或追加 exporter（如仍需要 JSONL 可同时保留）；不要创建重复 receiver 或重复导出。同一个 OTLP receiver 可以按现有规划被多个 pipeline 使用，其他服务的 pipeline、鉴权、监听端口与 Collector 自身监控不动。若已有通用 logs pipeline 也接该 receiver，确认它不会重复发送 OmniDuplex 事件；必要时用独立受保护 listener 隔离。
- **与 Loki 分属容器或主机：** 把 exporter endpoint 换成 Collector 可访问的内部 DNS（例如 `http://loki:3100/otlp`）或鉴权的 HTTPS 地址。容器内 `127.0.0.1` 指自身，不会自动指宿主机或另一容器。接收端同理，可用专用私网监听地址；不另开 4317 给 OmniDuplex，因为它只发送 HTTP/protobuf。
- **Loki 多租户：** 若入口要求 `X-Scope-OrgID`，由 Collector/downstream 可信反代设置目标租户（例如给 `otlphttp/native_loki` 增加 `headers: { X-Scope-OrgID: omniduplex }`）。租户名不等于密码；反代仍必须鉴权。若反代使用 Basic Auth，可在 Collector 配置 `basicauth` extension，把凭据通过部署侧安全配置注入，或使用该反代的其他认证方式；不要提交密钥。Grafana 查询时需配置相同租户及查询授权。不要为了写入 OTLP 关闭现有认证或 TLS 验证。

独立模板验证与启动：

```sh
otelcol-contrib validate --config deploy/otel/native-logs-loki.yaml
otelcol-contrib --config deploy/otel/native-logs-loki.yaml
```

若已运行 Collector，验证**合并后的实际配置**并按既定运维流程加载，不再启动独立模板。此新模板中有界内存、批量、发送队列与有限重试不保证无损/持久化；进程停止、限流、持续不可达、队列满时可能丢失。若要承诺持久化接收，需要另行设计 Collector 持久队列、Loki 存储高可用等，本仓库未自动部署这些设施。

### 3. OmniDuplex → Collector 接收地址及鉴权

`OMNI_OTEL_ENABLED=1` 保持原设置，将 `OTEL_EXPORTER_OTLP_ENDPOINT` 指向**Collector 基础地址**而非 Loki 或具体 signal 路径。同机 host network 示例 `http://127.0.0.1:4318` 对应 `POST /v1/logs`。跨主机可使用私网 Collector 或受保护的 HTTPS 反代，例如：

```dotenv
OMNI_OTEL_ENABLED=1
OTEL_EXPORTER_OTLP_ENDPOINT=https://collector.example.com/otlp
```

这个 URL 会生成 `POST /otlp/v1/logs`。若反代使用 Nginx，在独立受保护的 HTTPS 入口示例（须替换实际允许的推理主机地址段、已有证书和 upstream；不要覆盖其他已鉴权 location）：

```nginx
# inside the protected HTTPS server block (example private inference subnet)
location = /otlp/v1/logs {
    allow 10.10.20.0/24;
    deny all;
    client_max_body_size 64k;
    proxy_pass http://127.0.0.1:4318/v1/logs;
}
```

**现有 Collector 已有鉴权时，使用现有鉴权入口，不要另开匿名接口。** 在 `.env.pipeline` 配置该接收端要求的标准 Header（下面均为占位符，请按现网认证方式二选一）：

```dotenv
# Bearer / Basic Auth 示例（空格用 %20）
OTEL_EXPORTER_OTLP_LOGS_HEADERS=Authorization=Bearer%20YOUR_COLLECTOR_TOKEN
# 或使用通用变量（Logs-specific 必须为空）
# OTEL_EXPORTER_OTLP_HEADERS=Authorization=Basic%20BASE64_USER_PASSWORD
```

若 Collector 使用自定义 API Key header，可设置如 `OTEL_EXPORTER_OTLP_LOGS_HEADERS=X-Api-Key=YOUR_COLLECTOR_KEY`；多 header 用逗号分隔，例如 `Authorization=Bearer%20TOKEN,X-Collector-Tenant=omniduplex`。遵循标准 OTLP `key=value,key2=value2` 格式；分隔符等需要百分号编码（例如 `%20`、`%2C`、`%25`），不支持 baggage 的分号 metadata；不要将 URL、Cookie、代理认证、Host、连接/长度/编码/Trace 等控制头放在此配置。HTTP header 字段名不区分大小写，重复、非法转义、控制字符（含 CR/LF）或格式错误使这条 Logs 管线停用并输出固定安全提醒，不影响推理，也不会退回匿名发送。

带任何额外 header 的请求仅允许 **HTTPS** 或本机回环 HTTP（`localhost`、loopback IP）；不能经非回环明文 HTTP 发送凭据。在同一推理主机上部署受限 Collector relay 也是可行方式：Native 本地接收，relay 使用现有远端认证方式。HTTPS 按系统 CA 验证；私有 CA 需在 Native 容器内挂载可信 CA，并在容器内定制已有 `OTEL_EXPORTER_OTLP_CERTIFICATE` 路径（模板不自动挂载证书）。不支持客户端证书、代理或重定向。使用 [OTLP exporter 标准 header 格式](https://opentelemetry.io/docs/specs/otel/protocol/exporter/)。

密钥仅存于受权限保护的实际部署配置，不要提交到 Git、不在日志/截图/命令行输出完整 header，也不要分享完整 Compose 展开结果。映射这两项后，需要重新创建使用 Native 镜像的对应容器（仅 Docker restart 不会载入新环境）。Console API/Web/Node Agent 无需此配置。请完成真实日志写入复验，不把更新配置等同于已入库。

### 4. Loki 实际字段与日志查询

这里的索引及结构化字段是原生 OTLP 映射后的字段，不是 JSON 正文：

| Loki 字段 | 用途 |
| --- | --- |
| `service_name` | index label：固定 Head、三个 API Worker、五个 GPU Stage 服务名 |
| `severity_text` | structured metadata：INFO / WARN / ERROR |
| `omniduplex_component` | structured metadata：区分 Head cascade/aura 及各组件 |
| `omniduplex_event`、`omniduplex_outcome` | 固定事件、终态结果 |
| `omniduplex_stage`、`omniduplex_duration_ms`、`omniduplex_error_code` | 仅相应事件上有真实值；不是每条都包含 |
| `omniduplex_provider`、`omniduplex_model`、`omniduplex_transport`、`omniduplex_phase` | structured metadata：实际供应商、模型、传输协议及阶段（可省略） |
| `omniduplex_http_status`、`omniduplex_error_type`、`omniduplex_error_code`、`omniduplex_message` | structured metadata：已观测错误细节、有限脱敏信息，不是原始响应或异常堆栈 |
| `omniduplex_result_kind`、`omniduplex_audio_bytes`、`omniduplex_reused`、`omniduplex_truncated` | structured metadata：结果类别、音频长度（非字节内容）、连接复用/截断标志，仅相应事件有值 |
| `omniduplex_text` | structured metadata：仅明确启用的可见 partial/final 结果；按敏感数据控制，绝不设为索引 label |
| `omniduplex_request_ref` | structured metadata：随机有界本地运维关联，不是原始 ID，绝不设为索引 label |
| `omniduplex_provider_request_id`、`omniduplex_connection_id` | structured metadata：已观测且通过严格 ID 格式检查的供应商支持请求 ID、实际连接 ID（如 Seed TTS3 服务端错误 `request_id` 与该 WebSocket 握手的 `X-Request-Id`）；不同于本地 synthetic request_ref，不承诺所有供应商都有，不索引 |
| `omniduplex_node` | 可选的 Collector 运维标签（structured metadata），Native 当前不发送节点/实例标识 |

实际 Native 资源只有 `service.name` 与 `omniduplex.component`。同名服务分布于不同节点时，不能仅凭服务名区分节点。若有**每个可信采集入口只对应一台推理主机**的架构，可以启用模板中 `transform/native_logs` resource statement 的注释示例 `set(attributes["omniduplex.node"], "gpu-node-a")`，在白名单裁剪之后由该节点 Collector 赋予安全的运维别名。共享接收器不能将同一节点别名强加给来自多台主机的日志；未配置时仪表盘显示 —。不要索引 session、request、synthetic request_ref、供应商请求 ID、连接 ID、用户、IP、容器 ID、耗时、供应商错误正文或结果文本。

Grafana Explore 可先执行以下查询确认有数据：

```logql
{service_name=~"omniduplex-(head|asr-api|llm-api|tts-api|stage-(asr|judge|llm|talker|code2wav))"}
{service_name="omniduplex-tts-api"} | severity_text=~"WARN|ERROR"
{service_name="omniduplex-head"} | omniduplex_event="stage.routable"
{service_name="omniduplex-tts-api"} | omniduplex_event="provider.error"
{service_name="omniduplex-tts-api"} | omniduplex_event="provider.connection.reused"
{service_name="omniduplex-stage-asr"} | omniduplex_event="stage.error"
{service_name="omniduplex-llm-api"} | omniduplex_event="provider.result" | omniduplex_result_kind="final"
```

逐条执行而非合并为单条 LogQL。无需 `| json`：事件 Body 本身即日志文本，其他属性由 Loki 原生 OTLP 持久化为结构化元数据（点号会变为下划线）。按已知节点查询时可追加 `| omniduplex_node="gpu-node-a"`。Logs 不包含普通 Python/stdout、完整 provider 原始报错、原始 session/request ID 或音频内容；Provider 错误和返回的可见结果只按上述安全字段保存。如需完整逐轮数据，仍应只在授权范围内核对 Worker 脱敏日志或 Console 会话记录，不将 Loki 视为完整归档。

### 5. Grafana 导入仪表盘

仓库保存 [OmniDuplex · Loki 日志 JSON](../deploy/otel/grafana/omniduplex-loki.json)，采用用户现有参考日志表相同的 Grafana 13.3 v2 dashboard 格式（无额外脚本，非 OmniDuplex Console UI）。操作：

1. Grafana 的 Connections → Data sources → Loki，URL 填 Loki 的查询基础地址（如 `http://loki:3100`，不要追加写入 API），配置查询凭据及同一租户，Save & test。
2. Dashboards → New → Import，导入 `deploy/otel/grafana/omniduplex-loki.json`，选择顶部 Loki 数据源变量；若使用旧版 Grafana 不支持 v2 schema，则先按现网升级规范操作，不将旧版兼容性当作已测。
3. 默认北京时间当天、每 30 秒刷新；服务、日志级别和事件可多选，节点/正文关键词输入后按 Enter。留空不过滤；关键词匹配固定正文及追加结构化字段（包括已有可见结果文本/脱敏错误），不输入反引号。可展开日志单元格查看本条有界文本、实际 Provider/模型/协议/阶段、HTTP 状态、错误类型/码/信息、结果类型、本地关联/供应商请求 ID/连接 ID、音频大小、截断标志及耗时。此处展示已入库内容，必须先限制 Grafana/Loki 数据源和租户访问；关闭查询端显示不等于限制 Loki 数据访问。字段无值显示 —，分页仅针对本次查询返回的最多 1000 条，超过时缩小时间范围或增加筛选，分页不会直接查剩余历史。
4. 在已接通的测试环境内执行一次正常实际 ASR/LLM/TTS 请求，核对对应 API Worker 的 `request.finished`、`provider.request.started`、`provider.request.finished`、实际连接与结果类别；正常/错误、跨轮复用/关闭分别验证。对于非 WS 请求，不应凭空出现连接事件；对于 GPU 路径，查看实际已观测事件。开启/关闭内容采集分别验证 partial/final 可见文本是否符合开关，音频事件只有字节数等元数据，无音频 Base64。等待异步批次（通常数秒）后，在 Loki Explore 与 Dashboard 中都能找到相同时间范围的事件、固定服务名及真实级别。没有数据时先确认当前容器已开启 Logs、Collector 接收入口收到 HTTP POST、出口 Loki 地址和租户正确、查询时间及服务匹配。不要将仅 HTTP 200 或导入 JSON 成功当作已入库。
5. 在独立测试接收器中运行下面的本地烟测（需要仓库测试依赖，不用于生产生成虚假事件）：

```sh
PYTHONPATH=plugins OMNI_OTEL_ENABLED=1 OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318 python - <<'PY'
from omniduplex_native import otel_logs
assert otel_logs.configure("tts")
otel_logs.emit("tts", "request.finished", outcome="success", duration_ms=123)
otel_logs.shutdown("tts")
PY
```

在 Loki 测试租户的 Explore 查询 `{service_name="omniduplex-tts-api"} | omniduplex_event="request.finished" | omniduplex_duration_ms="123"`，预期收到合成测试事件，展开结构化元数据查看级别 INFO、outcome=success。最终用真实业务请求复验；本方案未部署生产服务、未发送真实用户语音或写入真实 Loki。

参考：[Loki 原生 OTLP 接收与字段映射](https://grafana.com/docs/loki/latest/send-data/otel/)、[Collector 配置](https://opentelemetry.io/docs/collector/configuration/)、[Loki 鉴权](https://grafana.com/docs/loki/latest/operations/authentication/)、[Grafana Loki 数据源](https://grafana.com/docs/grafana/latest/datasources/loki/configure/)。

## AI 辅助日志排障 Skill

仓库提供 [omniduplex-loki-diagnostics](../.agents/skills/omniduplex-loki-diagnostics/SKILL.md)，兼容 Codex 仓库级 `.agents/skills/` 发现机制。更新仓库后可在项目中调用 `$omniduplex-loki-diagnostics`，或在能够访问 Loki/Grafana 的已授权执行环境运行：

```sh
python3 .agents/skills/omniduplex-loki-diagnostics/scripts/query.py --service tts-api --event provider.error --minutes 15
# 明确授权查看已入库的可见结果文本时才使用：
python3 .agents/skills/omniduplex-loki-diagnostics/scripts/query.py --service asr-api --event provider.result --include-content --minutes 5 --limit 20
```

优先使用用户自行授权的 Grafana 专用、可撤销且有到期时间的只读 Service Account token，经现有 HTTPS 数据源代理查询指定 Loki 源；或使用私有 Loki／受保护的专用只读 HTTPS 入口。具体操作、UID 与变量、可选 POSIX 0600 私有 JSON 文件、查询界限和判读规则见 Skill。凭据不属于部署 `.env.pipeline`，不要复用 Collector 写入 token，也不要将查询 Token 粘贴到聊天或提交 Git。Skill 不创建账号、不开放端口、不自动获得网络或秘密访问权限。

仅查询 Native 固定事件和有界脱敏错误、结果元数据（不包括原始 stdout、供应商原始错误全文或原始请求/会话 ID）；默认不显示可见结果文本，`--include-content` 是显式可选的查询输出开关，不会开启 Native 采集或跳过鉴权。可按 synthetic request_ref、实际观测的 provider_request_id 或 connection_id 精确查询；只在排障必要时跟踪这两个供应商支持字段，不将其当作平台原始请求/会话 ID。返回正文和任意未知字段始终不输出，对可疑 credential/blob 内容再保守抑制。每次一条有界 GET，不写日志、不访问其他服务或租户。配置和权限未就绪时报告阻塞，不把空查询当作无故障，不以真实秘密做测试。在开发环境执行 `python3 -m unittest discover -s tests -p test_loki_diagnostics.py -v` 验证回环模拟 Loki/Grafana API、认证、文件权限、数据裁剪和异常处理，无实际 Loki 访问。

## 验证

使用仓库锁定的 CPU 测试依赖和日志 SDK，所有请求仅指向本地模拟端点。若有实际 Collector binary，可设置 `OTELCOL_BINARY=/usr/local/bin/otelcol-contrib` 运行可选的本机接收测试和新 Loki 导出模板配置验证；未设置时跳过实际 Collector：

```sh
PYTHONPATH=plugins python -m unittest discover -s tests -p 'test_otel_logs*.py' -v
PYTHONPATH=plugins python -m unittest discover -s tests -p 'test_api_*.py' -v
PYTHONPATH=plugins python -m unittest discover -s tests -p test_request_trace.py -v
PYTHONPATH=plugins python -m unittest discover -s tests -p test_stage_timing.py -v
```

日志开启时只允许 /v1/logs，明确配置的 Collector Header 只出现在该请求的传输层；在内容开关关闭、开启且明文非回环（不得发送文本）、开启且可信接收端三种条件下，分别核对生命周期/错误元数据和文本行为；检查音频/Base64、工具参数、系统提示词、原始 provider 响应/凭据从不进入 OTLP payload；旧 Trace/Metrics 环境设置不得引发相应 exporter 构造或泄露；Head、GPU Stage、各 API Worker 生命周期及终态日志照常。关闭开关时不初始化日志管线。检查 Console Playground/会话记录仍显示自身 Trace、性能统计和请求关联，/status 内部计数保持正常；真实 GPU 与授权 Collector 联调需单独验收。本方案不配置 Elasticsearch、Console 历史日志页或新的监控采集功能。


API LLM 的 `llm.request.timing.finished` 固定 body 为 `API LLM request phase timing finished`，仅 Head/cascade 与 LLM Worker；按 `omniduplex.request_ref` 关联两边和 LLM task Resolver。数值属性为 `omniduplex.llm_<字段>`，未观测不发送，`omniduplex.reused` 仅 Worker 真实 HTTP transport trace 证据。详见 [API LLM](API_LLM.md#外部-llm-http-连接复用和分段耗时)。Docker `API LLM timing` 一轮一条/每进程，Head 固定 schema stdout 独立于 VLLM logger INFO 级别；Head task_start、RPC end、Native API Stage 首输出/终态 enqueue/dequeue 用于独立计时（并非 Gateway 发包）。Collector 使用仓库 allowlist 时需同步更新两份模板，Grafana 重新导入仅新增 event 筛选。Loki Explore：`{service_name=~"omniduplex-(head|llm-api)"} | omniduplex_event="llm.request.timing.finished"`，可选 request_ref 筛选。不会上传请求正文、URL、凭据、隐藏思考、音频、trace payload 或 HTTP headers。现有有界异步日志采样可能丢行，不以缺行推断没有执行。

### Console Gateway 热路径诊断（API TTS 性能专项）

现有公共 OD-v2 `diagnostics=performance` 订阅且应用实际绑定 API TTS 时才启用。每个事件循环共享一份聚合器和50ms lag采样器，最多32个诊断会话。每个约10秒的窗口或最后一条诊断会话退出时输出一条精简 Docker stdout `Gateway hotpath timing {…}`（INFO 时 version=4、detail=compact；DEBUG 时维持原 version=3 完整分段），不再重复每会话相同的全局 lag 和细粒度同步步骤。持续会话跨窗口时相同随机 `diagnostic_ref` 配合递增 `window`；在观测群组中，将每次实际周期鉴权的数值汇总至同窗口 `authorization`（启动/完成次数，wake/queue/run/return total/max），不再为每条会话重复输出独立性能摘要；实际授权、撤权及既有业务/安全事件不变。ref仅标识观察群组，不是用户/会话ID、API Key 或授权证明。TTS Worker 没有共同请求标识，只能按时间窗做群体对照。无新环境变量、协议、数据库或 Provider 请求；不改变周期鉴权/版本核对、撤销、转发及持久化行为。

- 默认 INFO 摘要保留窗口/群组/并发、帧及持久化计数、CPU/cgroup、loop lag count/max、Resolver handler count/max、周期鉴权和持久化执行/恢复等待的核心指标。细粒度同步及 await/Resolver 阶段、峰值同区间 CPU 等只在 DEBUG 完整结构中输出。Console API 可通过 Uvicorn 已有 `UVICORN_LOG_LEVEL=debug` 或启动参数 `--log-level debug` 临时启用（须传给 API 容器并重启，排查后恢复 info；DEBUG 同时启用 Uvicorn 其他调试日志，应限制访问和使用窗口）。仍然仅一个窗口一条，不增加正式协议信息或持久化字段；未观测字段缺省。
- Console API 保留 WebSocket [accepted]、拒绝、关闭及异常/鉴权失败日志，仅去除 websockets 库与 accepted 重复的 INFO `connection open` 记录；不全局关闭 uvicorn 日志。

- `counts` 是所有参与诊断会话的固定帧/持久化batch/行计数；`sessions` 是当期加入/退出及峰值并发。同步细项精简为 Native上行校验/编码、下行投影、Trace观察和Stage IO观察，保留真实 count、wall总量/峰值、同次wall峰值的thread CPU、CPU总量和峰值本地相对位置；不会把不同调用的峰值配对。超过20/100ms次数仅非零时输出。
- `await` 保留发送及Trace/Stage/Tool IO持久化等待。原 `asyncio.to_thread` 的派发排队、执行、完成至调用方恢复独立计量；现在额外记录执行阶段真实工作线程CPU，**不是DB纯耗时**。单次调用可能跨窗口，在完成窗口归集。同步CPU、I/O等待、嵌套阶段及并行累计不相加。
- `loop_lag` 每个事件循环只观察一份。峰值记录相同唤醒区间wall、进程CPU和loop线程CPU（含预定50ms sleep，不等于单独lag区间）。`cpu` 为窗口进程/loop线程CPU、可用affinity核数和线程数；Linux cgroup v2 `cgroup_cpu` 仅在窗口边界读取固定cpu.max/cpu.stat，保留可读quota与usage/period/throttle计数增量（usage/throttled单位微秒）。不同主机-cgroup配置、不可读及计数重置不得填0；未观测字段缺省。不能把线程CPU低自动推定DB阻塞或GIL，CPU计数是关联证据而非完整剖析结果。
- `resolver` 汇总该loop观察群组存续期间完成的成功、已鉴权TTS Resolver原有输入/排队/lookup/返回和完整handler计时，包括同loop其他已授权请求，并不逐请求关联会话。原 Resolver HTTP响应和 Worker 日志不变。没有授权或成功样本不添加指标。
- 日志不含消息、音频、Prompt、工具参数、用户/应用/会话ID、密钥或URL；无需修改 Collector 过滤规则。循环lag和其他相邻指标不能据相关性断定因果，也不做跨组件的绝对时钟相减。

热路径日志变更仅需升级 Console API；连接池退役逻辑同时更新时须升级 TTS API Worker。完整分段排障时先明确启用 DEBUG，通常无需开启。选择空闲测试窗口，以既有 `.env.test` 的全 API 级联性能 runner（10路、一轮）运行，保留报告；推理服务器按本次UTC窗口读取：

```bash
docker logs --timestamps --since 5m omniduplex-console-api-1 2>&1 |
grep 'Gateway hotpath timing '
docker logs --timestamps --since 5m omniduplex-stages-tts-api-1 2>&1 |
grep 'API TTS timing '
```

先比较同一次循环窗口的lag、进程/线程CPU及cgroup节流增量，再结合持久化线程CPU/等待和Resolver校验； 不根据未关联的聚合P95相减归因，不降低授权频率或变更缓存有效期。本诊断不直接承诺性能提升。
