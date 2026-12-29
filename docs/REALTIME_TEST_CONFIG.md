# Realtime 自动测试：共享配置与单命令入口

三个独立测试程序共享仓库根目录的本地 `.env.test`，配置一次后无需重复传参。均仅使用统一 Realtime od-v2 协议，自动拼接受限的协议和诊断参数，不新增部署环境变量；扩展验收套件仅新增下表中本地测试进程配置。必须同步升级服务端及测试脚本，旧协议不受支持。报告 v2 新增按方向/事件类型的 JSON 消息数和 UTF-8 字节（上行发送尝试，不含 WS/TLS），不记录原始内容。前者验证功能及协议，后者对比性能；通过一个不能代替另一个。

## 首次配置

Python 3.11+，安装 `python -m pip install 'websockets==16.0'`。在仓库根目录：

```sh
cp .env.test.example .env.test
chmod 600 .env.test
```

Windows 可手动复制文件，并在本地限制文件访问权限。请在本地编辑 `.env.test`：

| 配置 | 含义 |
| --- | --- |
| `OD_TEST_ENDPOINT` | 专用测试 Gateway 的完整 Realtime URL，如 `wss://test.example.invalid/v1/realtime`；替换为自己的已授权测试目标。 |
| `OD_REALTIME_TEST_API_KEY` | 基础测试 App SDK Key：P01/P02/P03/T01/C01/C02/F01（F01 动态声明客户端工具）。不再自动沿用 Local Key。 |
| `OD_PERF_LOCAL_KEY` | Local App：P04/V01/V03、V02 非流式 ASR 分组及性能 local。 |
| `OD_PERF_API_KEY` | API App：V02 流式 ASR 分组及性能 api。V02 和性能双组要求 Local/API Key 不同。 |
| `OD_ACCEPTANCE_VOICE_EXPECTED_ASR` | V01/V02/V05 的实际标准转写。默认共用 `OD_PERF_WAV`（16kHz 单声道 PCM16，0.3–10秒，单句，裁去多余静音，脚本再加3.5秒尾静音）；若不适用，只需可选覆盖 `OD_ACCEPTANCE_VOICE_WAV`。不自动猜测实际转写或语音末尾。 |
| `OD_PERF_PROFILE` | 性能测试范围：`both`（默认，两组分别测试）、`local` 或 `api`（只测试所选应用）。不改验收 runner；进程环境覆盖 `.env.test`。 |
| `OD_PERF_TTS_READY_WAIT_MS` | 仅直接播报 TTS 性能专项：全部会话准入后首次发文本前测试等待，默认0，整数0–2000ms；不计入首音。预连对照两组设同一值。 |
| `OD_PERF_WAV` / `OD_PERF_SPEECH_END_SAMPLE` | 性能测试 WAV 路径、最后语音采样点的后一采样索引；按实际音频标注填写，不能猜测。16kHz mono PCM16。 |
| `OD_TEST_RUN` / `OD_TEST_CONFIRM_TARGET` | 默认均为 0，**不发出网络请求**。确认专用应用、目标和可能费用后，同时改为 1 才实际运行。 |
| `OD_TEST_MODE` | 功能验收报告的环境声明（staging 或 live）；仅声明，不会自动部署测试后端。 |
| `OD_TEST_REPORT_DIR` | 测试程序的报告父目录，默认 `test-results`。不把环境或凭据写入报告。 |

### 三个专用测试 App

| App | 配置约束 |
| --- | --- |
| 基础 | Cascade、允许客户端覆盖默认值、支持文本及客户端动态 Function Calling，**不绑定 MCP**。提示词：按用户明确要求输出结果；要求原样输出校验码时只输出完整校验码，不加说明或标点；要求调用已声明工具时按参数调用并根据结果继续。 |
| Local | Cascade、非流式本地 ASR、本地 Response Judge / LLM / TTS、允许客户端覆盖默认值、播放期间聆听、不绑定 MCP；支持16k语音输入及文本/音频输出。提示词：普通语音问题只用一句简短回答（建议20个汉字以内），要求原样输出时严格照做，不加标点。 |
| API | Cascade、流式 API ASR、本地 Response Judge、API LLM/TTS；其余配置和提示词与 Local 相同。两组性能对照使用同一音频/提示词和相同客户端限制。 |

