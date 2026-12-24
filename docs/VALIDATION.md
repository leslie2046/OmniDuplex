# 推理验收与会话行为

### 会话设置

Native Cascade 设置页支持原生 Semantic VAD 灵敏度及语音打断策略，设置在重新连接后生效。构建时对固定上游版本应用最小 listen_only 兼容补丁（turn_detection.py、session/runner.py、session/emitter.py），支持 semantic_vad + interrupt_response=false + overlap_policy=listen_only。原生 Smart Turn 继续自动提交；播放期间的语音保留，待当前播报完成和最终 playback.ack 后处理。WebUI 按已播完音频包对应的服务端累计时长确认 ACK；延迟提交前保留上一轮 assistant 历史位置，避免 ACK 被判定过期；生成结束不等于播放结束。手动取消仍可用。该实现不是未经修改的官方 Runtime，尚待真实 GPU 回归。更新此功能必须重建后端镜像。WebUI 不再展示业务上下文与初始历史 JSON 输入框；保留底层协议能力。Streaming ASR 仍待原生增量音频模型接口，不将提交后转写标记为已实现。

### 原生流式 ASR 独立验证（实验性）

新增 [Qwen3ASRRealtimeGeneration 验证与实验性集成](../REALTIME_ASR.md)。正式 unified/stages Compose 强制 OMNI_STREAMING_ASR=0，避免旧 .env.pipeline 或 shell 中的 1 意外启动实验路径。此前实验集成访问 Headless OmniStageModelConfig.hf_config 导致 Head 初始化失败；该集成冻结，独立 ASR 测试脚本保留。

### 自动化验收

本地前端和 Python 语法检查：

```sh
sh scripts/_test-native.sh --frontend-only
```

使用已构建镜像执行后端单元测试（无 GPU）：

```sh
OMNI_TEST_IMAGE=testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native sh scripts/_test-native.sh
```

真实 GPU 服务启动后，用独立 Realtime 客户端验证文本轮次和会话更新（需安装 Python websockets）：

```sh
python3 scripts/native-smoke.py
# 测试音频、首包延迟及提交前 ASR 转写
python3 scripts/native-smoke.py --wav sample-16k.wav --require-streaming-asr
```

第二条严格流式 ASR 验收目前预期尚不能通过；不得用提交后的转写替代。当前上游固定版本的 Cascade 是 turn-commit-only，Qwen3-ASR 尚未接入该 Runtime 的实时增量音频/转写通道。需要上游原生支持或明确设计新的模型适配，不能伪造 partial 事件。

### 验证标准

- 单卡 L20 上 native4 的 Qwen3.5-9B BF16 搭配 1.7B Judge 曾报告成功启动，Code2Wav 显存预算为 3%。升级到 Qwen3.5-4B Judge 后需重新实测。
- 启动和导入检查不能代替真实语音、协议及模型兼容性测试。
- 记录 TTFT、TTFA、ASR partial/final 延迟、打断至停止播放延迟、工具成功率、音频连续性，区分收到首音频包与实际首播。
- 实现后将对应部分移入已有功能；实测通过后再标记验收完成。

## 2.0 验证矩阵

仅在隔离测试实例执行破坏性用例。所有客户端经统一网关。记录源码 SHA、镜像摘要、构建标签、运行包版本、补丁、GPU、Profile、模型版本、并发上限及匿名化会话 ID。先对现有两个 Profile 各自运行 ps 和 verify，并执行真实音频往返。

| 用例 | 操作 | 通过条件 |
| --- | --- | --- |
| 同代重注册 | 排空后逐个重启 ASR、Judge、LLM、Talker、Code2Wav | 保存前后容器 ID、进程启动时间、GPU PID、权重加载日志、路由快照。仅目标变化，恢复后完成两轮有声应答。 |
| 入口与 Master | 分别中断会话入口及 Master，记录旧 Worker 存活、连接和新代注册 | 前者要求模型 PID 不变且无重载，旧请求回收。后者若只能整代恢复，记录限制并保留保护。禁止用显存总量单独判断。 |
| 混合会话 | 确认可用容量至少为两路后，交错本地与 API 音频，使用不同音色和提示词，交换取消方，覆盖 listen_only、allow_overlap、增量 TTS、纯文本及工具续推 | 核对两路共用的四种副本 ID、实际后端、首末帧及取消记录。无串音、串历史、迟到帧或误取消。单路容量下只验证拒绝。 |
| 共享资源竞争 | 两个网关同时抢最后一个 Talker 名额，注入握手失败、重复关闭和心跳过期 | 仅一个预留成功，超时回收且不重复释放。单独停本地 LLM 后 API 仍能接入。 |
| 网关等价 | 回放浏览器票据、SDK、撤权、ASR 路由确认、MCP、播放反馈及 Trace，注入伪造路由头、过期票据和配置滞后 | 无越权、无内部字段泄漏、无错误改派，事件顺序及结束原因可核对，撤权时限不劣于原有约定。 |

