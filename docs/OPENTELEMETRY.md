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
标准环境变量 OTEL_EXPORTER_OTLP_HEADERS 用于接入鉴权，真实凭证不可提交。

接收器须配置 OTLP/HTTP 4318 的 traces 和 metrics pipeline。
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
