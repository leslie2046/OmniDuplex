# OmniDuplex OpenTelemetry Logs

OmniDuplex 的外部 OpenTelemetry 出口仅采集 **Logs**。项目不初始化或导出 OTEL Trace、Metrics，不再通过 Head/ASR/LLM Worker 私有 RPC 注入或处理 OTEL traceparent，也不会向 Collector 的 /v1/traces 或 /v1/metrics 发送项目遥测。

Console 的会话、响应性能、Token、MCP 调用、客户端首播和原生 StageTiming/request trace 元数据依然由自身 PostgreSQL 保存和查询，与 OTEL 开关及 Collector 完全独立。禁用日志不影响平台自己的 Trace；保留 Node Agent 资源采集、API Worker 内部准入计数及请求局部观测。Worker 进程级 limit/active/available/accepted/rejected/released 仍可通过私有 /status 或 [api-status](API_LLM.md) 查询；不再导出独立外部进程时序、跨进程 RPC Span 或阶段直方图，不能声称当前 Console 已完整覆盖这些信号。

## 启用与升级

部署配置复用 .env.pipeline 中的两项（默认关闭）；如接收端需要鉴权，另外配置下面的可选标准 OTLP Headers：

```dotenv
OMNI_OTEL_ENABLED=1
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
```

此开关语义从原 Trace/Metrics/Logs 总开关变为仅 Logs，仍使用 OTLP HTTP/protobuf（固定协议）。日志请求在基础地址追加 /v1/logs，带路径的地址如 https://collector.example/otlp 对应 /otlp/v1/logs。Stages 宿主机网络可使用 http://127.0.0.1:4318；Unified bridge 网络使用 http://host.docker.internal:4318，Collector 须配置相应可信监听地址。HTTPS 校验 CA，定制部署可继承已有标准 OTEL_EXPORTER_OTLP_CERTIFICATE。

**可选 Collector 鉴权：** 恢复标准 `OTEL_EXPORTER_OTLP_HEADERS`（仅作用于 Logs），增加 `OTEL_EXPORTER_OTLP_LOGS_HEADERS`：

```dotenv
# 保持通用变量为空，仅为 Logs 配置接收端要求的凭据（二选一）
OTEL_EXPORTER_OTLP_HEADERS=
OTEL_EXPORTER_OTLP_LOGS_HEADERS=Authorization=Bearer%20YOUR_COLLECTOR_TOKEN
```

也可在 `OTEL_EXPORTER_OTLP_HEADERS` 中设置同样的 header，若 Logs-specific 非空则整组覆盖通用变量，不合并。两者默认均为空。若升级前仍保留旧通用变量，要先确认它只用于当前 Collector、值确实应重新启用；不用鉴权时显式清空两项。具体格式及网络约束见下方接收配置。

**仍移除项目环境变量：** OMNI_OTEL_SERVICE_NAME、OMNI_OTEL_SAMPLE_RATIO、OMNI_OTEL_INCLUDE_REQUEST_ID；这些旧配置不再传入 Native 容器。日志服务名仍为固定组件名；原 Trace 采样、请求 ID 和服务名自定义不再适用。其他进程的 OTel 配置不由 OmniDuplex 管理。

使用现有 Native 构建流程构建新镜像，按实例维护/排空后协调重建对应 Head、GPU Stage 和 API Worker（共用该镜像）。旧镜像仍可能导出旧 Trace/Metrics，升级前核查依赖这些指标的 Grafana/Prometheus/Tempo 告警；外部历史数据不删除、不迁入 Console。无数据库迁移，不需要仅为此项更新 Console API/Web；本次不部署。

## 安全日志范围

覆盖 Cascade/AURA Head、ASR/Judge/LLM/Talker/Code2Wav 原生 GPU Stage（AURA 无独立 Judge），以及已启用的 ASR、LLM、TTS API Worker。不接 Console/WebUI/Node Agent/第三方 stdout、stderr，也不采集 GPU Stage 的通用日志；现有 Node Agent Docker 尾读不变。

