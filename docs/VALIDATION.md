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

## Realtime 系统级黑盒自动验收

独立入口 `python scripts/realtime-acceptance.py` 通过 SDK 应用 Key 连接 **Console Gateway**（不是 Native Head 直连）。无需 GPU、Docker 或数据库管理权限即可在另一台机器上启动测试客户端，也不需要额外的 AI 判分器。保留上述 Native、MiniCPM-o 以及共享 Stage 专项工具，不以此入口替代独立的真实 GPU、混合模型路由、资源和物理播放验证。

### 三层执行环境

1. **Offline**：CI 和本地 unittest 启动临时 loopback WebSocket fixture，模拟成功、乱序、错误答案、鉴权失败、迟到帧、超时、连接释放等，验证判分器本身。这不验证实际 Gateway 或模型。
2. **Staging**：操作者提供隔离的测试 Gateway，优先使用可控、无副作用的测试后端。脚本不创建应用、不部署 stub、不替操作者验证供应商是否真的被替换；`--mode staging` 是操作者声明，不保证免费。
3. **Live 模型测试**：操作者提供独占测试应用，实际使用其 ASR/LLM/TTS 绑定，文本、语音及客户端工具续推专项均可能产生实际模型调用；API LLM 可能计费。禁止自动对生产或未知目标运行。显式授权目标与费用预算后才执行。脚本不创建/修改 API Key 或容量，不启动/重启服务，不调用管理接口。

### 前置条件及命令

推荐使用[两个测试程序共享的 .env.test](REALTIME_TEST_CONFIG.md)，配置一次后只需运行
`python scripts/realtime-acceptance.py`。以下显式 CLI 为高级模式，保留原有行为，
不读取配置文件；因此不会误用已有授权和 Key。

Python 3.11+，安装 `websockets==16.0`。使用全级联 `cascade` 测试应用，**不配置任何 MCP、云端或其他外部副作用工具**，允许文本模态、显式手动生成、至少一轮历史。建议测试专用低成本模型、短回复输出上限、供应商限额及独立资源；普通真实应用可能因系统提示词/历史设置导致答案不符合探针预期，报告模型行为失败不是协议错误。默认 smoke 及 concurrency 至少保留 2 个会话名额，容量专项则是专用 Gateway/Head/Stage 上限 1 的环境。不要变更真实部署的容量来满足测试。

先列出并预览执行计划，不需要 Key，也不会发请求：

```sh
python -m pip install 'websockets==16.0'
python scripts/realtime-acceptance.py --list
python scripts/realtime-acceptance.py --dry-run
python -m unittest discover -s tests -p test_realtime_acceptance.py -v
```

实际运行时，通过执行环境已有 secret 注入 `OD_REALTIME_TEST_API_KEY`。例如本地 bash 临时输入（关闭 shell trace，避免 Key 写入 shell 历史、仓库、CI 工件、报告或聊天）：

```bash
set +x
read -rsp '专用测试应用 API Key: ' OD_REALTIME_TEST_API_KEY; echo
export OD_REALTIME_TEST_API_KEY
python scripts/realtime-acceptance.py \
  --url 'wss://<test-gateway>/v1/realtime' \
  --mode staging --confirm-test-target --suite smoke
result=$?
unset OD_REALTIME_TEST_API_KEY
echo "exit code: $result"
```

将 `<test-gateway>` 替换为已经授权的测试域名。真实模型测试将 `--mode staging` 改为 `--mode live`。仅允许 WSS（TLS 验证保持开启），明文 WS 仅 `127.0.0.1` / `::1`，禁止 URL 内嵌用户信息或 Key，禁止自动跟随重定向和环境代理，程序不会自动打印 Key。测试进程读取的此变量不是部署环境变量，不修改任何 Console/Head/Worker 配置。

若收到 `plan_over_budget`，程序不会连接或提交任何输入。报告会给出
`planned_turns` / `max_turns`、`planned_connections` / `max_connections`、`over_budget`
（具体超限字段）及三个为零的实际尝试计数。smoke 选择 N 路时计划轮数为 N+2、连接数为
N+6；例如 N=4 计划 6 轮、10 次连接。确认独立测试环境的容量及费用后，再将
`OD_ACCEPTANCE_MAX_TURNS`、`OD_ACCEPTANCE_MAX_CONNECTIONS` 调至合理值，或者减少
`OD_ACCEPTANCE_PARALLEL`。不要盲目增加预算。可先运行 `OD_TEST_RUN=0 python scripts/realtime-acceptance.py`
检查配置计划（无真实请求），无需发送或打印 Key。

