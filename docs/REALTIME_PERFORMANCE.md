# Realtime 性能对照脚本

独立于功能正确性自动验收：用同一客户端、同一 WAV、同一实测应用 VAD 配置和并发梯度对两套
**专用测试应用**跑真实 Gateway，并读取 SDK WebSocket 已公开的 Gateway 性能事件。
不改 Console、Head、Stage、Provider 或部署配置，不使用额外 AI 判分。

## 前置条件

- Python 3.11+，建议安装 `python -m pip install 'websockets==16.0'`。从仓库根目录执行。
- 创建两套独立的 cascade **测试**应用：
  - local：本地 ASR、Response Judge（本地）、本地 LLM、本地 TTS（Talker / Code2Wav）。
  - api：API ASR、Response Judge（本地）、API LLM、API TTS（Stage 5）。
- 两套应用使用相同提示词、生成长度限制、VAD、采样、无 MCP/客户端工具/副作用能力，
  允许语音输入及纯语音输出（文字为音频转写，不另开文本回复通道）。建议提示词要求简短回答，一个明确的中文问题。
  脚本不在任一位置下发 VAD 模式、阈值或打断策略，不覆盖应用选择；应用需启用自然 VAD 自动回复，脚本仍请求 Cascade turn-based 模式、ack_only 和最多 128 输出 tokens；
  若应用锁定参数，预先把两套设置为相同值，并核查配置。公开 ACK 未上报的参数标记
  `NOT_OBSERVED`，不宣称实际模型/全部参数已独立验证。明确回读不一致则报错。
- 只在独占或已批准的测试环境运行。每个应用各一把专用、最小权限的 SDK API Key；
  不使用供应商凭据、管理员令牌、浏览器票据。默认两组 Key 必须不同；单组 `OD_PERF_PROFILE=api` 或 `local` 只需所选应用 Key。但无法仅靠 Key
  证明真实路由；需在 Console 检查绑定、版本、容量及测试期间资源条件不变。
- WAV：一轮非隐私的真实人声（同一短问句），16 kHz、单声道、PCM16、未压缩，最多
  15 秒说话。人工用波形标注最后语音采样点的**后一采样索引**，从 0 开始；
  注释不包含在语音里的尾部必须为纯零 PCM，否则请先裁剪。脚本保留标注前全部样本，
  并补统一零静音尾巴（默认 3500 ms）。不自动 VAD 推断标注。若已严格裁剪到说话结束，
  可用 WAV 文件帧数，不把带静音的整段长度直接当最后语音采样。
- 同一测试机器、网络、网关、GPU 状态、模型/版本、应用配置保持稳定；记录部署 SHA、
  镜像、GPU、及配置快照到受控测试记录（脚本报告不抓管理接口或凭据）。

## 一键对照

推荐使用[共享 .env.test 配置](REALTIME_TEST_CONFIG.md)，配置一次后只需运行
`python scripts/realtime-performance.py`。默认 dry-run，确认目标及费用后在文件中同时
开启运行与确认开关，再执行同一个命令。每次实测自动创建独立报告目录。

以下为高级显式 CLI 模式，保留原行为、不读取 .env.test。先生成无网络 dry-run，核对预计请求轮数：

```bash
python scripts/realtime-performance.py \
  --url wss://YOUR_TEST_GATEWAY/v1/realtime \
  --wav ./sample-16k-trimmed.wav --speech-end-sample 48000 \
  --concurrency 1,2,4 --warmup 1 --repeats 2
```

48000 是三秒语音的示例，请替换为**实际波形标注**。确认测试环境和费用后，用
Bash 不回显地读取凭据（不要写入命令、仓库或报告）：

