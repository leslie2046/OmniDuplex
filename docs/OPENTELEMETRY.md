# OmniDuplex OpenTelemetry（原生 Cascade）

OpenTelemetry 默认关闭，仅 head/API 进程初始化 Python SDK，复用已有的
StageTiming 数据。请求结束或会话清理时批量生成 Trace；热路径不执行 OTLP
网络请求。Worker 不生成重复 Trace；模型、vLLM-Omni 调度器无需修改。

## 启用

构建并部署含新 OpenTelemetry 依赖的镜像，在 .env.pipeline 中启用：

~~~dotenv
OMNI_OTEL_ENABLED=1
OMNI_OTEL_SAMPLE_RATIO=1
OMNI_OTEL_SERVICE_NAME=omniduplex-head
OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:4318
~~~

Stages 使用宿主机网络，地址可写 http://127.0.0.1:4318。
Unified 使用 bridge 网络；宿主机 Collector 应填写
http://host.docker.internal:4318，并保证 Collector 监听容器可访问的地址。
标准环境变量 OTEL_EXPORTER_OTLP_HEADERS 仍用于 Trace/Metrics 鉴权；Logs 不读取这些请求头，认证部署见下方。真实凭证不可提交。

接收器须配置 OTLP/HTTP 的 traces/metrics pipeline；分阶段部署接收安全日志时追加 logs pipeline，不替换已有两条管线。
Trace 可交给 Tempo / Jaeger，metrics 可通过 Collector 输出到 Prometheus。
本项目**不包含** Collector、Tempo、Jaeger 或 Grafana 实例，
也不暴露内置 /metrics 端点。

按照原有方式执行：

~~~bash
sh scripts/pipeline.sh build
sh scripts/pipeline.sh cascade_judge_9b start
# 或按当前 profile 使用 unified.sh start
sh scripts/_test-native.sh
~~~

首次启用需要重新构建镜像并重启 head。Stages 模式必须按照已有的
stop/start 协调流程重启 head，不要在模型工作时单独重启 head。

## 遥测定义

- omniduplex.request 是每个 native Cascade request 的根 Span。
- omniduplex.stage.asr / response_judge / llm / talker / code2wav
  是 head 所观测的阶段区间，不是 GPU kernel 精确执行时间。
- first_output / raw_terminal / first_codec_frame /
  last_codec_frame / codec_receive 是实际观测到的事件；缺失数据不补零。
- omniduplex.stage.first_output 与
  omniduplex.stage.observed_duration 是从 stage 提交时间起算的毫秒数。
- omniduplex.turn.asr_to_first_text、omniduplex.turn.asr_to_first_pcm
  是 ASR 完成到服务端首次可见 LLM 文本或 Code2Wav PCM 的时间，
  不等于 WebUI 从 ASR 完成到客户端接收事件计算的 TTFT/TTFA。
- omniduplex.handoff.llm_to_talker 是 LLM 首次输出到 Talker 提交的间隔，
  可能包含“累积成句再触发 TTS”的时间，不应全部当作排队。
- omniduplex.llm.tokens 包括输入/输出 Token 数量。
- 延迟直方图使用显式毫秒分桶（5 ms 至 60 s），Token 使用独立分桶；
  Trace 采样关闭时 Metrics 仍继续累计。
- omniduplex.mcp.duration 单位 ms，按 operation/outcome 区分成功、工具错误、异常与取消；MCP list/call span 独立存在，
  尚未通过上下文传播绑定至相应 Cascade request。
- omniduplex.requests 记录退休/清理的 request 次数。对未观测到完成
  的阶段标记 complete=false；不会虚构最后输出或 finish 时间。

单次请求的 stage 时钟由 head 的 perf_counter 与 wall-clock 锚点重建。
不需要浏览器与 GPU worker 之间的时钟同步。

隐私默认：不导出原始输入、ASR 转写、提示词、音频、工具参数、URL、
访问令牌或 request ID。只有显式设置
OMNI_OTEL_INCLUDE_REQUEST_ID=1 才导出原始 request ID；
它可能包含会话标识，生产环境建议保持关闭。
OMNI_OTEL_SAMPLE_RATIO 范围 0～1，控制 Trace 采样；
metrics 无论采样率如何都会累计。

## 检查

容器日志应出现 "OmniDuplex OTLP HTTP trace/metric export enabled"。
在 Tempo/Jaeger 按 service.name=omniduplex-head 查询。
如无数据，先检查 Collector OTLP/HTTP 接收器、网络可达性和导出器日志。


## 无 GPU 回归测试

安装与镜像相同范围的 OpenTelemetry SDK 后运行（不连接 Collector）：

~~~bash
PYTHONPATH=plugins python3 -m unittest discover -s tests -p test_telemetry.py -v
~~~

测试使用真实 SDK 内存 Span Exporter 和 Metric Reader，验证父子 Span、采样关闭仍有 Metrics、部分 Stage 数据及 MCP 错误/取消。真实 Collector 的 OTLP HTTP 导出仍需部署验收。

## 与 Console 的关系