默认 smoke 计划 8 次连接尝试、4 次输入轮生成机会、2 路并发，实际次数记录在报告；默认 smoke 与独立 suite/显式 `--case` 仍遇到失败或阻塞即停止。完整 `full`（无显式 case 覆盖）只允许明确独立的前置条件 BLOCKED 后继续，详见下文；任何套件均不自动重试或重发。用 `--max-turns`、`--max-connections`、`--timeout`（单用例）、`--global-timeout` 设置硬性客户端预算。计数在发送前保留，失败不返还；这些是**客户端尝试预算**，并不是供应商账单、模型内部重试或 Token 费用上限。必须同时依靠测试 App/供应商实际输出和费用限额。提高并发的上限为 8，需显式提高相应预算并确认专用测试目标容量。默认 smoke 无音频上传；选择 protocol 或语音专项才发送固定静音或操作者授权 fixture。

例如仅验证不触发生成的单槽准入和释放：

```sh
python scripts/realtime-acceptance.py \
  --url 'wss://<test-gateway>/v1/realtime' \
  --mode staging --confirm-test-target \
  --suite capacity --expect-capacity 1 --max-turns 0 --max-connections 3
```

正常完成的会话发送 `session.close` 并限时等待 `session.closed`（原因 `client_close`），而不是直接关闭 WebSocket。Native Cascade 可恢复会话的裸断连可能暂留 lease（固定上游默认 30 秒）；收到 close ACK 表示关闭/清理尝试已确认，不能替代服务端清理失败时的实际容量证据。P02 故意触发非法事件的 1008 强制断开，无法发送正常 close，默认 smoke 将该用例放最后，避免这种残留干扰并发；依然要求有限时间内的实际重连。 `--release-wait` 是关闭后等待 Gateway 清理租约的有限时间（默认 2 秒）；未再次准入则报告失败/阻塞，不持续重连探测。

### 当前版本用例与判定