仅 smoke/concurrency/capacity/tools/history/recovery/cancel 需基础 Key；protocol 需基础+Local；voice 需 Local+API；interrupt 仅需 API；playback 仅需 Local；full 需三者。独立受限的 C02 容量前置条件仍需另外满足；不能把 Key 值不同当作模型路由已验证。缺 Local/API 时 Full 保持对应专项 BLOCKED，不退回其他 App。
F01（tools）沿用基础 App 的有效打断策略。显式 response.create 的完整文本在语义打断模式会先发布关联当前输入的 text_judging / text_released；验收脚本严格校验会话、当前 user item、无旧响应、顺序和语义，text_listen / text_cancelled 为 FAIL，text_fallback 为 BLOCKED，不作为函数成功证据。工具输出续答不接受新的用户文本判定。报告 checks.tool_text_decisions 只记录初次/续答阶段的固定类别计数，不保存文本、ID 或凭据。独立复测：OD_ACCEPTANCE_SUITE=tools OD_ACCEPTANCE_MAX_TURNS=2 OD_ACCEPTANCE_MAX_CONNECTIONS=1 ~/.venvs/omniduplex-test/bin/python scripts/realtime-acceptance.py（现有已授权 .env.test；2轮1连接，真实模型可能计费）。

旧 `.env.test` 迁移：将原来的 `OD_ACCEPTANCE_VOICE_API_KEY`、`OD_ACCEPTANCE_BATCH_API_KEY` 对应到 Local，`OD_ACCEPTANCE_STREAMING_API_KEY` 对应到 API，`OD_ACCEPTANCE_TOOL_API_KEY` 对应到基础 Key。确认所选 App 后删除四行及进程环境中的同名变量。为避免静默换目标，旧项留空或与对应新值相同可通过；相关旧项非空且不一致会报 `env_test_migrate_…`，在任何连接前停止，绝不自动采用旧值。只检查本次所选验收套件相关 Key；性能 runner 始终只读取所选性能 App 的新变量。不要覆盖已有文件或输出真实 Key。

### 独立正确性专项（不改变 Full 的十项）

- **T02 / history**：基础 App，3 次生成、2 连接。已有会话存入并复述随机挑战，明确 close ACK；新会话问相同问题但必须回答未提供校验码，不将原上下文、会话或回应 ID 复用当通过。配置 `OD_ACCEPTANCE_SUITE=history`，其余沿用明确授权及已配置预算。
- **C02 / capacity**：独立、空闲且实际网关会话上限为 N（1–16）的测试目标才运行；以下是 N=1 示例，`OD_ACCEPTANCE_EXPECT_CAPACITY=1`、`OD_ACCEPTANCE_MAX_TURNS=0`、`OD_ACCEPTANCE_MAX_CONNECTIONS=3`。不调整现网容量。
- **R02 / recovery**：同样必须是独立、空闲且实际网关会话上限为 N（1–16）的 staging 目标；以下是 N=1 示例；不要求另外把 Native Head 或 Stage 并发设为1。设 `OD_ACCEPTANCE_SUITE=recovery`、`OD_TEST_MODE=staging`、`OD_ACCEPTANCE_EXPECT_CAPACITY=1`、`OD_ACCEPTANCE_MAX_TURNS=0`、`OD_ACCEPTANCE_MAX_CONNECTIONS=4`、`OD_ACCEPTANCE_TIMEOUT=60`（全局超时不得小于该值）。先证明占槽拒绝，再有意中断仅自己的空闲测试 WS（不发 session.close 或正常 Close 帧）；只观察一次立即重入；若仍收到 Gateway capacity_exhausted/1013，或在未取得 session.created 时收到明确 Native Head `resource_exhausted`（精确 `duplex_session_capacity_exhausted: limit=N`，只允许在异常断开后），在35秒观察窗口后再尝试一次。首次占槽拒绝仍必须是 Gateway/1013；其他错误不算已知暂态。重入需正常 ACK 和明确 close。报告直接或延迟恢复，不把客户端重入当作内部 TTL 已测；无模型生成、不做真实生产故障注入。
- **V04 / interrupt**：沿用 API App 的流式 ASR、允许客户端覆盖且支持语义打断，独立 SDK 会话明确协商语义策略；最多4次生成机会、2连接（2次显式 create，另外2次保留自动语音机会预算）。需两份用户授权、不同的16kHz mono PCM16 WAV 0.3–10秒及对应实际转写：`OD_ACCEPTANCE_INTERRUPT_POSITIVE_WAV` / `OD_ACCEPTANCE_INTERRUPT_POSITIVE_EXPECTED_ASR`、`OD_ACCEPTANCE_INTERRUPT_NEGATIVE_WAV` / `OD_ACCEPTANCE_INTERRUPT_NEGATIVE_EXPECTED_ASR`。正例明确要求停止旧回复并提出新问题（例如“等一下，我有个新问题……”）；负例为附和或请继续（例如“嗯，我在听，请继续。”）。使用实际录音的准确文本，不猜测标准值。两段均应给真实 partial 和仍活跃的旧生成留出时间；没有观察到所需重叠时 BLOCKED、不自动加长提示或补跑。严格验证同一输入的提前取消、新语音回复和负例不中断；仅客户端协议/合成 PCM 证据，不证明物理播放、私有 Judge KEEP/WAIT 分类或量化误断率。真实 fixture 未配置时网络前 BLOCKED。
- **V05 / playback**：复用 Local App 的现有非流式 ASR WAV/参考转写，不新增 Key 或音频配置。两轮语音、同一连接，每轮最多15秒回复 PCM，先验证上一轮完整生成、最终累计 SDK 播放 ACK，再开始下一次录音，禁止迟到旧输出；只验证可观察的回执与下一轮生命周期，不代表物理扬声器已经播完。运行 `OD_ACCEPTANCE_SUITE=playback python scripts/realtime-acceptance.py`，若需要更长的观察时限可使用现有 per-case timeout（例如60s），不提高生成预算。
- **R01 / fault**：专用 staging App 与受控 localhost HTTP/SSE 模拟 LLM，验证实际部署 Gateway/Native/API LLM Worker 的故障隔离（配置见下文）。离线回归仍独立；不验证真实供应商宕机或生产故障。