OTEL 是可选的外部遥测出口，默认关闭。Console 的会话、响应指标、工具跨度和内部 Trace 由其 PostgreSQL 独立保存及查询；不需要部署 Collector 或 Tempo，且不受 OMNI_OTEL_SAMPLE_RATIO 影响。启用 OTEL 时按上文配置标准 OTLP Collector。主机即时资源状态来自 [Node Agent](DEPLOYMENT.md#node-agent)。参见 [Console 观测说明](CONSOLE.md)。

## 原生分阶段部署：可选 OTLP Logs

日志与 Trace/Metrics 是独立信号，共用已有 `OMNI_OTEL_ENABLED` 开关及 `OTEL_EXPORTER_OTLP_ENDPOINT` 基础地址，默认关闭。对于带路径的基础地址，如 `https://collector.example/otlp`，日志发往 `https://collector.example/otlp/v1/logs`。覆盖以宿主机网络运行的 Cascade/AURA Head、ASR/Judge/LLM/Talker/Code2Wav 原生 GPU Stage（AURA 无独立 Judge），以及已启用的 ASR、LLM、TTS API Worker。不接 Console/WebUI/Node Agent/第三方 stdout、stderr，也不采集 GPU Stage 的通用日志；现有 Node Agent Docker 尾读不变。

- 只发送固定生命周期（启动入口、开始退出）、请求结束状态、Worker 满载。字段限组件、固定事件、白名单结果码和有界耗时；服务名也是固定值。「进入启动流程」不是模型就绪。不会发送自由文本、原始 request/trace/session ID、音频/Base64、转写、提示词、工具参数、请求头、凭据、URL 或供应商响应。既有通用容器日志未接入，仍需单独管理轮转。
- GPU Stage 单独记录开始启动、Python 观察到的退出，以及固定失败代码 `stage_nonzero_exit` / `stage_uncaught_error`。不会发送异常正文、退出码原值或堆栈。进程启动不代表就绪，SIGKILL / 主机掉电无法补报进程退出。
- `stage.routable` 是 Head 的私有就绪查询看到 GPU Stage 已附着、心跳新鲜并实际可路由后才发出的阶段级事件；等待 Head 预热完成，排除本地 CPU 适配器，同一阶段可路由期间不重复发送。没有就绪查询就没有这条日志；这不是逐副本证明，也不是生成/模型准确性探测。
- `stage.restarted` 只在容器私有 `/run/omniduplex-otel` 的上次启动标记仍在时记录，证实该 Stage 进程在同一容器内再次启动；新建/重建容器或标记不可读时只报启动，既不猜重启原因，也不补写上一次退出。
- 使用显式开启的独立 SDK 日志管线，不挂载 Python 全局日志处理器。每进程每组件最多缓冲 256 条，每批 32 条，速率约 20 条/秒（突发 40 条），超出会丢弃；发送异步，Collector 未运行不影响推理或网关。该管线不作为审计或计费数据源。
- 支持运维配置的 HTTP/HTTPS Collector 基础地址；私网 HTTP 只用于可信网络，跨主机优先 HTTPS 并校验证书。Logs 不跟随重定向、不走代理、不转发通用或信号专用的认证头，也不复用客户端私钥。如果现有远程接收器对所有信号强制要求认证头，请使用同机或可信私网入口的 Collector 接收，再由该 Collector 配置下游认证；不要为接 Logs 关闭已有认证。若接收端拒绝 Logs，推理继续，Trace/Metrics 的既有配置不变。

**已有 Collector：** 在原配置中保留现有 traces/metrics pipeline 和导出目标。把样例中的 `filter/native_logs`、`transform/native_logs`、`batch/native_logs`、`file/native_logs` 与 `logs/native` 合并进去；`logs/native` 的 receiver 指向现有 OTLP/HTTP receiver，内存限制沿用现有配置。不要额外启动占用同一端口的 receiver，也不要用样例替换原配置。

**没有 Collector：** `deploy/otel/native-logs.yaml` 是独立本机试运行样例（Contrib 0.145.0 已验证），监听回环 4318，Logs 输出 JSONL，Trace/Metrics 仅显示接收计数以供检查，不是现有后端的替代。按宿主机策略创建只有 Collector 用户可访问的输出目录 `/var/lib/omniduplex/otel`（或直接在 YAML 中设定私有路径），再执行：

```sh
otelcol-contrib validate --config deploy/otel/native-logs.yaml
otelcol-contrib --config deploy/otel/native-logs.yaml
```

部署包含本变更的 Native 镜像，并在 `.env.pipeline` 中设 `OMNI_OTEL_ENABLED=1` 和现有 `OTEL_EXPORTER_OTLP_ENDPOINT` 基础地址，走实例维护排空和重建；无需日志专用的开关或地址。运行一条合成测试请求，并查看日志中的 `omniduplex.event` 与 `omniduplex.component`；不要使用真实客户音频或文本。关闭总开关并重建会同时停止 Logs 和已有遥测。本方案不配置 Elasticsearch、Console 历史日志页或现网部署。

样例每 16 MiB 轮转并最多保留 3 份轮转文件；轮转文件的 7 天是轮转清理条件，不是按条准时到期，当前文件和低日志量场景需额外托管清理。为日志目录设置单独的磁盘限额和磁盘告警。不要把文件导出作为强一致归档：限流、网络故障或进程退出时允许丢失。