| ID | 检查 | 通过条件 |
| --- | --- | --- |
| P01 | 缺 Key、随机无效 Key、正确 Key | 拒绝无效身份（HTTP 401/403 或 WS 1008），正确身份收到 `session.created` 与 `session.updated`，后者确认文本模态，不以建连即成功替代会话配置 |
| P02 | 未知客户端事件、断开后重连 | 按 Gateway 当前 1008 策略拒绝非法事件，不生成响应；释放后新的会话正常建立 |
| T01 | 算术 + 多轮历史 | 先正确回答 17+25，再准确复述仅首轮提供的随机校验码；通过 canonical item.added ACK、Response 与内容生命周期、增量及终态精确一致；performance 显式订阅且仅文本无音频/工具 |
| C01 | 多连接并发、会话隔离 | 所有会话 ready 后用 barrier 同时提交独立随机码任务；各自准确完成、不同 response ID，且观察到 response.created 至 response.done 的生命周期重叠 |
| C03 | 并发取消及 peer 生存 | 两路均先收到非空文本增量才对一路原 response_id cancel；仅该回复 cancelled、另一路在取消终态后继续输出并完整结束、取消方同连接恢复；证据不足 BLOCKED |
| C02 | 容量拒绝与释放 | 保持实际 N（1–16）个空闲专用会话，第 N+1 个返回 Gateway capacity_exhausted/1013；释放一路后重新准入并保留同组其他连接，不修改服务容量且无推理请求 |
| T02 | 关闭会话后的历史隔离 | 原连接存入挑战并准确回忆；正常关闭后新会话接入，不再提供挑战，必须精确返回 NONE；无重用旧会话 ID |
| R02 | 异常断线、实际容量恢复 | 独立 staging 实际 N（1–16）槽：先持有 N 路并验证真实 capacity_exhausted/1013，随后只异常中断自己的空闲 WS（1006、无 Close ACK）；立即重入，若仍遭 Gateway capacity_exhausted/1013，或未取得 session.created 且精确 Native Head limit=N 的 resource_exhausted，则只在35秒有界观察期后再试一次；其他错误不得当成暂存槽；成功 ACK + close，不主动生成。仅证明客户端可观测恢复，不宣称实际内部租约过期原因 |
| J01（offline） | 文本最终 RJ | 实际 Native TextOverlap/Stage 1，空闲和旧回复 YES/NO、原立即/聆听路径和未知保护。断言单次最终 RJ、无 IJ，NO准确忽略关联输入。 |
| J02（offline） | 音频最终 RJ | 实际重叠保留及 Stage 0→1 或受管 ASR→1：YES 取消旧回复并送一次新请求；NO 恢复旧回复且无新 LLM；旧结束则不取消。提前取消后的输入交回独立提交路径、最终旧回复已结束时的明确 YES/NO gate 行为；不假称真模型运行。 |
| J03（offline） | 流式 partial IJ | 实际 partial gate 和 Stage 1 auxiliary port：KEEP/WAIT 不取消、合法 INTERRUPT，重复、改写、stale、timeout 不夺取旧响应。 |
| J04 | 两种文字上下文最终 RJ 行为 | 仅文本输入＋音频输出且语义策略读回；空闲及已观察到真实旧输出过程中分别输入应答/聆听刺激，检查关联 text_judging、text_released / text_listen / text_interrupt、旧取消或继续输出、正确新回答/无新回复。拒绝未知或仅等待证据；无 ASR 输入事件不证明内部 IJ 未调用（J01 单独证明调用路径）。 |
| V04 | 流式语义打断正负对照 | 用两段不同的授权语音、原 API App 的实际流式 ASR：正例要求旧有声生成仍活跃，同输入提交前 partial 后、整段音频送完前公开 semantic_early_interrupt 取消，继续发送并确认同输入最终转写和新有声回复，禁止迟到旧事件；负例要求匹配参考 partial、旧 PCM 持续超过可观察窗口、同输入/回复恢复事件与旧回复正常结束，不产生额外回复；证据不足 BLOCKED，不推断私有 KEEP 或负例被丢弃的最终文本 |
| S01 | [文字播报](REALTIME_WIRE.md#文字播报)，仅显式选择 | 整段及两片追加各一次，检查请求与响应关联、完整字幕、非静音 PCM 和最终 ACK。记录首音相对提交的顺序。无模型调用判断与听感须另验。 |
| V05 | 同连接连续语音 / SDK 播放回执 | 复用同一 WAV 与标准转写，两次自然 VAD 及独立关联响应；第一轮完整终态后确认最终累计 playback ACK（response/item及样本游标归属），确认后才发送下一轮，两轮无额外回复、无迟到旧输出；不声称物理播放 |
| P03 | 参数/旧协议拒绝 | 合法文本会话回读；显式 legacy 握手拒绝，无效 session.type、24k input、未知内部参数各独立 1008 拒绝，零生成 |
| P04 | 静音及 clear | 确认音频格式和 [VAD readback](REALTIME_WIRE.md) 后以 20ms 帧发送1秒全零 PCM；不得触发起音、提交、ASR 或 response.listen/生成；clear 必须确认，无主动生成 |
| V01 | 固定语音问答 | 经自然 VAD 只提交一次，ASR final 与固定参考按窄归一化精确相符，严格关联与完整 PCM/转写/终态，不能声称自由回答语义准确 |
| V02 | 流式/非流式 ASR | 两套独立应用 Key 配置相同 fixture；流式必须有提交前有效可修订 partial，非流式无 partial，最终转写精确一致，路由身份不由 SDK 证明 |
| V03 | 同连接输出切换 | SDK 空闲文本轮后原连接 session.update 跳转语音输出，回读并生成确定性短语、有效 PCM 和转写，再切回文本只确认配置（不额外生成）；无能力或配置拒绝报告 BLOCKED；不代表播放中切换/语义打断 |
| F01 | 客户端 Function Calling | 初次手动文本响应按会话回读策略校验；语义模式允许仅当前输入/当前会话、无旧响应的 text_judging → text_released → response.created，忽略/取消/异常/错序不能通过，工具结果续答不接受新文本判定；只允许固定无副作用本地探针，准确随机挑战参数和 call_id、工具结果 ACK，独立随机证明续答，完整响应生命周期、一次执行一次续答；不调用 MCP |


`--suite protocol` = P01/P03/P04/P02（0 次主动生成，11 连接）；`smoke` = P01/T01/C01/P02（保持原4轮8连接）；`concurrency` = C01；`capacity` = C02；`voice` = V01/V02/V03（5轮4连接）；`tools` = F01（2轮1连接）；`full` = 已实现且容量前提一致的全部用例（并发2时11轮19连接，不含独立 C02 和未实现项）。`--case T01` 等可单独选择（可重复参数选择多个不同 ID）。仅客户端观察到的生命周期重叠不能证明 GPU 调度实际重叠；若两轮过短不重叠，报告 BLOCKED，不能据此声称容量或 GPU 并发通过。唯一 OD-v2：仅文本回复必须为 `response.output_text.delta/done` 及真实文本终态，不接受任何旧版别名、误标为音频转写的文字或 PCM。T01 订阅 performance，并对每轮串行终态后确认一条诊断；未订阅的 P01/C01 等若收到诊断事件判失败。SDK trace 不暴露浏览器专属播放关联标识时仅判断同一串行响应区间的一条诊断存在，不伪造精确 ID。逐轮终态后观察 250ms 检查迟到响应事件，且后续轮次继续检查旧 response ID；不是永久没有迟到帧的证明。Cascade 语音套件需操作者选择专用应用和本地授权短 WAV（0.3–10秒），固定3.5秒尾静音、20ms馈入、每轮最多15秒输出 PCM，读取/预检成功后复用同一内存 fixture；只比较归一化 ASR 文本或确定性输出，合成正确码并不证明物理播放听感。缺必要 fixture/不同 route Key 的实测在任何网络前 BLOCKED。VAD 校验报告记录 `vad_readback_location` / `vad_readback_result` / `vad_readback_fields` 的固定分类，不回显实际配置值；P04 明确请求 `overlap_policy=listen_only` 来避免默认语义打断在允许客户端覆盖的应用内自动启用回复；若应用锁定或仍强制 `create_response=true`，严格读回不符时不发送任何音频并 BLOCKED。真实供应商故障注入与量化放行仍不在在线 runner 范围。T02、R02、V04、V05 独立 history/recovery/interrupt/playback 套件，分别预算3轮2连接、0轮 N+3 连接上限、4轮2连接、2轮1连接；原 Full 十项及预算不变。新增统一 all：见 [一次配置，一键统一验收](REALTIME_TEST_CONFIG.md#一次配置一键统一验收)，18个现场用例（R01 为受控模拟供应商），独立 R01 和 J01–J03 离线结果。既有 smoke 通过不覆盖语音和工具专项。

### V04 定速输出离线夹具（不调用真实 TTS）

V04 的报告 `checks` 按 positive_/negative_ 分别记录 `fixture_samples`、`input_samples_sent`（客户端发送尝试）、`input_duration_ms`、`old_audio_bytes/samples/duration_ms` 和 `new_audio_bytes/samples/duration_ms`。夹具报告同时保留固定分类的 `rejection_reasons`、文本帧数与字符数（不保留文本），支持合法流式短片段且每段字符预算8192不变。各 control 下 `milestones_ms` 固定包含 first/last old/new audio、first uplink attempt、speech onset、first valid precommit partial、commit、cancelled/restore、old/new terminal 的客户端单调时钟相对毫秒数；未观察到为 null，不记录正文、实际 ID、音频或凭据。数值采集不修改严格断言，也不改变安全退出，最后一块解码有效但触发输出上限的 PCM 计入观察值。该计时不是 Gateway/供应商内部耗时、实际播放时长或服务实际接收确认。

V04 真实语音测试必须观察到旧回复仍在生成，而不是客户端仍有待播放的音频。高吞吐 TTS 可能在测试语音尚未送完时就产生大量 PCM；每回复 15 秒输出预算依然是硬退出边界，不提高上限、不加速送入录音、不通过延迟 ACK 模拟仍在生成。

`scripts/realtime_paced_tts_fixture.py` 提供进程内异步 context `PacedTTSFixture`，仅监听 127.0.0.1 临时端口，向真实 vLLM TTS adapter 提供确定性的 24kHz 单声道 PCM16 测试信号而非可听懂的语音；不使用真实凭据或用户 WAV，不储存输入正文。默认离线8秒流式输出，按单调时钟定速发出 PCM 分片，严格终态和 utterance 关联。实际 Worker 回归验证中途取消、停止旧数据及新请求续用；仅离线验证传输边界，不模拟或宣称通过真实 VAD、ASR、Interruption Judge、GPU 或物理播放。

```sh
# 在已安装 Native transport CI 固定依赖的独立测试 Python 环境执行
PYTHONPATH=plugins OMNI_OTEL_ENABLED=0 python -B -m unittest discover -s tests -p 'test_api_tts_paced_fixture.py' -v
python -B -m unittest discover -s tests -p 'test_realtime_acceptance_interrupt.py' -v
```

### V04 受控真实链路专项（只在专用测试环境执行）

要求当前部署的 API TTS Worker 与操作者终端为同一台 Linux 宿主机，且实际容器使用仓库 compose 的 `network_mode: host`。先用只读命令确认：`docker inspect omniduplex-stages-tts-api-1 --format '{{.HostConfig.NetworkMode}}'` 预期 `host`。其他部署拓扑、远程 Worker 或不同网络命名空间不适用，不开放公网监听或变更容器网络。

1. 在宿主机第一终端使用已有离线测试 Python 环境启动专用 fixture（不启动/重启任何业务容器）：

   ```sh
   ~/.venvs/omniduplex-offline-test/bin/python scripts/realtime-v04-tts-fixture.py --confirm-staging
   ```

   本次 fixture 只监听127.0.0.1随机端口、要求单次独立测试 Token（只向本地交互终端展示一次），输出确定性24k mono PCM16测试信号（不是语音合成质量测试），固定9秒/20ms、至多4次 utterance、8条授权连接、2并发、10分钟总生命周期。根据终端显示的地址/Token配置测试 Provider，不传入实际供应商密钥；不把 Token 发到聊天、仓库、日志或命令行。默认离线 fixture 仍拒绝任意 Authorization。

2. Console「模型供应商」新增一个明确命名 `V04 测试夹具` 的独立 vLLM Provider，Base URL=上一步显示的 `http://127.0.0.1:<临时端口>/v1`，API Key=该次专用 Token。启用 TTS 模型 ID `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice`，voice=`vivian`，language=`Chinese`，合成 instructions 留空。不要修改已有业务 Provider，不要用测试夹具试听或绑定其他应用。Console容器无需实际访问该地址：负责真实合成的是同宿主机的 API TTS Worker；不要执行依赖 Console 自身网络的模型目录/试听探测。

3. 只在专用 API 测试 App（现有 `OD_PERF_API_KEY` 所属且未接生产流量）暂时绑定该 TTS Provider/模型/音色；记录原测试App TTS配置以便恢复。ASR 保持真实 STREAM-ASR（例如 `seed-asr-realtime-2.0`）、Response Judge 保持真实本地模型、LLM保持正常配置，支持客户端覆盖语义打断策略、无外部MCP。ASR 必须具备可观察的前置 partial；若实际未出现，不将 BLOCKED 算作通过。没有更改任何生产 App 的要求。

4. 第一终端保持 fixture 运行。在第二终端复用已经配置的 `.env.test` 的独立 API Test Key、正负两段 WAV及准确参考转写和原预算；可先预览：

   ```sh
   OD_TEST_RUN=0 OD_ACCEPTANCE_SUITE=interrupt ~/.venvs/omniduplex-test/bin/python scripts/realtime-acceptance.py
   # 明确授权真实 ASR/Judge/LLM（供应商仍可能计费）后启动恰好一轮专项
   OD_ACCEPTANCE_SUITE=interrupt ~/.venvs/omniduplex-test/bin/python scripts/realtime-acceptance.py
   ```

   原 V04 正例必须在同一输入 precommit partial 后且旧生成仍活跃观察到提前取消，再继续同一输入并取得新有声完整回复；负例必须同ID恢复且旧PCM继续、正常完成。仍为4次生成机会/2连接与每回复15秒硬上限，证据不足BLOCKED、不自动重试。若首次试验失败/阻塞，先分析报告与 fixture 安全统计，不盲目补跑。退出 fixture 后须核对仅为本次测试的汇总：预期 `accepted_utterances=3`、`cancelled_utterances=1`、`completed_utterances=2`、`rejected=0`、`active_connections=0`（正例旧回复取消1次，正例新回复及负例旧回复完成2次）；若计数不符或没有任何授权连接，不能把 runner PASS 当作受控 TTS 链路已证明。实际 TTS 是受控夹具而非真实供应商；其余真实链路语义判别的证据可测试，未覆盖物理播放、真实TTS质量/速度、GPU吞吐或真实故障。

5. 无论 PASS/FAIL，先退出第一终端的 fixture（Ctrl-C，或等待其有限生命周期自动退出）；还原专用测试App的原TTS配置，停用本次测试 Provider或删除本次专用凭据。确认临时监听已结束，不需要任何生产容器重启。之后普通性能测试使用恢复后的真实 TTS 配置。

### R01 离线故障隔离（不向真实 Provider 注入故障）

独立 `tests/test_realtime_acceptance_faults.py` 使用进程自有 loopback HTTP/SSE 受控 Provider（`scripts/realtime_fault_provider_fixture.py`）：
实际 ApiStageClient、API LLM 流处理、固定上游 Native 失败补丁及 typed projector、实际 Gateway relay
和验收 Session 串成一次受控故障、同一会话恢复及健康 peer 的证据链；数据库授权/Trace 使用 fixture。
构造 HTTP 503、收到部分输出后的非法 SSE 等固定故障，要求关联失败终态、无迟到输出、相同 WS 的后续随机校验答复正确。
夹具固定127.0.0.1临时端口、固定合成请求、无真实鉴权 header、限制请求数量/并发/字节/等待时间；不提供部署入口，既不接受真实 prompt 也不保存用户数据。另 `PYTHONPATH=plugins python -B -m unittest discover -s tests -p test_api_llm_fault_fixture.py -v` 验证真实 API LLM adapter/StageClient 的 HTTP传输、取消、恢复及健康 peer。无真实 Provider、GPU、账单、用户凭据或生产故障；不把这项离线通过当真实供应商验收。
原通用 offline-replay 默认运行纯 wire 负例；独立 `provider-fault-fixture` CI job 安装 Console 固定版本依赖、下载 Dockerfile.unified pin 的四个源码文件并运行跨层测试：

```sh
# 在独立 Python 测试环境安装 Console requirements，并使用固定 pin 源码目录。
OMNI_R01_GATEWAY_FIXTURE=1 OMNI_WIRE_PINNED_SOURCE=<pinned-vllm_omni-dir> \
PYTHONPATH=plugins:. python -B -m unittest discover -s tests -p test_realtime_acceptance_faults.py -v
```

R01 不提供真实供应商故障注入 CLI；新增专用 mock-provider 现场集成使用真实部署服务及受控 HTTP503，配置与证据见 [R01 专用模拟 LLM](REALTIME_TEST_CONFIG.md#r01-专用模拟-llm-的一次配置)。实际供应商、生产故障仍未验证。
C03 仅验证同一客户端观察到的并发取消、peer持续生成和会话恢复；#322 性能保持独立。

### V05 连续语音 / 播放回执回归

无需新增应用、Key、Fixture。Local App 须允许客户端覆盖、支持 listen_only / ack_only；使用现有 WAV 和准确参考转写，必须取得第一次回复完整 PCM 和终态，并核对公开最终 `playback.acknowledged`，随后再发第二次录音，严格检查新的响应生命周期及旧帧。离线回归使用非整毫秒的 PCM 分片，游标按累计采样计算而非逐分片取整；不是重新配置真实 TTS 的分片，亦不证明物理扬声器播放。保持每轮15秒输出安全界限及两轮一连接预算，无自动重试；只在专用测试 App 明确确认后运行。

```sh
# 已配置 .env.test，先预览（零真实请求）
OD_TEST_RUN=0 OD_ACCEPTANCE_SUITE=playback python scripts/realtime-acceptance.py
# 明确授权及现有测试预算后，运行该专项即可
OD_ACCEPTANCE_SUITE=playback python scripts/realtime-acceptance.py
# 独立离线回归，不需要 API Key
python -B -m unittest discover -s tests -p test_realtime_acceptance_playback.py -v
```

### Full 独立阻塞策略

Full 的计划预算仍为全部选中用例（并发2时11轮19连接），不因预检缺项而降低上限、退款或自动补跑。真实请求必须具备原先的目标确认和运行授权。P01 鉴权及 P03 安全协议检查是全局门槛，任一不通过即停止。P02 强制策略断开仍放最后。

- 本地语音 fixture / 双 ASR Key / 特定语音或工具 SDK Key 缺少或非法时，只将相应 P04/V01/V02/V03/F01 项标为 `BLOCKED`，不向该用例发请求；不影响无依赖的文本、并发、其余已确认的独立用例。错误/缺失不会回退到其他专用 Key。
- P04 的 create_response=false、VAD/PCM 格式等安全读回完全保留；不匹配时仍零音频帧。对已知专用应用的明确前置能力/读回 BLOCKED，仅所有已获会话的显式 close ACK 都已确认才可执行下一项。单独专用凭据 HTTP 401/403 拒绝（未建立 WS）可阻塞同一 Key 关联的后续用例；主 Key 拒绝、其他握手、未知传输、容量耗尽、预算、未确认清理或真正 FAIL 都全局停止。
- `execution_policy=full_independent_preconditions`，各用例 `blocked_scope=case/global`，`execution_stop_reason` 指示全局停止；部分成功仍整体 BLOCKED（exit 2），任一 FAIL 整体 FAIL（exit 1）。没有跳过后伪造 PASS，没有自动重试/替换 Key。
- 若某专项阻塞，可调整 `.env.test` 对应用例前置条件，并把 suite 设为 `protocol`、`voice` 或 `tools` 进行针对性验证；高级显式 `--case` 保留原先独立 CLI。不要再次跑整个 full 只是为确认一个子项。


### 机读报告与退出码

每次运行输出独立 `acceptance-results/run-*/report.json`（可用 `--report-dir` 选择目录）。文件所在新目录仅当前用户可访问；默认不保存原始文本、音频、Base64、原始报错/URL、密钥或真实 ID，session/response 采用每次运行独立盐值的匿名关联；报告仅含安全事件分类、错误码白名单、预期是否相符、计数、耗时、状态与 runner SHA256；schema_version 2 另含用例对应的文本/语音/混合 profile、固定 fixture PCM SHA256/采样数（不含内容）及按上下行/安全事件类型的 JSON 消息数及 UTF-8 字节（上行发送尝试，不含 WebSocket/TLS 开销），未知类型聚合为 other。每个用例记录连接、输入和生成尝试、ready 数及显式关闭尝试/确认数；已知 Native admission `resource_exhausted`、`replica_unavailable` 按前置容量/可用性阻塞记录，`server_errors` 记录固定阶段；仅对精确匹配的固定容量消息提取 Head 数值/replica 分类，绝不保存原文。环境声明不是服务端镜像版本证明，需另行记录部署证据。首次文本、终态耗时均为**客户端**从 response.create 发送开始的观测，不能称为 Gateway ASR-final→首字 TTFT，更不等于模型推理或扬声器播放时间。

- `0`：所选所有用例通过（`--list`、`--dry-run` 则仅列举/计划，无网络测试；区分报告状态 PLANNED）。
- `1`：实际断言失败。按 case ID 与固定 reason 定位，未继续执行的用例单列 BLOCKED。
- `2`：环境或预算阻塞、未观测必选证据、操作被取消。不能当作通过。

CI 仅运行离线回放及真实固定 Native typed producer → Gateway wire projector → 完整 runner turn 贯通检查（模拟 transport，不使用 GPU/供应商），不使用真实 Key。后续 AI 可读取报告自动定位和回归，但不得自动改变人工验收字段或将未覆盖的专项标为已验收。

### S01 文字播报实机验证

`python scripts/realtime-acceptance.py --dry-run --case S01 --max-turns 2 --max-connections 1`
只检查预算。实测需要获授权的独立全级联测试应用，允许语音输出和手动判停，关闭工具。
沿用现有 `OD_REALTIME_TEST_API_KEY`，每次仅使用本次目标应用的密钥。命令会发起最多两次合成，可能产生费用。

```bash
python scripts/realtime-acceptance.py --mode staging --confirm-test-target \
  --url wss://YOUR-TEST-GATEWAY/v1/realtime --case S01 --max-turns 2 --max-connections 1
```

分别选择本地 TTS、声明增量的 API TTS 和整段 API TTS。检查报告中的模式、首包和提交顺序、播放回执及正常关闭。
自动化使用模拟播放器。再由会话所有者核对 Stage 和 Trace 只出现本地 Talker 与 Code2Wav 或绑定的 API TTS，无 ASR、Judge、LLM、工具输入及伪造 token。
在 Playground 实听原文与音色，分别验证立即打断、语义判定和聆听、排队撤销、关闭语音输出、挂断重连与失败后下一轮。报告只保留脱敏的模式、耗时、计数和结果。