```bash
read -rsp '本地测试应用 API Key: ' OD_PERF_LOCAL_KEY; echo
read -rsp 'API 测试应用 API Key: ' OD_PERF_API_KEY; echo
export OD_PERF_LOCAL_KEY OD_PERF_API_KEY
python scripts/realtime-performance.py \
  --url wss://YOUR_TEST_GATEWAY/v1/realtime \
  --wav ./sample-16k-trimmed.wav --speech-end-sample 48000 \
  --concurrency 1,2,4 --warmup 1 --repeats 2 \
  --max-turns 64 --max-run-seconds 600 \
  --report-dir ./perf-run-01 --run --confirm-test-target
unset OD_PERF_LOCAL_KEY OD_PERF_API_KEY
```

默认 `both` 应用不混跑：每档并发中两套应用按交替顺序各运行一个独立组，连接一次后在组内同步
开始每一轮，等本轮结束再进行下一轮（闭环负载，不是固定 QPS）；历史和同会话连接池可继续复用。
`.env.test.example` 设置并发 `1,2`、每会话一次测量、无预热；显式 CLI 未填参数时默认 `1,2,4`、每会话一次预热及两次测量。每轮实时每 20 ms 发送 PCM（末尾精确拆分
标注边界），由真实 VAD/Smart Turn 自动提交与生成，不主动 commit / response.create。
Cascade 采用 `extra_body.auto_response=false`（轮次式输入）且
`turn_detection.create_response=true`（VAD 确认后的自动生成）；前者不能设置为
端到端模型原生自动响应的 `true`，否则 Native 跳过 VAD 提交。与 Playground 一致的
`playback_commit_policy=ack_only`、PCM16 16kHz 输入和 24kHz 输出请求口径保持不变。
脚本只连接 OD-v2，自动在已验证的配置 URL 上添加 `protocol=od-v2&diagnostics=performance`，
无需新增环境变量，配置 URL 不能手工覆盖协商参数。`session.update` 使用 GA 形态
`type=realtime`、`output_modalities=["audio"]`、`audio.input.format={type:"audio/pcm",rate:16000}`、
`audio.output.format={type:"audio/pcm",rate:24000}` 与 `max_output_tokens`；
VAD 不下发，按应用实际配置执行；
必须读回实际协商的会话类型、音频模态和采样格式，否则不发送 WAV。响应创建也必须确认
音频模态；旧事件别名或独立文本输出事件视为协议错误，音频转写只读取规范的
`response.output_audio_transcript.delta`。以已确认的会话输出采样率为准，有显式帧采样率时必须一致。
若服务器回显了 `extra_body.auto_response`，必须确认其为 false，否则零音频拒绝；
未回显记为 `turn_based_readback=NOT_OBSERVED`，不能当作已核实。独立静音/噪声
`response.listen`（规范的 `response.metadata.reason=silence_or_noise`，
且无响应或输入关联）只计数，不作为拒答；无任何关联及语音
起止/提交/ASR final/回复证据前的未知 listen 通知单独计数，不能终止还未开始的说话。
有明确 Judge 拒答、ASR 空转写、关联事件或起音后未知 listen 仍按失败处理。
仅凭合法 Base64 与偶数字节数不足以识别 PCM：若音频事件显式声明非 PCM16 格式，拒绝样本。
新版 Gateway 应抑制逐静音帧通知；若仍观测到，`silence_or_noise_events` 与
`unassociated_pre_input_listen_events` 记录实际重复数量，不静默去重，也不将其算为有效回复。
`OD_PERF_PROFILE=api|local|both`（显式 CLI `--profile`）选择测试应用范围，预算、调度、报告仅计所选组，默认 `both` 不变。选择单组无需另一个应用的 Key；切换目标 URL 仍要求新目标的所选 Key 与明确进程环境确认。五路 API 单轮、无预热的配置：

```bash
OD_TEST_RUN=0 OD_TEST_CONFIRM_TARGET=0 OD_PERF_PROFILE=api OD_PERF_CONCURRENCY=5 OD_PERF_REPEATS=1 OD_PERF_WARMUP=0 OD_PERF_MAX_TURNS=5 OD_PERF_MAX_RUN_SECONDS=180 python scripts/realtime-performance.py
```