- 只发送固定生命周期（启动入口、开始退出）、请求结束状态、Worker 满载。字段限组件、固定事件、白名单结果码和有界耗时；服务名也是固定值。「进入启动流程」不是模型就绪。不会发送自由文本、原始 request/trace/session ID、音频/Base64、转写、提示词、工具参数、请求头、凭据、URL 或供应商响应。既有通用容器日志未接入，仍需单独管理轮转。
- GPU Stage 单独记录开始启动、Python 观察到的退出，以及固定失败代码 `stage_nonzero_exit` / `stage_uncaught_error`。不会发送异常正文、退出码原值或堆栈。进程启动不代表就绪，SIGKILL / 主机掉电无法补报进程退出。
- `stage.routable` 是 Head 的私有就绪查询看到 GPU Stage 已附着、心跳新鲜并实际可路由后才发出的阶段级事件；等待 Head 预热完成，排除本地 CPU 适配器，同一阶段可路由期间不重复发送。没有就绪查询就没有这条日志；这不是逐副本证明，也不是生成/模型准确性探测。
- `stage.restarted` 只在容器私有 `/run/omniduplex-otel` 的上次启动标记仍在时记录，证实该 Stage 进程在同一容器内再次启动；新建/重建容器或标记不可读时只报启动，既不猜重启原因，也不补写上一次退出。
- 使用显式开启的独立 SDK 日志管线，不挂载 Python 全局日志处理器。每进程每组件最多缓冲 256 条，每批 32 条，速率约 20 条/秒（突发 40 条），超出会丢弃；发送异步，Collector 未运行不影响推理或网关。该管线不作为审计或计费数据源。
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

使用模板中的全部 processor 定义：沿用已有固定 scope、component、body 白名单和属性裁剪；不会把其他应用的任意 stdout 或原始会话内容传给 Loki。Exporter 基础地址是 `/otlp` 而非 `/otlp/v1/logs`，Collector 自动追加 `/v1/logs`。不要使用 `/loki/api/v1/push` 接收 OTLP 请求。模板用兼容已有 Collector 版本的 `otlphttp` 类型；若所部署新版仅接受 `otlp_http` 类型，同时修改 exporter 定义和 pipeline 中的引用，再验证配置。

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
| `omniduplex_node` | 可选的 Collector 运维标签（structured metadata），Native 当前不发送节点/实例标识 |

实际 Native 资源只有 `service.name` 与 `omniduplex.component`。同名服务分布于不同节点时，不能仅凭服务名区分节点。若有**每个可信采集入口只对应一台推理主机**的架构，可以启用模板中 `transform/native_logs` resource statement 的注释示例 `set(attributes["omniduplex.node"], "gpu-node-a")`，在白名单裁剪之后由该节点 Collector 赋予安全的运维别名。共享接收器不能将同一节点别名强加给来自多台主机的日志；未配置时仪表盘显示 —。不要索引 session、request、用户、IP、容器 ID、耗时或供应商错误正文。

Grafana Explore 可先执行以下查询确认有数据：

```logql
{service_name=~"omniduplex-(head|asr-api|llm-api|tts-api|stage-(asr|judge|llm|talker|code2wav))"}
{service_name="omniduplex-tts-api"} | severity_text=~"WARN|ERROR"
{service_name="omniduplex-head"} | omniduplex_event="stage.routable"
```

逐条执行而非合并为单条 LogQL。无需 `| json`：事件 Body 本身即日志文本，其他属性由 Loki 原生 OTLP 持久化为结构化元数据（点号会变为下划线）。按已知节点查询时可追加 `| omniduplex_node="gpu-node-a"`。现有安全 Logs 不包含普通 Python/stdout、完整 provider 报错、session/request ID 或音频内容；如需逐轮供应商失败详情，仍应查对应 Worker 的脱敏容器日志，不能假定 Loki 内已有这些正文。

### 5. Grafana 导入仪表盘

仓库保存 [OmniDuplex · Loki 日志 JSON](../deploy/otel/grafana/omniduplex-loki.json)，采用用户现有参考日志表相同的 Grafana 13.3 v2 dashboard 格式（无额外脚本，非 OmniDuplex Console UI）。操作：

