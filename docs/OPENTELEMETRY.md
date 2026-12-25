# OmniDuplex OpenTelemetry Logs

OmniDuplex 的外部 OpenTelemetry 出口仅采集 **Logs**。项目不初始化或导出 OTEL Trace、Metrics，不再通过 Head/ASR/LLM Worker 私有 RPC 注入或处理 OTEL traceparent，也不会向 Collector 的 /v1/traces 或 /v1/metrics 发送项目遥测。

Console 的会话、响应性能、Token、MCP 调用、客户端首播和原生 StageTiming/request trace 元数据依然由自身 PostgreSQL 保存和查询，与 OTEL 开关及 Collector 完全独立。禁用日志不影响平台自己的 Trace；保留 Node Agent 资源采集、API Worker 内部准入计数及请求局部观测。Worker 进程级 limit/active/available/accepted/rejected/released 仍可通过私有 /status 或 [api-status](API_LLM.md) 查询；不再导出独立外部进程时序、跨进程 RPC Span 或阶段直方图，不能声称当前 Console 已完整覆盖这些信号。

## 启用与升级

部署配置仅需复用 .env.pipeline 中的两项（默认关闭）：

```dotenv
OMNI_OTEL_ENABLED=1
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
```

无新环境变量。此开关语义从原 Trace/Metrics/Logs 总开关变为仅 Logs，仍使用 OTLP HTTP/protobuf（固定协议）。日志请求在基础地址追加 /v1/logs，带路径的地址如 https://collector.example/otlp 对应 /otlp/v1/logs。Stages 宿主机网络可使用 http://127.0.0.1:4318；Unified bridge 网络使用 http://host.docker.internal:4318，Collector 须配置相应可信监听地址。HTTPS 校验 CA，定制部署可继承已有标准 OTEL_EXPORTER_OTLP_CERTIFICATE。

**移除项目环境变量：** OMNI_OTEL_SERVICE_NAME、OMNI_OTEL_SAMPLE_RATIO、OMNI_OTEL_INCLUDE_REQUEST_ID、OTEL_EXPORTER_OTLP_HEADERS；这些旧配置不再传入 Native 容器，删除 .env.pipeline 中的遗留项即可。日志服务名仍为固定组件名；原 Trace 采样、请求 ID、通用头部和服务名自定义不再适用。其他进程的 OTel 配置不由 OmniDuplex 管理。

使用现有 Native 构建流程构建新镜像，按实例维护/排空后协调重建对应 Head、GPU Stage 和 API Worker（共用该镜像）。旧镜像仍可能导出旧 Trace/Metrics，升级前核查依赖这些指标的 Grafana/Prometheus/Tempo 告警；外部历史数据不删除、不迁入 Console。无数据库迁移，不需要仅为此项更新 Console API/Web；本次不部署。

## 安全日志范围

覆盖 Cascade/AURA Head、ASR/Judge/LLM/Talker/Code2Wav 原生 GPU Stage（AURA 无独立 Judge），以及已启用的 ASR、LLM、TTS API Worker。不接 Console/WebUI/Node Agent/第三方 stdout、stderr，也不采集 GPU Stage 的通用日志；现有 Node Agent Docker 尾读不变。

- 只发送固定生命周期（启动入口、开始退出）、请求结束状态、Worker 满载。字段限组件、固定事件、白名单结果码和有界耗时；服务名也是固定值。「进入启动流程」不是模型就绪。不会发送自由文本、原始 request/trace/session ID、音频/Base64、转写、提示词、工具参数、请求头、凭据、URL 或供应商响应。既有通用容器日志未接入，仍需单独管理轮转。
- GPU Stage 单独记录开始启动、Python 观察到的退出，以及固定失败代码 `stage_nonzero_exit` / `stage_uncaught_error`。不会发送异常正文、退出码原值或堆栈。进程启动不代表就绪，SIGKILL / 主机掉电无法补报进程退出。
- `stage.routable` 是 Head 的私有就绪查询看到 GPU Stage 已附着、心跳新鲜并实际可路由后才发出的阶段级事件；等待 Head 预热完成，排除本地 CPU 适配器，同一阶段可路由期间不重复发送。没有就绪查询就没有这条日志；这不是逐副本证明，也不是生成/模型准确性探测。
- `stage.restarted` 只在容器私有 `/run/omniduplex-otel` 的上次启动标记仍在时记录，证实该 Stage 进程在同一容器内再次启动；新建/重建容器或标记不可读时只报启动，既不猜重启原因，也不补写上一次退出。
- 使用显式开启的独立 SDK 日志管线，不挂载 Python 全局日志处理器。每进程每组件最多缓冲 256 条，每批 32 条，速率约 20 条/秒（突发 40 条），超出会丢弃；发送异步，Collector 未运行不影响推理或网关。该管线不作为审计或计费数据源。
- 支持运维配置的 HTTP/HTTPS Collector 基础地址；私网 HTTP 只用于可信网络，跨主机优先 HTTPS 并校验证书。Logs 不跟随重定向、不走代理、不转发通用或信号专用的认证头，也不复用客户端私钥。如果现有远程接收器对所有信号强制要求认证头，请使用同机或可信私网入口的 Collector 接收，再由该 Collector 配置下游认证；不要为接 Logs 关闭已有认证。若接收端拒绝 Logs，推理继续；不能把失败导出当作日志已送达。

**已有 Collector：** 把样例中的 filter/native_logs、transform/native_logs、batch/native_logs、file/native_logs 与 logs/native 合并进去，使用已有 OTLP/HTTP receiver。只有确认所有生产者已切换且相关 traces/metrics pipelines 不被其他服务使用时才移除旧 pipeline；不要额外启动占用同一端口的 receiver，也不要直接覆盖现网配置。

**没有 Collector：** deploy/otel/native-logs.yaml 是独立本机试运行样例，仅监听回环4318并输出安全日志 JSONL，不接收 Trace、Metrics。按宿主机策略创建只有 Collector 用户可访问的输出目录 /var/lib/omniduplex/otel（或直接在 YAML 中设定私有路径），再执行：

```sh
otelcol-contrib validate --config deploy/otel/native-logs.yaml
otelcol-contrib --config deploy/otel/native-logs.yaml
```

样例每16 MiB轮转并最多保留3份轮转文件；轮转文件7天是轮转清理条件，不是按条准时到期，当前文件和低日志量场景需额外托管清理。为日志目录设置单独的磁盘限额和磁盘告警。不要把文件导出当强一致归档：限流、网络故障或进程退出时允许丢失。

## 验证

使用仓库锁定的 CPU 测试依赖和日志 SDK，所有请求仅指向本地模拟端点：

```sh
PYTHONPATH=plugins python -m unittest discover -s tests -p 'test_otel_logs*.py' -v
PYTHONPATH=plugins python -m unittest discover -s tests -p 'test_api_*.py' -v
PYTHONPATH=plugins python -m unittest discover -s tests -p test_request_trace.py -v
PYTHONPATH=plugins python -m unittest discover -s tests -p test_stage_timing.py -v
```

日志开启时只允许 /v1/logs，旧 Trace/Metrics 环境设置不得引发 exporter 构造或泄露；Head、GPU Stage、各 API Worker 生命周期及终态日志照常。关闭开关时不初始化日志管线。检查 Console Playground/会话记录仍显示自身 Trace、性能统计和请求关联，/status 内部计数保持正常；真实 GPU 与授权 Collector 联调需单独验收。本方案不配置 Elasticsearch、Console 历史日志页或新的监控采集功能。