预览应显示 profiles=[api]、5连接/5轮；明确确认测试目标、费用及至少五个实际空闲会话后才将 RUN 和 CONFIRM_TARGET 均设为1。API组仍使用本地 Response Judge。

预热不进分位统计。按模板默认两套应用共 6 个连接、6 个用户输入；按显式 CLI 默认共 14 个连接、42 个用户输入（含预热），无重试。
`--concurrency 1,2,4,8 --repeats 20` 这样的长测需显式增大预算并确认实机容量、费用。
若需要每个样本冷连，设 `--warmup 0 --repeats 1` 并重复独立命令。重复同一问句可能
触发上下文或模型缓存；它不是生产流量分布或供应商性能上限。

限制：只连接明确配置的 `wss` Gateway（`ws` 仅允许数字环回地址），禁代理/重定向；
默认 dry-run 不读 Key、不打开 socket。显式 `--run --confirm-test-target` 才运行。
最多 16 路单组、64 个计划连接、1000 轮绝对上限，另有用户指定轮数预算、最大时长、
每轮音频长度及请求的输出 token 上限。发生鉴权、路由确认、协议/重复回复、异常工具、
限流等错误停止后续组，不重试。容量拒绝和普通错误保留结果，不把失败计入延迟分位。
真实模型调用可能产生费用；限制的是客户端输入次数与请求长度，而非供应商费用保证。
如果服务已开始合成，退出不保证供应商停止计费。

## 指标口径（毫秒）

| 字段 | 计算口径 |
| --- | --- |
| `e2e_ttfa_estimate_ms` | 主指标：客户端发送含最后标注语音样本的包完成 → 同一客户端收到首个非空合法 PCM16 音频包。含随后 VAD/Smart Turn、ASR、Judge、LLM、TTS 和返回网络；是发送边界估计，不是实际设备采音或首播。 |
| `client_e2e_total_ms` | 同一标注发送边界 → 对应 response.done。 |
| `client_asr_to_audio_ms` / `client_endpoint_to_audio_ms` | 客户端收到非空最终转写 / speech_stopped → 首包。不是 Gateway TTFA。 |
| `gateway_ttft_ms` / `gateway_ttfa_ms` | 服务端 `console.performance.response`：Gateway 收到最终 ASR → 首有效文本 / 音频包，沿用平台口径。 |
| `gateway_endpoint_to_audio_ms` | Gateway 收到 speech_stopped → 首音频包；不把它命名成真正的用户停说 E2E。 |
| `first_output_ms` / `total_ms` | Native **独立原生请求**内 Stage submit → first / finish；Talker 优先 codec frame；Code2Wav 以 codec_receive 为起点。缺观察则为空；不把 last 当 finish。API ASR 远端最终识别观测与首个转写 partial 不等价。 |

客户端仅通过同一 socket 收集事件和同进程 monotonic 时间；无设备/服务器绝对时钟对齐。
Gateway trace 用已存在的 response/input salted reference 在内存准确校验（不是按先后
顺序猜），不调用管理员历史接口；各 Native request 自有零点和 Stage 字段。
一个 Stage 有多次请求则逐请求保留，并报告观察数量；不跨请求相加或拼接。
仅汇总相同 start_basis/first_basis 的观测。没有相关 trace、仅提交的 Stage 或截断
不能补 0；缺失的 Stage 输出 `NOT_OBSERVED`。Stage 2 共用本地/API 编号，标签描述
预配置应用而非经脚本独立证明的 Provider 身份。无工具的一轮只允许对应一个有音频的
回复。模拟播放器按收到 PCM 做 playback.ack（24 kHz 为当前客户端的默认回退值），
不测真实扬声器听感、真正首播或打断；报告 max feed lag，超 100 ms 标为 degraded。