1. Grafana 的 Connections → Data sources → Loki，URL 填 Loki 的查询基础地址（如 `http://loki:3100`，不要追加写入 API），配置查询凭据及同一租户，Save & test。
2. Dashboards → New → Import，导入 `deploy/otel/grafana/omniduplex-loki.json`，选择顶部 Loki 数据源变量；若使用旧版 Grafana 不支持 v2 schema，则先按现网升级规范操作，不将旧版兼容性当作已测。
3. 默认北京时间当天、每 30 秒刷新；服务、日志级别和事件可多选，节点/正文关键词输入后按 Enter。留空不过滤；关键词仅匹配原始安全日志正文，不输入反引号。可展开日志单元格查看完整文本及追加的真实结果、耗时、Stage、固定错误码。字段无值显示 —，分页仅针对本次查询返回的最多 1000 条，超过时缩小时间范围或增加筛选，分页不会直接查剩余历史。
4. 在已接通的测试环境内执行一次正常实际 ASR/LLM/TTS 请求，核对对应 API Worker 的 `request.finished` 事件（若测试的是 Native GPU 路径，则看对应实际已发送的安全事件）。等待异步批次（通常数秒）后，在 Loki Explore 与 Dashboard 中都能找到相同时间范围的事件、固定服务名及真实级别。没有数据时先确认当前容器已开启 Logs、Collector 接收入口收到 HTTP POST、出口 Loki 地址和租户正确、查询时间及服务匹配。不要将仅 HTTP 200 或导入 JSON 成功当作已入库。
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
python3 .agents/skills/omniduplex-loki-diagnostics/scripts/query.py --service tts-api --level WARN --minutes 15
```

优先使用用户自行授权的 Grafana 专用、可撤销且有到期时间的只读 Service Account token，经现有 HTTPS 数据源代理查询指定 Loki 源；或使用私有 Loki／受保护的专用只读 HTTPS 入口。具体操作、UID 与变量、可选 POSIX 0600 私有 JSON 文件、查询界限和判读规则见 Skill。凭据不属于部署 `.env.pipeline`，不要复用 Collector 写入 token，也不要将查询 Token 粘贴到聊天或提交 Git。Skill 不创建账号、不开放端口、不自动获得网络或秘密访问权限。

仅查询 Native 固定安全事件（不包括原始 stdout、供应商错误全文或请求/会话 ID）；一条有界 GET，不写日志、不访问其他服务或租户。配置和权限未就绪时报告阻塞，不把空查询当作无故障，不以真实秘密做测试。在开发环境执行 `python3 -m unittest discover -s tests -p test_loki_diagnostics.py -v` 验证回环模拟 Loki/Grafana API、认证、文件权限、数据裁剪和异常处理，无实际 Loki 访问。

## 验证

使用仓库锁定的 CPU 测试依赖和日志 SDK，所有请求仅指向本地模拟端点。若有实际 Collector binary，可设置 `OTELCOL_BINARY=/usr/local/bin/otelcol-contrib` 运行可选的本机接收测试和新 Loki 导出模板配置验证；未设置时跳过实际 Collector：

```sh
PYTHONPATH=plugins python -m unittest discover -s tests -p 'test_otel_logs*.py' -v
PYTHONPATH=plugins python -m unittest discover -s tests -p 'test_api_*.py' -v
PYTHONPATH=plugins python -m unittest discover -s tests -p test_request_trace.py -v
PYTHONPATH=plugins python -m unittest discover -s tests -p test_stage_timing.py -v
```

日志开启时只允许 /v1/logs，明确配置的 Collector Header 只出现在该请求的传输层；旧 Trace/Metrics 环境设置不得引发相应 exporter 构造或泄露；Head、GPU Stage、各 API Worker 生命周期及终态日志照常。关闭开关时不初始化日志管线。检查 Console Playground/会话记录仍显示自身 Trace、性能统计和请求关联，/status 内部计数保持正常；真实 GPU 与授权 Collector 联调需单独验收。本方案不配置 Elasticsearch、Console 历史日志页或新的监控采集功能。