性能对照使用相同音频、静音、模型与并发梯度，经旧 Relay 和新 Gateway 分组回放。预热排除，按组报告样本数、失败率、P50/P95/P99、CPU、显存和队列。客户端从最终 transcript 到首文本、首音频包分别计算直连客户端观测延迟（不作为 Gateway TTFT、TTFA），另记用户停说到首播及打断到停播。用同一 Trace 关联，跨机时钟未校准不得报告单向延迟。建议同机门槛为转发 P95 ≤ 1 ms、P99 ≤ 3 ms，TTFA 和打断 P95 相对旧路径增量各 ≤ 5 ms。缺少采样或未达标则保持旧入口。

## 双会话取消检查

在独占测试环境中确认 Gateway、Head 和共享 Stage 都允许至少两路会话，先跑通串行 smoke。下面的命令不会修改容量，可能产生两次托管 API 调用费用。可在末尾追加 16 kHz 单声道 PCM16 WAV，建议用能引出较长回答的问题。

```sh
sh scripts/pipeline.sh cascade smoke --isolation
```

按提示输入本地和 API 应用 Key。两路连接就绪后发送相同语音，第一组在本地首包后取消本地，第二组交换取消方。每组要求取消方返回已取消的 response.done，对端在取消发出前已请求生成，之后仍收到音频并正常完成。脚本同时检查完整响应的 Stage 指标、API Worker 接收增量为 1、容器及 GPU PID 稳定。第一组失败即停止。若对端过早结束，报告标为 CHECK，需检查时间线，不能据此认定发生了误取消。

临时目录保存问题、各路回复或部分音频及 report.json，可能包含对话内容，请按测试数据管理。client 内的事件时间为同一组客户端进程的单调时钟纳秒值。直接观测的 ttft_ms 和 ttfa_ms 从最终非空输入转写事件算到首个非空文本（含输出音频转写）和音频包，来源标记为 Native/客户端而非 Gateway。缺少起点或事件倒序时省略对应值。该时间不含实际设备播放。组间不比较绝对时钟。

通过只说明上述交错场景有观测证据。取消方可能在取消前已完成 LLM 生成，不能由此推断供应商已停止计费。按下节继续验证工具续推、终态后的迟到帧及容量竞争。

## P3 并发隔离

在独占测试环境中，按[共享全级联配置](DEPLOYMENT.md#cascade_shared)选择与当前容量匹配的检查。以下两条命令使用不同的容量条件。脚本不会修改服务配置。

| 条件 | 命令 | 预期 |
| --- | --- | --- |
| 共享上限为 1，平台总上限不限或大于 1 | `sh scripts/pipeline.sh cascade smoke --single-slot` | 本地和 API 轮流保持连接，对端收到 capacity_exhausted 和 1013。首个连接关闭后对端能占用名额。无需 WAV，不发起生成。 |
| 平台和共享上限均允许至少两路 | `sh scripts/pipeline.sh cascade smoke --p3` | 纯文本双路工具续推通过，再执行两组双向语音取消。正常完成预计四次 API 生成，可能计费。可追加 WAV。 |

使用两套只供测试的应用，允许客户端工具、文本输出及音色参数，关闭与探针无关的 MCP。两路均完成 isolation_probe 调用后，脚本分别提供随机校验码。续轮必须只返回本会话的值，两轮都须有对应 LLM 路由证据。模型未按要求调用或复述也会失败，需查看报告区分原因。语音使用 Vivian、Ryan 和不同指令，交换 listen_only 与 barge_in_on_speech 设置，在终态后继续监听 500 ms。网关对取消、已结束或已替换的响应过滤流式输出，按连接维护工具归属。每连接最多记录 4096 个响应 ID 和 4096 个调用 ID，跨轮复用这些 ID 会拒绝处理。

CI 在 PostgreSQL 上通过两个独立连接池争抢同一地址的最后一个名额，覆盖心跳过期、过期后续租、重复关闭、握手失败与重新准入。测试仅替换供应商绑定解析。现场仍需核对实际副本、回听 WAV、检查多轮历史，使用真实播放和连续麦克风输入验证重叠说话、增量合成及打断。显式 commit、手动取消和有限观察窗口不能替代这些验证。按能力在本地 LLM 离线时独立调度 API 归入 P4。