## 报告

每次执行用全新报告目录：`report.json`（version 2）包含计划、测量和每组摘要；`turns.csv` 每轮
一个样本；`stages.csv` 每请求/Stage 一行；`summary.csv` 按应用、请求并发、实际准入
并发、指标和时间基准列出 n/P50/P95/max。终端同时显示主指标与各 Stage。实际准入
会话数和到达同轮的组分开记录，**不等于 GPU 同时运行的请求数**。预热排除，
失败及未启动样本各自保留，P50/P95 使用 nearest-rank，可看样本量（少量样本时
P95 只是最大值附近，不是统计放行）。吞吐量从测量轮的客户端墙钟计，含尾静音和
trace 接收等待。缺失列为空/null，n=0；不推断 Stage 0ms。

`wire_traffic` 和 `wire_traffic_groups` 按客户端上行/下行方向及固定事件名聚合
实际成功发送和已收到的 JSON 文本帧计数与 UTF-8 字节数；包含握手后的会话协商、
预热、失败轮次和主动关闭，不是 WebSocket 帧头、TLS 开销或完整网络流量。每条连接
仅在首 round row 记录 `connection_wire_traffic`，避免重复统计多轮；未知事件归 `other`，
字段不保存消息正文、转写、凭据或真实 ID。

报告目录/文件以 0700/0600 创建，既有目录拒绝覆盖，不保存原始报文、音频、文本、
凭据、真实会话/响应/请求 ID、目标 URL。保留固定错误分类及本地样本序号。

退出码：0 为所有测量轮有音频且要求的相关 trace/Stage 观测完整、馈入不超延迟；
1 为有失败/未完成或运行被中止；2 为参数/观测缺失/阻塞（可能语音成功但证据不足）。
dry-run 0 仅代表计划可行，并非实机验收。较多的缺测应先检查当前 Runtime 上报情况，
不要把 null 当低延迟，或比较不同实际准入并发分组。该工具不自动关闭 #263、#246、
#298 等其他定量放行项；仍需按各项真实测量门槛独立验收。

## 应用 VAD 实际配置回读

不再固定请求均衡档。测试请求不含顶层或 `audio.input` 的 `turn_detection`；Gateway/Native
按已配置应用采用语义 VAD（更快/均衡/更耐心或合法自定义）或普通 VAD，仍禁止手动 commit 和
response.create。每个会话从 `session.updated` 顶层及嵌套位置检查实际采用值，安全地仅记录
`vad_effective`（模式、自动回复、合法有界阈值及时间，不保留其他回读内容）、`vad_readback_location`、
`vad_readback_reason` 与 `vad_readback`。明确关闭 VAD、关闭自动回复、非法参数和双位置矛盾
以 `vad_contract` 停止，关闭已建立会话，不发送音频。旧服务缺回读可保留实际自然轮次样本，但报告
为 `partial`、退出码 2，不可称档位已验证。同组确证的多个不同配置也标 partial；summary 和终端
列出已确认实际配置及完成样本数、各回读状态。不新增 `.env.test` 参数。比较档位时使用相同 WAV、
标注、负载和实际回读；先在测试应用里选择并保存目标档位，而非在脚本覆盖。

## 按实际状态分组及延迟分解

沿用同一 `.env.test` 和 `python scripts/realtime-performance.py` 单命令，无需额外测试
App、Key 或更改预算。不会为了补齐状态而自动清缓存、重启 Provider、调整 VAD 阈值、
增加请求或等待冷却。想观察复用可在既有已授权预算内使用多轮；独立新 SDK 会话
**不等于** Worker 配置缓存冷启动，第二轮也**不等于** Provider WS 已复用。