其余的功能套件、并发、轮数、超时等参数见模板注释。模板中的功能 smoke 仍预计 4 轮、8连接；`protocol` 0 次主动生成、11连接（含静音 50 帧）；`voice` 5轮4连接，`tools` 2轮1连接；默认并发2的 `full` 11轮19连接，需显式提高预算。独立 `capacity` 不混入原 full；新版 `all` 支持实际容量 N。
V04 在高吞吐真实 TTS 超过安全观察窗口时，可按 [受控真实链路专项](VALIDATION.md#v04-受控真实链路专项只在专用测试环境执行) 在同宿主机启动短时、仅 loopback、专用凭据的测试 TTS fixture；只更改专用测试 App 的 TTS 绑定并在测试后恢复。保持真实 ASR/Judge/LLM 和原预算；不要求增加 `.env.test` 变量或真实供应商凭据。

性能对照默认并发 1、2，各应用每连接 1 轮，合计 6 轮，不自动预热；可自行调节。沿用各个测试程序的边界预检及退出码。真实模型测试可能收费，客户端预算不是供应商账单上限。

## 执行

```sh
python scripts/realtime-acceptance.py
```

```sh
python scripts/realtime-performance.py
```

```sh
python scripts/realtime-tts-performance.py
```

纯 TTS 性能专项使用同一组 Local/API SDK Key 与并发、轮数、预算、确认开关，不需要 WAV 或语音结束标注。要求服务端支持协议中的文字播报；只使用真实应用已绑定 TTS，拒绝普通回复和工具事件。详见 [直接播报性能](REALTIME_PERFORMANCE.md#直接播报-tts-性能专项)。

脚本从自身所在的仓库根目录查找 `.env.test`，相对 WAV 和报告路径也以仓库根目录为基准，不受当前工作目录影响。默认 dry-run 只输出计划；确保没有在未明确授权的实际目标上运行。确认计划后将两个运行开关置 1，再执行同样的命令。想再次只看计划，可在文件将 `OD_TEST_RUN=0`，也可以通过进程环境覆盖该值。

完整 `full` 在全局安全和预算满足后，会独立标记仅因缺样本、专用凭据或应用前置能力而阻塞的用例，并在确认会话已关闭时继续其他无依赖用例；整套依然 BLOCKED，不自动重试，也不会吞掉真实失败。默认 smoke 及其他专项保留 fail-fast。

每次实测生成独立输出目录，不覆盖旧报告：功能验收 `test-results/acceptance/run-*/report.json`；性能测试 `test-results/performance/run-*/` 保留 report.json、turns.csv、stages.csv、summary.csv，并新增 analysis.csv、milestones.csv，自动按真实缓存/WS/ASR 观测分组。无需调整命令、应用或新增环境变量；旧服务端相关字段缺失则标 unknown，不尝试自动补齐四种状态。

## 安全与高级用法

- `.env.test` 是字面量配置，不是 shell 文件。支持空行、整行注释和可选成对引号；不支持内联注释、`export`、多行值、命令替换或变量展开。不要 `source`。重复/未知配置、不可读文件、非法值或缺失必要配置会返回阻塞，不发送实际请求。POSIX 下包含 Key 的文件必须没有 group/other 权限（例如 0600）。
- 已忽略 `.env.test`、`.env.test.*` 和默认报告目录；仅提交空 Key 的示例。不要把真实 Key、Provider 凭据或管理员令牌发到聊天、命令行、URL、报告或 git。仅向已授权的专用测试 Gateway 发送 SDK Key。
- 同名进程环境变量优先于文件，适合 CI secret 注入。若通过进程变量把文件配置的目标 URL 改到另一处，真实运行必须同时在进程环境提供运行开关、目标确认和本次用到的 Key，避免用文件中的旧 Key 和确认访问新目标。完全通过进程变量配置时同理。此规则不是自动的真实测试授权。
- **显式 CLI 模式保持兼容且独立**。提供任意命令行参数时沿用原来的独立 CLI，完全不读 `.env.test`。尤其 `--list`、`--dry-run` 不会借用文件中的运行开关或密钥。若需要在高级模式运行，显式传入目标及各自确认选项，并仅通过上述三个测试 Key 进程环境变量读取凭据；不混用文件里的确认与命令行新目标。
- 仍仅允许 WSS（数字环回 WS 除外），禁代理/重定向，报告不记录原始报文和凭据。CI 只运行离线 fixture，无真实模型调用。

更细的可选用例、实际覆盖限制与退出码见 [Realtime 系统级验收](VALIDATION.md#realtime-系统级黑盒自动验收) 及 [性能对照](REALTIME_PERFORMANCE.md)。


## 一次配置，一键统一验收

推荐已具备原三个专用测试 App/SDK Key、授权 WAV 和转写参考的开发环境选择 `all`。只修改本地 `.env.test`，不需要逐个运行 suite：
```dotenv
OD_ACCEPTANCE_SUITE=all
OD_ACCEPTANCE_EXPECT_CAPACITY=5
OD_ACCEPTANCE_MAX_TURNS=auto
OD_ACCEPTANCE_MAX_CONNECTIONS=auto
OD_ACCEPTANCE_TIMEOUT=60
OD_ACCEPTANCE_GLOBAL_TIMEOUT=300
```
容量 5 是示例，必须替换为独占、空闲测试 Gateway 实际配置的 N（1–16）。N ≥ 并发设置（默认2）才能同时验收 C01；若之前将测试环境改成单槽，先按正常维护流程恢复实际原容量。脚本不改 Gateway、Head 或 Stage，不自动扩容、不探测未知生产容量。C02 持有 N 路并验证第 N+1 路被拒绝后释放及重新准入，最多 N+2 次建连；R02 持有 N 路、同样验证拒绝、异常断开自身一路并重入（必要时等待35秒一次），保持其他 N-1 路，最多 N+3 次建连。两项不主动生成。N=5、并发2时全套计划33轮、47连接；N=10、并发2时33轮、57连接。最大 N=16、并发8时全套最多39轮、75连接（其他 suite 的64连接硬上限不变）。`auto` 仅取本次固定计划，无超额或自动追加预算；显式数值仍是硬上限。实际执行仍需原 `OD_TEST_RUN=1` 和 `OD_TEST_CONFIRM_TARGET=1`，仅 staging。

V04 在统一验收中使用单独的测试 App，原 API 测试 App 保持真实 TTS（V02/性能不混入夹具）。一次配置如下：
1. 在同一测试宿主机上的 Console 中，新建专用 vLLM TTS Provider，Base URL=`http://127.0.0.1:18199/v1`，API Key 由操作者本地生成（`python3 -c 'import secrets; print("od_fixture_"+secrets.token_hex(32))'`），勿提交仓库或发送聊天。模型、voice、language 与 [受控真实链路专项](VALIDATION.md#v04-受控真实链路专项只在专用测试环境执行) 相同。TTS Worker 必须在同一宿主机且使用 host 网络；无需在 Console 调用预览/刷新探测。不要对外暴露此地址。
2. 单独的 V04 测试 App 绑定该 Provider，沿用实际流式 ASR/Judge/LLM、允许语义策略覆盖、无外部工具。把该 App 的 SDK Key 填入 `OD_ACCEPTANCE_INTERRUPT_API_KEY`；把上述 synthetic Provider Key 填入 `OD_ACCEPTANCE_V04_FIXTURE_TOKEN`；确认此独立绑定后设置 `OD_ACCEPTANCE_V04_FIXTURE_CONFIRMED=1`。默认端口18199（若改端口，两处一致）。已有三枚 Key 不变。SDK Key 与 Provider Key 不是同一个。
3. 保留先前两份 V04 授权 WAV 及实际转写参考。脚本在 V04 开始时自动启动/结束本机定速 fixture，验证任务专属 PCM 指纹后才发送麦克风数据，并检查正例旧回复取消1次、新回复及负例正常完成2次。未正确绑定可能已产生首个旧回复的 LLM 请求；PCM 不匹配时立即 BLOCKED，不再发音频、不重试。缺凭据、缺 WAV 或未确认绑定时跳过该项并报告 BLOCKED，不使用普通 API App 替代。

完成一次配置后，每次只运行：
```sh
~/.venvs/omniduplex-test/bin/python scripts/realtime-acceptance.py
```
无需额外参数或另一终端启动 fixture。原 `full` 十项行为不变。统一 `all` 运行18个现场用例（R01为受控模拟 Provider 的部署集成，不代表实际供应商故障）；R01 未配置单独阻塞，V04 的原有严格断言不变。同时自动运行 J01/J02/J03 确定性 Native 判定检查（与现场结果分开），并自动尝试隔离 R01 本地 HTTP/SSE 故障夹具（使用已安装的 `~/.venvs/omniduplex-offline-test` 或当前 Python；缺依赖报告 BLOCKED，不自动安装）。本地测试不算真实供应商通过。总结果未覆盖实时项仍是 BLOCKED；真实 FAIL 始终优先、不能假装全绿。JSON 报告区分 `implemented_online_status`、现场通过数量、`offline_cases` 和 `unverified_live_cases`，不记录凭据或音频正文。缺单项前置条件仅阻塞相应项；全局鉴权、预算、清理或真实断言失败仍停止后续实测。

### C03 并发取消（已实现，待真实验收）

统一 all 自动运行 C03，复用既有基础测试 App/SDK Key、仅文本及允许客户端覆盖，无额外 Key/录音/定速 TTS。必须为独占 staging、至少两路会话容量。脚本请求每轮最多192输出 token（这是客户端请求，不代表实际供应商账单上限），最多3轮/2连接、无重试。双路分别收到非空、已关联的文本增量后立即只对 A 的 response_id 发 cancel；A 必须收到实际 Native 的 client_cancelled 终态，逐个校验取消时部分文本/终态与原 response/item，B 必须在 A 取消确认后继续同一原回复的非空增量并精确答完，A 同一 WebSocket 再次精确回答新校验码。两路完整生命周期与有限迟到输出窗口、后续旧ID围栏；不声称GPU调度或物理音频播放。无实际重叠或取消后 peer 增量证据时 BLOCKED，不因已有 response.created 而 PASS；仅已确认两路关闭、没有未知错误、所有尝试均有严格终态的一般证据不足可继续后续独立 all 项。独立 suite=cancel 可调试，仍需同一授权和3轮/2连接预算。未对真实模型实际执行。

C03 的主动取消遵循当前 OD-v2 Gateway SharedSession 防迟到策略：一旦已发送关联 A response_id 的 cancel，Gateway 会过滤后续 granular `response.output_text.*` / `response.content_part.*` / `response.output_item.*`，仍转发原 `conversation.item.done` 与 `response.done`。因此仅已观察有效输出且确已定向取消的 A 接受这一终态组合；要求同一原 item/response、相互完全一致的终态快照、实际文本为已观察前缀的合法延伸、明确取消原因、无后续增量。B、恢复问答及普通回复仍严格要求完整生命周期。取消与正常完成竞态只能 BLOCKED，不能 PASS；报告以 `gateway_guarded_cancel_terminal` 布尔值标记这一合法投影。


### R01 专用模拟 LLM 的一次配置

仅在专用 staging Gateway、两路空闲会话的开发环境；实际 API LLM Worker 与 runner 同一 Linux 宿主机（`docker inspect omniduplex-stages-llm-api-1 --format '{{.HostConfig.NetworkMode}}'` 应为 `host`）。Console API 容器使用桥接网络，不能用它自身的 127.0.0.1 查询宿主机目录。每个 Provider preset 在同一 issuer 唯一，保留已有 vLLM/V04，不改真实供应商。仅在 **Xinference preset 未被业务使用** 时采用以下流程；若已绑定其他应用，停止，不覆盖现有配置。

1. 在宿主机读取 Console API 所在 Docker 网络网关 IP：
   ```sh
   docker inspect omniduplex-console-api-1 --format '{{range .NetworkSettings.Networks}}{{.Gateway}}{{"\n"}}{{end}}'
   ```
   选择该 Console API 所连接的本机私有 Docker bridge 网关。禁止公共地址、任意网卡地址、0.0.0.0、域名；runner 验证显式指定的 RFC1918 地址实际分配给本机标准 Docker bridge。不修改防火墙或容器网络。
2. 生成一次随机专用 Provider token（不要贴到聊天或仓库）：`printf 'od_fixture_%s\n' "$(openssl rand -hex 32)"`。先在原 .env.test（保留600权限）追加下列字段；端口18198默认，不必改。IP和token需填写实际值，App Key、确认值在配置后补齐：
   ```dotenv
   OD_ACCEPTANCE_R01_FIXTURE_HOST=
   OD_ACCEPTANCE_R01_FIXTURE_TOKEN=
   OD_ACCEPTANCE_FAULT_API_KEY=
   OD_ACCEPTANCE_R01_FIXTURE_CONFIRMED=0
   # OD_ACCEPTANCE_R01_FIXTURE_PORT=18198
   ```
3. 先启动一次临时只读目录（默认120秒；仅认证 GET /v1/models，不接受推理或故障注入）：
   ```sh
   ~/.venvs/omniduplex-test/bin/python scripts/realtime-r01-catalog-fixture.py --confirm-staging
   ```
   Console 选未被业务占用的 Xinference Provider，Base URL 为该命令显示的 `http://实际Docker网关IP:18198/v1`，API Key 为第2步 token。在“批量添加”中选择唯一模型 `qwen3.5`（LLM），保存/启用。该模型名仅为现有 Xinference-compatible 适配器的协议标识，不部署模型。若窗口超时，重新启动只读目录即可，无推理费用。设置完成退出目录（Ctrl-C）。
4. 创建只用于 R01 的新 App，选择上述 LLM，仅文本输入/输出，允许客户端配置覆盖，关闭所有 MCP/Function 工具，不启用 thinking，系统提示词为空或精确为 `R01 isolated fixture; synthetic test only.`，最大输出64 tokens。生成独立 SDK Key填入 `OD_ACCEPTANCE_FAULT_API_KEY`，确认绑定正确后设 `OD_ACCEPTANCE_R01_FIXTURE_CONFIRMED=1`。应用不能用于业务，也不能复用普通/性能/V04 App 的 Key；App SDK Key 与 Provider token 不能互换。
5. 已有 .env.test 执行/目标确认开关与 staging 保持原样。独立专项：
   ```sh
   OD_ACCEPTANCE_SUITE=fault OD_ACCEPTANCE_MAX_TURNS=auto OD_ACCEPTANCE_MAX_CONNECTIONS=auto ~/.venvs/omniduplex-test/bin/python scripts/realtime-acceptance.py
   ```
   或原 all 无参命令按固定计划自动执行 R01。测试时仅在上述已验证本机私有 bridge 短期启动带鉴权的故障夹具、结束即停止，不接受任意对话或外部请求。总上限4次文本生成、2次建连、无ASR/TTS，无额外依赖。先用唯一随机校验回复及 fixture 鉴权计数证明实际路由，才执行一次 HTTP503；若误绑真实模型，低上限的路由探针本身可能产生一笔真实费用，立即停止、不触发故障、不重试。故障受真实部署 Gateway/Native/Worker 处理，要求另一路实际非空输出在故障前后继续、故障原WS恢复准确随机码、正确失败终态及无迟到输出、4次唯一请求和 fixture 完整统计。任何不一致不得 PASS。报告 `real_supplier_fault_verified=false`，即使受控 R01 通过也不证明实际供应商故障、真实模型或 GPU 故障。既有非法 SSE 离线回归不变。测试完保留 App 仅作专用测试或禁用，不把 fixture token 用到业务。

### 流式 ASR final 性能测试

`python scripts/realtime-asr-performance.py` 复用现有 `.env.test` 的 API 测试 App Key、PCM16 单声道 16k WAV、语音结束采样点、并发、warmup、重复及预算。选择配置流式 ASR 的专用 API App（忽略通用 OD_PERF_PROFILE），默认 dry-run，不联网。真实模式必须明确确认目标与费用。使用原全链路 Realtime 协议、实际应用 VAD、20ms 实时送流及完整回复/显式会话关闭，所以仍可能运行 Judge/LLM/TTS 并产生对应费用。当前产品禁止自动回复会跳过最终 ASR 提交，**本程序不假装能够隔离 ASR-only**。

核心指标为语音结束送流→final、端点→final、commit→final，首 partial 辅助。只有真实匹配 final 的同一输入与正常送流节奏才进入统计；Stage0 独立时间来自已匹配 trace 单一请求，缺失 NOT_OBSERVED，不以客户端时间冒充。未观测实际流式证据标 unknown（不以缺少 partial 推断 batch）。下游失败但此前已观察 final 的样本保留，整体不能判通过。报告位于 `test-results/asr-performance/run-*/report.json`、`turns.csv`。

无需新增真实测试，使用 `python scripts/realtime-asr-performance.py --from-report test-results/performance/run-<id>/report.json` 从历史全链路报告提取 final 延迟。该模式不读取 API Key、不联网、不写报告，按真实流式证据及并发分组。


### API LLM 文本性能专项

`python scripts/realtime-llm-performance.py` 复用现有 `.env.test`（API App Key、并发、重复、warmup、预算、`OD_PERF_MAX_OUTPUT_TOKENS`，默认128）。无需 WAV、新 Key 或新增环境变量，忽略通用 OD_PERF_PROFILE，只用 API App。前提：专用实际绑定 API LLM 的测试应用、无工具/MCP/外部知识库、允许客户端纯文本输出、手动 response.create 和输出 token 上限；提示词仅为中性测试，不应引入外部副作用。公开 SDK 不暴露上游 route/model proof，应用身份由操作者确认，报告标明 operator_configured_not_verified；Gateway 内部仍确认本应用实际授权路由。实际 text-only session.updated 或无工具、输出 cap 回读不满足即在生成前停止，不自动换 App/模型。

每轮固定长度独立校验文本（并发/轮次编号不同），传入 conversation.item.create，确认其 added 后显式发 response.create。只接受有相同响应与输出 item 的纯文本增量和完整终态；拒绝工具、音频、串轮、错误或不同文本，不自动重试。普通 typed text Cascade 直达 Stage2；不经过 ASR、VAD、Judge、TTS。反复测试复用同一 Realtime session，历史会增长，不将不同轮视为空白会话。用户必须确认已独占试验环境、无副作用工具及检索，明确真实 LLM 供应商可能计费；请求 token cap 不是供应商账单上限。

客户端 response.create 本地发送→首个非空白文本增量为 TTFT；同时报告首次用户文本发送→首文本、response.create→完成、首文本→完成。Gateway TTFT 是 Gateway 自己输入观测→首文本，response.created→done 另列，Stage2 使用匹配 response/input trace 的原生请求首/总，不混时钟。缺失 trace 时保留客户端成功样本但 status=partial，意外 Stage 或错误关联失败。报告 token_source=response_usage/native_stage 的明确计数，分别统计，不将字符或含推理/缓存未知的计数冒充实际可见生成 TPS；无观察值为 null。报告 `test-results/llm-performance/run-*/report.json`、`turns.csv`，均脱敏。默认 dry-run；确认后：
```sh
OD_TEST_RUN=1 OD_TEST_CONFIRM_TARGET=1 OD_PERF_CONCURRENCY=5 OD_PERF_REPEATS=1 OD_PERF_WARMUP=0 OD_PERF_MAX_TURNS=5 OD_PERF_MAX_RUN_SECONDS=180 python scripts/realtime-llm-performance.py
```

### VAD 判停性能专项

独立的 Native CPU 离线回放复用同一 `.env.test` 的 WAV、语音结束标注和有限预算；在推理主机直接运行 `scripts/realtime-vad-performance.py`，不使用应用 Key 或 Gateway、不请求任何 Provider。也支持从既有在线报告无费抽取端点统计。命令、期望、三档参数、执行资源和测量边界见 [独立 VAD 判停性能专项](REALTIME_PERFORMANCE.md#独立-vad-判停性能专项)。

## IJ/RJ 判定专项

只验证策略和协议，不调整 IJ/RJ 提示词或判定策略。已有本地离线测试依赖时，直接执行，不读取 .env.test、不中转凭据、不连接 Gateway 或 Provider：

```sh
~/.venvs/omniduplex-offline-test/bin/python scripts/realtime-acceptance.py --suite judge-offline
```

J01（文本最终 RJ）、J02（音频 final RJ）、J03（流式 partial IJ）运行明确列出的生产 Native 代码测试，模型输出由本地确定性 Stage fixture 注入。不会将模拟决定当成真实模型判定或实际播放；缺依赖/跳过均 BLOCKED。可用现有 offline venv，或在安装项目离线依赖的当前 Python 运行，不自动安装。

现场专项沿用已配置的 OD_PERF_API_KEY（允许改变输入/打断策略、音频输出、无工具、实际流式 ASR）及已有 V04 两份 WAV/参考。不新增密钥。一次授权执行（预算10轮/6连接，可能产生真实模型费用）：

```sh
OD_ACCEPTANCE_SUITE=judge OD_ACCEPTANCE_MAX_TURNS=10 OD_ACCEPTANCE_MAX_CONNECTIONS=6 ~/.venvs/omniduplex-test/bin/python scripts/realtime-acceptance.py
```

可直接将这三个设置写入 .env.test，随后只运行原命令。仍须原有 OD_TEST_RUN=1、OD_TEST_CONFIRM_TARGET=1。先使用 OD_TEST_RUN=0 查看计划。推荐每用例60秒、全局300秒；若原文件配置了更低超时，需显式调整。J04 是公开文字判定事件和实际输出生命周期：空闲 YES/NO，旧有声生成中的 YES/NO。V04 保留流式语音正/负对照及原严格断言。真实模型对指定语句的判断可能与预期不同，这属于现场不通过/证据不足，不能靠离线 PASS、重复请求或放宽条件掩盖。J04 若旧生成过快结束，不能声称验证了重叠；必要时用既有受控环境另验证，不自动重试。批处理/流式音频最终私有 RJ、文本无 IJ 调用和 IJ KEEP/WAIT 的实际调用与结果在离线 Native 测试观察，OD-v2 不暴露私有标签；V02 的 batch/streaming ASR 差异仍保留。尚无独立现场 batch RJ 正/负专项；不以 J02 替代部署验证。全验收 all 自动包含 J04 与 J01–J03 离线结果、原 V04；固定预算的用户注意加6轮及4连接或设置 auto。原 Full/Smoke 不变。

### J04 未确认判定排查

J04 的空闲负例使用「这条是备注，不用回复。」，重叠负例使用「嗯，我只是附和，这条不用回复。」（不用回复不等于停止旧播放）。原「嗯嗯，我在听。」保留为独立、可选的人工模型质量观察：新建仅文本输入＋音频输出的语义打断会话，发送该原句，观察关联的 text_released/text_listen，记录实际判断；尤其空闲时它可能表示邀请开口，不能规定一定 NO。此观察不自动运行、不计入 J04、需要操作者另行授权真实请求。

每个控制独立会话；只有已取得明确、正确关联但相反的最终判定（judge_expected_reply/ignore），且确认该会话显式关闭、关闭阶段未收到服务器错误或冲突的决定/协议事件时，才继续剩余控制。在报告中保留其 FAIL、reason 及 session_close_confirmed；总体仍 FAIL。J04 触发 fallback/cancelled 仍为 BLOCKED（已有其他控制失败时总体 FAIL），认证、传输、协议、预算、超时及不确定关闭仍停止后续控制，后续未运行不能当失败；离线 J01–J03 与真实模型结果分别报告。新版报告的 `checks.judge_controls` 包含 idle_yes、idle_no、overlap_yes、overlap_no 各自状态、阶段、固定类别决策计数及关闭时的决策/响应计数。关闭期间收到 `text_released` 或模型响应不能令 fallback 通过。未运行控制为 NOT_RUN；计数不保留原文、原始 ID、音频或模型内容。

Native Head 的 `text overlap judge fallback cause=<固定原因> budget=<固定区间> probe_budget=<状态>` 每次实际 fallback 最多记一行。原 1s deadline（含 Stage submit、结果、清理及 owner mailbox 消费）不改：
- `cause=unknown_verdict`：最终标签不明确，或操作异常后没有得到明确标签；原有 exception_class 行可辨异常。不能由此假设实际输出是什么。
- `cause=deadline_expired`：mailbox 消费时已超时。 `probe_budget=within` 表示 probe 完成早于 deadline、但 mailbox 消费越过它；`probe_budget=expired` 表示 probe 完成时已超时（包括 Stage提交/结果/清理总开销）。两者均不能据此推断具体模型质量。
- `cause=owner_changed` / `response_changed`：旧所有权或响应已变化，不能对新响应使用陈旧决定。
- `budget=expired/remaining_le_500ms/remaining_gt_500ms` 仅为 deadline 余量的固定区间；`probe_budget=unknown` 表示未提供探针完成时间（例如立即策略的直接内部调用）。不新增公开事件、不暴露私有标签文本，不重试、不改策略。

只查 J04（避免另外执行 V04），沿用同一 .env.test 及 API staging App 的既有 SDK Key：

```sh
OD_ACCEPTANCE_SUITE=judge-text OD_ACCEPTANCE_MAX_TURNS=6 OD_ACCEPTANCE_MAX_CONNECTIONS=4 ~/.venvs/omniduplex-test/bin/python scripts/realtime-acceptance.py
```

`judge-text` 仅选择 J04，其他组不运行；先设置 OD_TEST_RUN=0 预览。或者继续使用原 `judge` 套件（J04 BLOCKED 时原有 fail-fast 停止 V04）。实际生成可能计费。升级 Native Head 仅为新增进一步诊断日志；测试脚本的新报告无需服务升级。已有旧日志或旧报告无法反推新增字段。

### Realtime 媒体增量与被动判定精简

更新 Console API + Native Head 后执行既有验收脚本；Gateway 音频/字幕 delta 携带 Native 重快照时返回 `redundant_media_trace_snapshot`，保留其他关联、PCM、生命周期和 ACK 断言。现有 `wire_traffic` 逐事件记录真实已接收 JSON 字节（不记录原文）；Playground 的导出日志媒体字段是占位，不能直接用它推算线上流量节省。查看 `docs/REALTIME_WIRE.md` 的被动重叠复验方式；无需额外测试密钥或改变判断策略。