- `report.json` 使用 version 2，含 `performance_analysis.version=1`，
  每轮的 `performance_analysis` 保留本轮实际观察和原因。`turns.csv`、`stages.csv`、`summary.csv` 记录原始结果，
  `milestones.csv`（每个原始样本的观测、状态/原因含失败）与
  `analysis.csv`（相同 profile、请求及实际准入并发内的分组）。旧报告缺字段时
  属于 unknown，不能重新用轮序或缺字段猜状态。complete 要求原核心指标和实际 VAD 回读
  完整、同组一致；四状态覆盖单独以 `tts_state_coverage` 给出完成样本覆盖数、未观测状态，
  不能由旧 complete 推定四状态全覆盖。
- 仅从同一已经关联到输入和回复的 Native request Stage 5 观测，严格布尔
  `omni_api_tts_config_cache_hit`（true 为经权威验证后真实缓存命中 warm；false 为实际
  完整解析 cold/full，而非整个进程冷启动）、`omni_api_tts_ws_reused`（true 已实际复用，
  false 已实际新建 Provider WebSocket）；同时严格布尔 `omni_api_tts_ws_preconnected=true` 且 reused=true 时单列 `preconnected`，不归入跨轮 `reused`。字段冲突记 unknown。缓存禁用、非 WS、旧端未上报等缺字段为 unknown；
  不能从 SDK 会话、缓存/连接池的日志先后、未关联 Coordinator 标志或另一请求推断。
  四组合 cold/fresh、cold/reused、warm/fresh、warm/reused 都会列出真实次数，包括零样本；
  实际观察到的 preconnected 另列分组，不计入四组合 `tts_state_coverage` 分母；两维任一未知保留独立 unknown 分组。Native request 截断或同一回复有多次 Stage 5 观测，
  保留逐请求观察，但不将其冒充唯一的一轮缓存/WS 状态。每组分开记录已计划、已开始、
  成功、失败、拒绝、未运行、原因及成功样本 n/P50/P95；预热不进分位，失败即使有部分
  毫秒值也不参与成功延迟分位。四态覆盖尚不足时不自动补跑。
- `client_offsets_ms` 是同一客户端单调时钟相对本轮 feed 起点的偏移。
  按匹配非空最终 ASR 的唯一公开 input item ID 收集起音、speech_stopped、commit
  及第一有效非 discarded partial；有多个候选、冲突/旧 ID 或最终识别缺失时，
  相关精细指标为 null（仍保留既有客户端原始时间诊断和失败状态）。
  首文字为本 socket 收到的有效音频转写 delta，首 PCM 为格式/长度/采样率通过检查后的
  音频包，属于通过响应输入关联或准确 trace 确认的同一回复。
  `client_speech_end_to_endpoint_ms`、`client_speech_end_to_commit_ms`、
  `client_speech_end_to_asr_final_ms`、`client_endpoint_to_asr_final_ms`、
  `client_endpoint_to_commit_ms`、`client_commit_to_asr_final_ms` 等是同一客户端的
  收发差值，包含网络及消息投递；不是服务端 VAD、ASR 内部纯耗时。
  `client_partial_lead_to_speech_end_ms` / `client_partial_lead_to_commit_ms` 为
  partial 先于该边界时的非负领先量；如未先于该边界则 null，不把负数当延迟。
  `asr_mode` 只有真实匹配的非空 partial 在 final 前到达，或同一完整 Native Stage0
  生产端明确上报的严格布尔 `omni_asr_streaming` 才标 streaming/batch；缺 partial
  **不能证明非流式**。若标志矛盾则 unknown。单独按真实模式分组比较；不同 ASR 模型、
  具体验证条件或负载仍不能直接归因给流式本身。
- `gateway_offsets_ms` 来自准确关联 trace 的 `trace_detail.gateway`，是另一条独立
  monotonic 相对轴。可独立计算 Gateway endpoint→ASR final、首字→首音、创建→首音等；
  原 Gateway TTFT/TTFA 仍从非空最终 ASR 到首有效输出，直接取原服务端指标。
  response.created 可能先于 ASR final，此时 final→创建无非负时长（null）；保留真实偏移。
- `worker_first_text_ms` / `worker_first_pcm_ms` / `worker_text_to_pcm_ms` 仅来自
  对应 Stage5 已关联 Worker 计时字段，分别表示 Worker 请求起点到首段文本提交观察、
  Worker 起点到首个有效 PCM 观察，以及同 Worker 两者间时长。不是 Provider 实际收到
  文本时间，更不是客户端播放时间。多个 Stage5、截断或者无明确上报时 turn-level
  Worker 指标 null；同源偏移与显式 duration 矛盾时不计算。所有 Native、Gateway、
  客户端以及 Worker 相对轴分别呈现，不减不同来源的绝对时间、不将并行 Stage 直接相加，
  不关联没有同一响应/input 的 Docker 日志，缺失不估算。实际失败 trace 如果在已观察
  对应失败终态前已经送达也只保留精确关联的证据，不额外等待或重试。
- 旧服务端仍可运行原性能测试，新分析依然只依据现有实际可见字段（unknown 不影响
  原核心指标退出码）。Provider 缓存/复用/Worker 与实际 ASR mode 字段需部署
  支持该正式 trace 观测契约的 Native/Gateway 后才能取得；本脚本自身不读取凭据、管理
  接口、日志或新环境变量，不改变模型、VAD 或打断策略。

## 超时与准入排障

正常结束和已知会话的异常退出都尝试发送 `session.close`，限时等待同会话的
`session.closed/client_close`；裸断开可能暂留可恢复 lease，关闭未确认时停止后续
并发组，避免污染测量。确认关闭不代替实际服务器资源测量。

报告的 `admission_diagnostics` 包含固定事件类型计数、阶段及已知错误码。
`unexpected_session_tools` 表示 session.updated 回读非空工具列表，记录数量、不记录
名称或配置，拒绝上传音频；与运行期间实际观察的 `unexpected_tool` 区分。请在专用
测试应用中关闭全部工具；不得放宽检查、自动调用工具或自动重试。

失败轮次的 `diagnostics` 保留已发 PCM 样本/帧数、完整发送和标注边界是否到达、
固定事件计数、同一客户端相对时间、有效最终转写是否观测到及输出 PCM 字节数；
不保存转写内容、音频、Prompt、原始事件或真实 ID。超时的 phase 是**最后可见客户端
证据后的等待点**（输入发送、语音端点、提交、最终 ASR、回复创建、首音、回复终态），
不是未上报服务端事件不存在的证明。明确收到 `response.listen` 且官方元数据来源为
`response_judge` 或 `asr_empty`，分别记录 `judge_no_response` 或 `asr_empty`；
缺少明确决策不能把 timeout 当成 Judge NO。选择能触发明确回复的测试问句，拒答、
空识别和失败均不计入延迟样本，不产生额外推理。

## 离线自测

```bash
python -m unittest discover -s tests -p test_realtime_performance.py -v
```

通过本地确定性 fixture 和 TCP WebSocket 假网关验证脚本，不访问真实测试应用、GPU
或 Provider。CI 同样为离线测试，不在每个 PR 自动发起付费性能测试。

## 直接播报 TTS 性能专项

已升级支持 [文字播报](REALTIME_WIRE.md#文字播报) 的 Console API 和 Native Head 后，可在已有专用测试应用运行以下独立脚本，绕开 ASR、VAD、Response Judge、LLM 与工具。

```sh
python scripts/realtime-tts-performance.py
```

共用 `.env.test` 的 `OD_PERF_PROFILE`、Local/API SDK Key、并发、轮数、预热、总轮数/时间/音频上限及原有两个执行确认开关。另支持可选测试变量 `OD_PERF_TTS_READY_WAIT_MS`（默认 0，见下节）；不要求 WAV、speech_end_sample、LLM token 上限或 VAD 参数。默认未设置即 dry-run，无网络。若并发档位未配置，脚本使用 1,2,5；已配置则尊重现有值和预算，不自动提高。专用 API 应用必须恢复真实 Provider，不要使用 V04 fixture。检查计划后才开启两个执行开关；可能计费，预算仅约束发送的合成次数。

每轮在同一会话新建独立 request_id，固定短句两片，200ms 固定发送间隔，首片 busy=reject。检查实际 session.updated 能力为 buffered / incremental，且输出为 24kHz PCM16、ack_only、无工具。两片及 commit 由客户端单调时钟计划，发送与接收并行，允许增量模式在 commit 前收到 PCM。不发送麦克风、用户消息或 response.create。只有匹配 request_id、source=speech、response.id，完整正确字幕、有效非空 PCM、正常终态和明确累计播放 ACK 才纳入成功样本。播放 ACK 为模拟接收器，不是物理播放证明。

- **Speech-TTFA**：客户端开始发送首片 append 到收到匹配的第一份非空、合法 PCM16；不等于 ASR-final→首音 TTFA。另记录 append→commit、commit→PCM（首音在 commit 前时空值并标记 pcm_before_commit）、append→done、发送调度滞后。
- Gateway 同源 trace_detail.speech：accepted→dispatch（submit_ms）、accepted→commit、accepted→首/末音、response.created→首/末音、accepted→结束。与客户端时钟不混减。
- 仅用本次匹配的 speech trace native_requests 计算 stage 局部首输出/总时长。API 应为 Stage5；本地应为 Stage3/4。无证据为未知，不填0，不推断实际供应商；记录实际 provider cache 生冷、WS 新建/复用，缺字段标 unknown。输出每组 P50/P95、样本量、真实 admission、失败原因和分状态报告，小样本不代表 SLA。
- 失败尝试清除当前播报，然后显式 session.close 并停止后续批次，无自动重试。报告位于 `test-results/tts-performance/run-*/`，含 report.json、turns.csv、stages.csv；不保存原始文本、音频、报文、真实标识和密钥。退出 0 完整、2 观测缺失/配置阻塞、1 实测失败。实际用户应用及供应商未验证前不代表验收。

### 比较首次 READY-only 预连

产品 `OMNI_TTS_PRECONNECT=0/1`（Seed3 测试确保原 `OMNI_TTS_SEED3_PRECONNECT=1`）两种部署分别使用**相同**的 `OD_PERF_TTS_READY_WAIT_MS=500`、相同真实 API 专用应用、短文本和并发档位。此测试项默认0、可设0–2000；仅在全部计划会话完成准入后、第一轮发送之前等待，不计入 Speech-TTFA。其余轮次不额外等待。这是模拟用户先建立 Realtime 会话再发起任务，不是增加生产延迟。无等待的首轮可能早于预连 ready，仍按需建连，应如实记 fresh。不同供应商只提前建立协议允许的连接级步骤，只有 Seed3 则完成 init/ready；preconnected 不等于所有供应商初始化已完成。不改已有一键默认值。真实测试可能收费，先确认专用账户及预算：

```sh
OD_TEST_RUN=1 OD_TEST_CONFIRM_TARGET=1 OD_PERF_PROFILE=api OD_PERF_CONCURRENCY=5 OD_PERF_REPEATS=2 OD_PERF_WARMUP=0 OD_PERF_MAX_TURNS=10 OD_PERF_TTS_READY_WAIT_MS=500 OD_PERF_MAX_RUN_SECONDS=180 python scripts/realtime-tts-performance.py
```

对照报告 `connection_state_summary` 中真实 preconnected/fresh/reused 三类以及 warm/cold；不能从轮次顺序推断，报告中无 preconnected 样本也不能声称收益。额外检查后台预连失败率、闲置超时、供应商额度/实际账单；不自动重跑。

## 独立 VAD 判停性能专项

只测试 Native Silero + Smart Turn 及实际批处理状态机，不启动 Realtime 会话、ASR、Judge、LLM/TTS，不向任何供应商发送数据。使用推理服务器当前已启动的 Head 容器内独立 CPU Python 进程（默认 `omniduplex-stages-head-1`，可用 `--container` 指定），严格复用其已安装 Native 代码和本地校验过的固定 ONNX 模型；缺少模型立即停止，不自动下载、不退回其他模型。默认 GPU 不可见。应在无业务的测试窗口运行，独立进程仍会占用该主机 CPU/内存；不会重启服务或修改应用参数。

沿用根目录 `.env.test` 已标注的 16kHz mono PCM16 WAV 与 `OD_PERF_SPEECH_END_SAMPLE`（独占终点样点），以及并发、重复、热身、总轮数和时限。该程序不使用或传输 SDK Key 或 endpoint，不执行真实模型生成。默认预览；显式确认后以下一条命令比较更快/均衡/更耐心三个配置，每档包含自然结束、纯静音和明确为低幅合成噪声的安全用例，共9次回放：

```bash
OD_TEST_RUN=1 OD_TEST_CONFIRM_TARGET=1 OD_PERF_CONCURRENCY=1 OD_PERF_REPEATS=1 OD_PERF_WARMUP=0 OD_PERF_MAX_TURNS=9 OD_PERF_MAX_RUN_SECONDS=180 python scripts/realtime-vad-performance.py
```

三个离线配置分别 300/900、500/1500、1000/3000ms，completion threshold=0.5。检查 actual detector 回读不一致则中止。它们是受控比较，不改变在线应用配置。可用 `--preset balanced` 仅测一档，或添加 `--pause-sample <人类标注的句中未结束样点>`（默认插入600ms静音，`--pause-ms`可指定）验证不误截断；全档加此用例需将预算改为12。插入式停顿不是语义正确率语料库，未触发 Smart Turn 候选不算验证了分类器判定；以真实录音扩充后另行验收。并发上限10；并发、预热、重测均计入 `OD_PERF_MAX_TURNS`，实际运行时限硬截止。若模型文件使用自定义本地目录，可传容器内的 `--silero-path`、`--smart-path`；仍核验固定 SHA256。

报告保存到 `test-results/vad-performance/run-*/report.json`、`turns.csv`、`candidates.csv`，记录输入 SHA256、原/派生夹具标注、Native 代码和模型摘要、三档实际配置、逐案结果、有效并发、馈入落后、每个候选的 Silero 静音起点及触发点（音频样点轴）、Smart Turn executor 排队、真实特征提取和 ONNX inference、回 batcher 的等待（独立单调时钟）、判停位置、完成原因和 append 处理耗时。无候选、无判停或负例不虚构0；P50/P95 仅纳入合格样本，失败和超时不掩盖。自然用例要求一个且仅一个最终判停并在标注语音结束后；静音/合成低幅噪声不应起音或提交。馈入严重落后报告 partial。此报告的 `speech_end_to_endpoint_audio_ms` / `speech_end_to_endpoint_wall_ms` 分别是音频时钟/本地回放时钟，不是在线客户端 TTFA。服务端真正 commit 和事件发送不在独立 Native 检测器中发生，明确 NOT_OBSERVED。

可独立、无新请求地投影用户之前真实 OD-v2 全链路报告中的客户端 speech_end→speech_stopped、speech_stopped→commit 和实际 VAD 回读：

```bash
python scripts/realtime-vad-performance.py --from-report test-results/performance/run-<实际运行编号>/report.json
```

只投影既有观测；真实线上候选/Smart Turn 线程池细节和内部事件发出时间在旧报告不可观测，不把离线样本拼给线上请求。比较时还须固定音频和标注、并发、实际应用配置和机器负载；本专项不修改生产 VAD、协议或默认值。
