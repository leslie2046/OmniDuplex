# 原生 API TTS Stage

`cascade` 同时启动本地 Talker、Code2Wav 和独立 CPU 容器 `tts-api`。绑定 API TTS 模型的应用走 API TTS，沿用服务默认模型的应用走本地 Talker 和 Code2Wav。两条链路复用同一套 ASR、Response Judge 和 LLM Stage。

在 API 路径上，Head 按响应 ID 把 LLM 的可朗读文本增量经私有 Unix Socket 送给 Worker，同时收取 24 kHz 单声道 PCM16。纯文本响应、Judge 拒绝和只有工具调用的响应跳过合成。工具续推产生新的合成请求。Realtime 事件、Smart Turn、重叠策略和播放取消沿用原生会话。

<a id="provider-connection-lifecycle"></a>

## 新 API TTS Provider / Model 接入规则：流式合成与连接生命周期（强制）

新增 TTS Provider/Model 必须遵守 [ASR／LLM／TTS 通用性能及生命周期接入规则](API_PROVIDER.md#provider-connection-lifecycle)，每个模型不得任意省略以下三项：

1. **凭据/配置缓存必须接入。** 使用已有 Worker 版本化 Resolver cache（`OMNI_API_RESOLVER_CACHE_TTL_S` 默认600秒，0禁用，允许0–3600），真实任务仍做权威权限/版本验证；命中不重复解密、构建/传输全量音色目录或配置，保留参数/密钥轮换失效、租户隔离与 fail closed。
2. **可安全跨轮复用的协议必须实现同会话多轮连接复用。** 已鉴权、相同路由/模型/凭据版本/初始化参数（含音色等）、真实成功终态且无未决数据时才可归入有界池，实际回复独占借用。不能证明成功终态、重置或分段隔离时按协议逐回复关连；HTTP若未来重新接入，按实际协议使用有界授权作用域连接池，不发空请求。保留正常 close、尾部 flush、错误/取消/会话关闭并回收、过期/失效 socket 非阻塞退役，不重复推理或播放。
3. **官方确认支持空闲连接级就绪的协议必须实现会话级异步预连接。** 仅在已鉴权且确认音频输出、选择具体 API TTS 模型的 Realtime 会话创建后启动，现有 `OMNI_TTS_PRECONNECT=1` 默认开启，Seed3 保留单独关闭开关；不阻塞 session ready，不提前发送真实或虚假文本、空合成/flush，也不遍连供应商。实际输入优先，失败、过期、容量不足或未ready安全回退，官方配额、空闲限制与是否计费分别验证。

每项无法实现或不适用时，必须在 [通用接入清单](API_PROVIDER.md#provider-acceptance-checklist) 中给模型/接口的官方证据、原因、替代方案、实现和验证状态，不允许只写“不支持”。未测性能或安全能力不标为已验证。

### TTS 专项实现要求

新增 TTS Provider/Model 除上述三项及通用规则外，必须对照官方协议明确 `streaming_input/output`、`input_mode`、`transport`、`session_reuse` 及预连接能力；仅单回复内增量和跨回复物理连接复用不是同一能力。实际可朗读首片文本到达时立即按受支持的 delta/sentence 策略追加，不等待完整答案；真实非流式 model 才聚合整段，按协议冲刷真实短尾。保留 [富文本朗读规则](#tts-text-rendering) 的独立 TTS 文本投影（原回复与工具历史不改）；抑制空文本/控制帧和不可朗读片段，不将表格、代码块或格式标识误送供应商。不能为首音削弱语义、必要分段或产生重复播报。纯文本输出、Judge 拒绝、仅工具调用及无可朗读内容均不合成。

逐模型验证首文本在模型启动阶段能否独立提交、首 PCM 是否真实早于 LLM 完成（流式模型）、真实音频格式、短尾 flush、断句、连续性及听感、取消后无迟到音频、下一轮恢复、正确终态与复用；按实际需求检查首文本/首次合法发送→首PCM、合成总耗时和连接命中状态。对非流式或无法保证音频/终态隔离的协议，按本节例外流程明确限制，不虚构增量或安全复用。

## Realtime 会话 API TTS 预连接

`.env.pipeline` 中 `OMNI_TTS_PRECONNECT` 默认 `1`，显式 `0`（或空值、非 1）关闭全部预连。原 `OMNI_TTS_SEED3_PRECONNECT` 保留默认 `1`，作为 Seed3 独立关闭开关；任一适用开关为 0 即关闭。Head 与 TTS Worker 应同配置。不得在容器启动时连接所有 Provider：仅在已鉴权、已确认音频输出且绑定单一 API TTS 模型的 Realtime 会话完成配置后，异步请求 Worker，**不阻塞 session ready**。实际配置经权威 Resolver 解析后，由 YAML 声明与对应 adapter 决定是否以及如何预连。

| API TTS 适配器 | 预连接做到的阶段 | 留给实际合成请求 |
| --- | --- | --- |
| 豆包 Seed TTS 3.0 | [JSON WS](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-websocket?lang=zh) init 后确认 ready | text、flush |
| 豆包 Seed ICL 2.0 | [V3 WS](https://docs.volcengine.com/docs/doubao-voice/websocket-bidirectional-streaming-v3?lang=en) StartConnection → ConnectionStarted | StartSession、真实文本及任务终止 |
| Qwen3-TTS Realtime | [WS 建连](https://help.aliyun.com/en/model-studio/qwen-tts-realtime-client-events)及 session.created | session.update、真实文本及 session.finish |
| 千问 AI 平台、百炼 Audio 4 | [北京 WebSocket 握手](https://platform.qianwenai.com/docs/api-reference/speech-synthesis/qwen-audio-tts/websocket-api) | 首段真实文本到达后才启动任务 |
| Qwen Audio 3.1、CosyVoice | [Qwen WS](https://help.aliyun.com/en/model-studio/qwen-audio-tts-websocket-api)、[CosyVoice WS](https://www.alibabacloud.com/help/en/model-studio/cosyvoice-client-events)握手 | run-task、continue-task 真文本、finish-task |
| MiniMax | [WS](https://platform.minimax.io/docs/api-reference/speech-t2a-websocket) connected_success | task_start、真实文本、task_finish |
| 讯飞 x5 / x6 | [标准版](https://www.xfyun.cn/doc/spark/reproduction.html)及[多风格版](https://www.xfyun.cn/doc/spark/voiceclone.html)签名 WebSocket 握手 | 首个带实际请求数据的合成帧；x6 仍完整文本 |
| vLLM-Omni WS | [固定源码](https://github.com/vllm-project/vllm-omni/blob/01f5a2e29a4b5ee3717a152122e33ae645950a97/vllm_omni/entrypoints/openai/serving_speech_stream.py)接受 WS | session.config 与真实 utterance |

上述连接级步骤不提交文字、音频、空任务、flush 或推理请求。只有 Seed3 完成合成参数初始化；其它 Provider 保留正式任务启动给实际调用，可省上传输握手及相应连接确认，但不能省去正式任务初始化。不宣称供应商握手或空闲连接免费：[Seed3 计费说明](https://docs.volcengine.com/docs/doubao-voice/billing-instructions?lang=zh)及其它实际账号的连接费用、配额和空闲规则需分别实测。不能接受未确认开销的部署应显式关掉开关，旧 Seed3 显式 0 仍有效。HTTP TTS adapter/fallback 已退役，不发送 HTTP 空合成；本地 Talker/Code2Wav 无外部 TTS 连接，未来 HTTP adapter 未经单独协议确认不做投机请求。

- 已选 API TTS 连接才预热，Head 最多 6 个在途提示；Worker 最多 6 个预连接且不超实际容量，正常请求优先，无投机排队、重试或保活。Seed3 未用 ready 连接最多保留 10 秒，其他未配置/未启动真实任务的连接从握手开始最多保留 5 秒（尤其 vLLM 初始配置 10 秒及讯飞上行超时约 10 秒；本地策略、扫除间隔 2 秒，借用时同步检查）。即使上游提前关，也按需新建；未使用直接断开原始 transport，不发空合成/结束任务命令。
- 实际请求仍逐任务核对权威 Resolver、凭据版本及路由。预连接以完整会话、供应商、模型、端点、凭据、音色及参数快照隔离。首次借用仅限当前未使用连接，校验 OPEN、期限、范围及是否存在异常未消费帧；若不匹配、超时或迟到数据则丢弃，按需新建。任务先于投机握手完成时先标记投机永远不可借出，再取消并后台清理；仍占用有界投机槽至清理完成，不等待投机完成或 close ACK 才开始实际已独立鉴权的新连接。废弃投机最多与新连接短暂同时处于清理/建连阶段，旧连接不接受真实合成文本。
- 凭据/应用/音色变化、关闭或纯文本切换取消/退休未用连接；借出时发现过期、范围变化、远端关闭或异常预连帧的旧socket立即从可复用集合摘除，后台最多16个退休清理任务，单个最多1.25秒；超期或队列满强制本地断开已退休的transport，不阻塞前台。真实会话关闭/Worker停止等待或收割已退休资源。已开始的任务仍遵循正常结束策略，不改变跨轮复用能力。Qwen3 Realtime、MiniMax、讯飞即使首次命中预连，实际合成结束也关闭 WS。正常 Seed3/Qwen Audio/CosyVoice/Seed ICL/vLLM 已成功完成任务后的连接仍遵循原有复用和闲置策略。
- Stage5 `omni_api_tts_ws_preconnected=true` 指首次实际使用预连接的 socket（不同供应商省去的阶段见上表）；`reused` 为曾成功完成真实合成后的跨轮复用，`fresh` 为实际新建，缺证据为 unknown。固定日志 `API TTS preconnect ... outcome=attempt/ready/skipped/unsupported/stale/cancelled/failed` 与 pool 退役原因记录真实结果，不记录密钥、内容或音频。真实供应商验证需分别比较首次、复用、回退和未使用连接开销。

## 配置与运行

先按 [托管级联](API_LLM.md#console-托管-api-llm-模型)配置动态 Head 和路由签名。单 Head 共享部署时，Console 的 `OD_CASCADE_UPSTREAM` 和 `OD_CASCADE_MANAGED_UPSTREAM` 指向同一个级联 Head 地址。

配置了托管级联 Head 后，Console 会提供 API TTS 模型绑定。在 `.env.console` 配置：

```dotenv
OD_SHARED_CASCADE=true
OD_API_TTS_RESOLVE_TOKEN=<independent-tts-resolver-token>
```

在 API Head 使用的 `.env.pipeline` 配置：

```dotenv
OMNI_TTS_API_RESOLVE_URL=https://console.internal/internal/omniduplex/api-tts/resolve
OMNI_TTS_API_RESOLVE_TOKEN=<same-tts-resolver-token>
# OMNI_TTS_API_MAX_CONCURRENT=4
```

解析路径固定为 `/internal/omniduplex/api-tts/resolve`。跨主机使用私有 HTTPS，同一宿主机可使用 Console 的 loopback resolver。供应商端点和 API Key 在 Console「模型供应商」配置，应用在「模型配置」选择 TTS 模型、音色和参数。此前写在 `.env.pipeline` 的静态供应商配置可移除。

构建包含新 Stage 的 Native 镜像，并设置部署使用的 `OMNI_IMAGE`。从 API-only TTS 或纯本地拓扑切换时，先排空并用原配置停止当前部署，再用新镜像和 Compose 配置启动。为本地 Talker 和 Code2Wav 预留原生级联的 GPU 容量。供应商或音色变更在新会话使用更新后的绑定。

```sh
sh scripts/pipeline.sh cascade start
sh scripts/pipeline.sh cascade verify
sh scripts/pipeline.sh cascade api-status tts-api
sh scripts/pipeline.sh cascade restart tts-api
```

`api-status` 显示 Worker 的并发容量、在途量和接收/拒绝/释放计数。`OMNI_TTS_API_MAX_CONCURRENT` 默认为 4。

模型目录、供应商到实际适配器的关系和音色管理能力由同一份 `tts_providers.yaml` 声明。模型的 `console_enabled` 控制当前目录可见项，旧有合法直接绑定不因隐藏目录而被删除；已退役 HTTP TTS 仍无有效适配器。预置/复刻/账号音色的刷新能力、可见来源、目录凭据类别由已验证的模型配置决定，Console 无需针对具体模型 ID 重复维护判断。声明的适配器必须是已实现的协议，不能通过客户参数执行任意 adapter 或绕过认证／音色限制。

可用字段、数值范围、单位、语言选项和默认值由 Provider 与模型共同决定。应用未设置的参数继承 YAML 默认值。供应商可按音色、授权和资源版本进一步限制可用语言及风格。 [参数目录](../plugins/omniduplex_native/tts_providers.yaml)

语音合成提示词使用 `instructions` 字段，可描述播报的语气、情绪和风格。千问 Audio 和适用的 CosyVoice 模型使用 `instruction`，豆包 Seed ICL 2.0 使用 `context_texts`，Seed TTS 3.0 使用 `voice_settings.instructions`，vLLM-Omni 使用 `instructions`。留空使用模型默认风格。

## Console 托管模型

迁移 `0040` 由主分支统一全级联，`0041` 增加应用 TTS 绑定及 `provider_voices`。曾运行旧草稿迁移的库可能显示 `0040`，但仍保留原来的两种级联标识。升级前核对 `apps_model_check`、`apps.tts_model_id`、`apps.tts_parameters` 及 `provider_voices`。若发现旧草稿结构，先评估数据保留需求，再从升级前备份恢复或制定修复方案。直接改 Alembic 版本标记无法执行全级联的数据迁移。

「模型供应商」展示预置 TTS 模型。保存连接后自动登记预置项，升级后 Console 启动会补齐缺少的预置项。MiniMax 目录提供 `speech-2.8-hd` 和 `speech-2.8-turbo`。千问目录提供 [千问 AI 平台和百炼北京连接](CONSOLE.md#qianwen-audio-4) 可用的 `qwen-audio-4-tts`，以及 `qwen-audio-3.1-tts-flash`、`qwen3-tts-flash-realtime`、`cosyvoice-v3.5-flash` 和 `cosyvoice-v3.5-plus`。已绑定旧模型的应用可继续使用原有配置，新绑定从当前目录选择。自托管 vLLM 支持手动添加兼容的 TTS 模型。

所有模型音色管理页默认仅读取已保存目录、手工音色和既有预置；只有管理员点击「刷新音色」才调用支持同步模型的供应商目录接口。打开页面、切换模型、重新加载网页、搜索和分页不会触发供应商同步。MiniMax 调用 [Get Voice](https://platform.minimax.io/docs/guides/speech-voice-management) 同步系统和复刻音色。百炼的 [`list_voice`](https://help.aliyun.com/zh/model-studio/voice-clone-design-http-api) 同步 Qwen Audio 3.1 TTS Flash 和 CosyVoice 3.5 中与当前模型匹配、状态可用的克隆及设计音色，千问系统音色沿用官方预置。CosyVoice 3.5 使用账号音色，Qwen3 TTS Flash Realtime 使用系统预置。

迁移 `0044` 保存每个模型最近一次成功同步的结果。刷新使用已保存的连接和凭据，刷新失败时保留上次结果。已有音色 ID 可手动添加。其他供应商的批量导入接受由名称和 ID 组成的两列 CSV。默认音色及已被应用引用的音色有删除保护。

讯飞的连接配置分别填写同一应用的 APPID、APIKey 和 APISecret。火山引擎可选择新版 API Key 或旧版 App ID 与 Access Key。界面按鉴权方式收集完整凭据，保存后只显示已配置状态。管理 API 继续支持加密存储使用的 JSON 字段格式，讯飞使用 `app_id`、`key`、`secret`，火山引擎旧版使用 `app_id`、`key`。模型单独配置的凭据优先于供应商凭据。历史讯飞凭据格式错误时试听接口返回 `invalid_xfyun_credentials`，更新对应凭据或清除模型覆盖可恢复继承。

讯飞 `x5_clone`、`x6_clone`、豆包 `seed-icl-2.0` 等账号音色模型需要先在供应商平台取得与模型匹配的音色 ID。将至少一个音色添加到对应模型并启用连接和模型后，应用可选择该模型。

在应用「模型配置 → 语音合成」选择已启用的 API TTS 模型，或选择「沿用服务默认模型」使用本地 Qwen3-TTS。ASR、LLM 和 TTS 的模型选择独立应用。只绑定 API TTS 时，托管 Head 使用本地 LLM。Playground 继承应用设置，允许客户端覆盖时可在下一次调试连接前临时修改。每个 API TTS 响应由 Worker 权威校验已授权模型版本；按 [版本化凭据/配置缓存](API_PROVIDER.md#provider-connection-lifecycle) 复用已验证配置，模型、目录或连接版本变化使旧绑定失效。

## Provider

接口能力、默认地址和系统音色按 Provider 和模型版本登记。下表是当前 OmniDuplex 适配器的实现（并非对供应商所有接口的能力承诺）。账号新增、设计或复刻的音色可在 Console 配置。 [Provider YAML](../plugins/omniduplex_native/tts_providers.yaml) · [合成适配器](../plugins/omniduplex_native/api_tts.py)

| Provider | 当前新绑定可选模型/资源 ID | 合成协议与文本输入方式 | LLM 完成前可送文本合成 | 流式音频输出 | 同一 Realtime 会话跨回复复用 WS | Realtime 建连时预连 |
| --- | --- | --- | --- | --- | --- | --- |
| `qwen_audio` | `qwen-audio-4-tts` | 千问 AI 平台和百炼双向 WebSocket，增量追加文本，服务端断句 | 是 | 是 | 是 | 默认开启，可禁用，仅握手 |
| `qwen_audio` | `qwen-audio-3.1-tts-flash` | 双向 WebSocket，持续追加文本，服务端断句 | 是 | 是 | 是 | 默认开启，可禁用：仅连接级 |
| `qwen_realtime` | `qwen3-tts-flash-realtime` | Realtime WebSocket，`server_commit`；`session.finish` 刷新尾部 | 是 | 是 | 否 | 默认开启，可禁用：仅连接级 |
| `cosyvoice` | `cosyvoice-v3.5-flash`、`cosyvoice-v3.5-plus` | 双向 WebSocket，持续追加文本，完整句触发合成 | 是 | 是 | 是 | 默认开启，可禁用：仅连接级 |
| `volcengine` | `seed-icl-2.0` | 旧二进制双向 WebSocket，增量文本 | 是 | 是 | 是 | 默认开启，可禁用：仅连接级 |
| `volcengine_seed3` | `doubao-seed-tts-3.0` | JSON 双向 WebSocket：init/ready、增量 text、flush 后 FLUSHED（逐批次）；独立试听 close 后 CLOSED | 是 | 是 | 是（初始化参数不变） | 默认开启，可禁用：仅 init/ready |
| `minimax` | `speech-2.8-hd`、`speech-2.8-turbo` | WebSocket，客户端默认断句、`task_continue` 逐段提交，逐段音频，不是同一合成段内追加 token | 是（有完整分段时） | 是 | 否 | 默认开启，可禁用：仅连接级 |
| `xfyun_clone` | `x5_clone` 标准版 | WebSocket 分段输入，`status=0/1/2`、递增 `seq` | 是 | 是 | 否 | 默认开启，可禁用：仅连接级 |
| `xfyun_clone` | `x6_clone` 多风格版 | 完整文本后发一帧 WebSocket，头部和文本均 `status=2`、`seq=0`；Base64 编码后最多 8000 字节 | 否 | 是 | 否 | 默认开启，可禁用：仅连接级 |
| `vllm` | 兼容增量输入的 Qwen3-TTS CustomVoice 模型 | `/v1/audio/speech/stream` WebSocket，`model_input_mode=incremental`；Console 服务地址以 `/v1` 结尾 | 是 | 是 | 是（明确 utterance 边界） | 默认开启，可禁用：仅连接级 |

表中「是」表示客户端可在 LLM 文本 EOF 前发送增量文本，不保证任意短文本一定已产出首音；首音、听感、增量和取消时延须实机验证。MiniMax 默认以标点断句。讯飞两版使用训练音色、请求时限 55 秒，取消时关闭连接。

<a id="tts-text-rendering"></a>

### 千问 Audio 4

[千问 AI 平台](https://platform.qianwenai.com/docs/api-reference/speech-synthesis/qwen-audio-tts/websocket-api)和[百炼](https://help.aliyun.com/zh/model-studio/qwen-audio-tts-websocket-api)支持双向流式合成。在同一任务的 `task-started` 后多次发送 `continue-task`，同时接收 24 kHz 单声道 PCM16。服务端成句后可在 LLM 输出结束前返回音频，未成句片段可能暂存。最后发送 `finish-task` 合成尾部，持续接收至 `task-finished`。使用纯文本，关闭 SSML。[发送间隔](https://platform.qianwenai.com/docs/api-reference/speech-synthesis/qwen-audio-tts/python-sdk)不得超过 23 秒，长停顿可能导致任务超时，不发送占位文本保活。

[模型声明](../console/backend/app/providers/qwen/tts/qwen-audio-4-tts.yaml)收录 33 个 [v4 系统音色](https://platform.qianwenai.com/docs/developer-guides/speech/voice-list/qwen-audio-tts)，默认龙安欢 `longanhuan_v4`。管理员可手工登记音色，不自动同步账号音色。应用可设置音色、语速和音调（0.5–2，默认 1）、音量（0–100，默认 50）。[语种提示](https://platform.qianwenai.com/docs/api-reference/speech-synthesis/qwen-audio-tts/client-events)可选一个代码，如 `zh-sh`，未指定则交由服务判断。[提示词](https://platform.qianwenai.com/docs/developer-guides/speech/realtime-streaming)限制 100 个字符，汉字按 2 个计算。

### 富文本朗读规则

仅合成副本使用 [SpeechText](../plugins/omniduplex_native/tts_text.py)。客户端和历史仍使用原有可见回复，工具与思考内容沿用原有隔离规则。Cascade 的 Qwen3-TTS 在生成 Talker 输入前处理，API TTS 在各供应商发送前共用响应级处理器。不会下载链接、执行 HTML 或把样式指令当作待合成文本处理。

| 输入 | 播报 |
|---|---|
| 正文、标题、段落、列表、引用 | 保留文字，去掉常见格式标记，用换行分隔段落。停顿由模型决定。 |
| Markdown 链接和图片、HTML 链接和图片 | 读链接文字或图片替代文字，跳过目标地址和属性。 |
| 行内代码、代码块 | 保留行内文字，整段跳过反引号或波浪线围栏、四空格或制表符缩进代码、HTML pre。 |
| Markdown 表格、HTML table | 跳过表头、分隔行和数据行，保留前后正文。纯表格或代码块不发起供应商合成。 |
| HTML 注释、脚本、样式、模板、显式隐藏元素 | 跳过。识别 hidden、aria-hidden=true 和常见的行内 display:none、visibility:hidden，不计算外部 CSS。 |
| Emoji、肤色、旗帜与组合符 | 过滤，仅有表情且无正文时不发起供应商合成。 |

参考 [CommonMark](https://spec.commonmark.org/0.31.2/)、[GFM 表格](https://github.github.com/gfm/#tables-extension-) 和 [HTML](https://html.spec.whatwg.org/multipage/interaction.html#the-hidden-attribute) 的常用结构。这里采用适合流式播报的子集，不保证还原完整网页布局、复杂嵌套或所有方言。已经送出的正文不会因后续分片而撤回。识别到可读文字就送出，不新增定时等待、整句门槛或延迟 flush。原有按句和整段输入的模型仍遵守各自的输入模式。

流式输出建议让 Markdown 表格每行都以竖线开头，或使用 HTML table。行首竖线会让整行静音。省略首竖线时，若表头和分隔行在同一片中，可以跳过整张表。若先收到单独的表头文字，为保证正文首音不会等待下一行，可能已朗读部分或全部表头。识别出分隔行后跳过数据，建议表格后留空行再写正文。

在仓库根目录安装 Native 测试依赖后可离线验证。仅运行以下两个命令时需要 Python 3.12 和 regex 包，不需要模型或 API Key。

```sh
PYTHONPATH=plugins python3 tests/test_api_tts_text.py -v
printf '%s\n' '## 出行提醒' '|城市|天气|' '|---|---|' '|北京|雨|' '<p>明天**有雨**，请带伞。☔</p>' | PYTHONPATH=plugins python3 tests/test_api_tts_text.py --preview
```

### 会话内连接管理与供应商限制

一个 Realtime 会话可连续多轮共用供应商 WebSocket，但不等于复用一次推理任务。除上述经授权的预连路径外，Worker 首次收到该回复的有效文本后才建立合成连接；不发送占位文本或语音保活。每次真实合成重新验证授权路由，连接按 Realtime session、路由、供应商端点/模型和有效凭据隔离。需要固定初始化参数的 Seed TTS 3.0、vLLM 另按音色、语言和参数快照隔离。仅在收到当前回复的明确成功终止标志后归池；新任务不得同时写同一连接，重叠的旧任务不会抢占新任务的池连接。

| 模型或路径 | 官方空闲/任务限制（不等于单连接总寿命） | 项目策略 |
| --- | --- | --- |
| 千问 AI 平台、百炼 Audio 4 | [任务结束后空闲 60 秒断开](https://platform.qianwenai.com/docs/developer-guides/speech/tts-high-concurrency-best-practices)，总龄未确认 | 预连接空闲 5 秒，任务间空闲 50 秒，连接总龄 300 秒。仅成功完成后以新 task_id 串行复用，取消则关闭。参见[百炼连接复用说明](https://help.aliyun.com/zh/model-studio/tts-high-concurrency-best-practices)。 |
| Qwen Audio 3.1 / CosyVoice 3.5 | 每个任务完成后 60 秒无新任务断开；流式任务发送文本间隔不超过 23 秒。总连接时长未公开确认。 [百炼最佳实践](https://www.alibabacloud.com/help/zh/model-studio/tts-high-concurrency-best-practices) · [Qwen Audio 客户端事件](https://www.alibabacloud.com/help/zh/model-studio/qwen-audio-tts-client-events) · [CosyVoice 客户端事件](https://www.alibabacloud.com/help/en/model-studio/cosyvoice-client-events) | 闲置 50 秒主动回收；连续新任务各用独立 task_id。 |
| Seed ICL 2.0 | 同 WS 串行 StartSession / SessionFinished；不允许并行多个合成会话；空闲/总龄具体官方值未确认。[V3 双向流式](https://www.volcengine.com/docs/6561/1329505) | 闲置 30 秒回收，任务独立 session_id。 |
| Seed TTS 3.0 | 同一初始化会话可连续提交批次，FLUSHED 确认该批次全部音频已返回；打断之后能否继续同一连接尚无确定契约。空闲/总龄具体官方值未确认。[JSON WS](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-websocket) | 固定音色/初始化参数下每轮 FLUSHED 后复用，闲置 30 秒回收；错误、打断或参数变化关闭，不复用不明确的终止。 |
| vLLM-Omni WS | 当前固定源码中默认空闲 30 秒、初始配置 10 秒、单次增量 utterance 300 秒；部署可有其他配置。 [固定版本源码](https://github.com/vllm-project/vllm-omni/blob/01f5a2e29a4b5ee3717a152122e33ae645950a97/vllm_omni/entrypoints/openai/serving_speech_stream.py) · [协议](https://github.com/vllm-project/vllm-omni/blob/01f5a2e29a4b5ee3717a152122e33ae645950a97/docs/serving/speech_api.md) | 闲置 25 秒回收；校验 utterance_index、audio.done 字节及 session.done 后才归池；缺少可验证索引的旧服务仍逐回复新建。 |
| Qwen3 TTS Realtime | session.finish 刷新音频并结束连接，具体空闲/总龄未确认。[Realtime 客户端事件](https://www.alibabacloud.com/help/en/model-studio/qwen-tts-realtime-client-events) | 保留逐回复建连，现有任务时限 120 秒。 |
| MiniMax Speech 2.8 | 获取上次结果后 120 秒未发新事件自动断开；task_finish 排空任务后关闭 WS。[MiniMax WS](https://platform.minimax.io/docs/api-reference/speech-t2a-websocket) | 现有逐段合成为一个响应任务，task_finish 后不跨回复复用，任务时限 120 秒。 |
| 讯飞 x5 / x6 | x5 标准版文档给出 60 秒会话上限及 10/14 秒上行数据超时错误；x6 具体总连接限制未独立确认。 [x5](https://www.xfyun.cn/doc/spark/reproduction.html) · [x6](https://www.xfyun.cn/doc/spark/voiceclone.html) | 两版保留逐回复连接，任务时限 55 秒；x6 仍为完整文本。 |

上述闲置时限是项目本地连接池策略，不延长供应商约束；现有单次 Worker 合成任务时限保持：讯飞两版 55 秒，其余 120 秒。空闲连接每 2 秒主动检查，超过 300 秒物理连接年龄仅在当前任务完成或下一任务前回收，不中途截断合成。闲置池最多 64 个 Realtime 会话；空闲不占活跃合成并发计数。真实 Realtime 关闭（挂断、超时、撤权导致的关闭、退出）通过本机私有 Worker close RPC 回收空闲连接并取消本会话尚活跃的私有流；无响应或旧 Worker 时有界闲置回收兜底。供应商断连、异常响帧、任务失败或打断均关闭不健康连接，后续新回复按需重建，不重放已提交文本、不终止整个 Realtime 会话。保留脱敏 provider 与池命中、回收类别日志；不含授权凭据、原始会话 ID 或文本。实机可用时长和性能需按实际服务验证。


Seed TTS 3.0 出现偶发单轮合成失败时，可在 API TTS Worker 查看脱敏诊断：

```sh
docker logs --since 5m omniduplex-stages-tts-api-1 2>&1 \
  | grep -E 'API TTS (pool|completed|synthesis failed)' | tail -60
```

失败行的 `upstream_phase` 为本地观察到的握手、初始化、等待 ready、发送 text/flush/close、接收或等待 final 阶段；`kind` 区分 HTTP 拒绝、远端关闭、超时、TLS/DNS/网络、协议及供应商拒绝等；`reused` 为实际是否复用。仅记录数值 HTTP/关闭状态、[官方错误码](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-errors?lang=zh)及已知字段路径（未知值为 unknown），不记录原始错误正文、request_id、URL、密钥或输入音频/文本。`first_text_attempted`/`first_audio_attempted` 表示开始尝试发送，不保证对端已确认接收。失败只影响当前回复，旧连接丢弃，不自动重发文本或已播放音频；下一轮正常创建连接。诊断不修改复用时限。

旧版 MiniMax、Qwen Audio 3.0、CosyVoice v2/v3 模型仅保留历史绑定兼容，沿用同一 adapter 的上述传输行为，不在新模型选择中出现。开放接口文档：[Qwen Audio](https://www.alibabacloud.com/help/en/model-studio/qwen-audio-tts-client-events) · [Qwen Realtime](https://www.alibabacloud.com/help/en/model-studio/qwen-tts-realtime-client-events) · [CosyVoice](https://www.alibabacloud.com/help/en/model-studio/cosyvoice-websocket-api) · [Seed ICL](https://www.volcengine.com/docs/6561/1329505) · [Seed TTS 3.0](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-websocket) · [MiniMax](https://platform.minimaxi.com/docs/api-reference/speech-t2a-websocket) · [讯飞 x5](https://www.xfyun.cn/doc/spark/reproduction.html) · [讯飞 x6](https://www.xfyun.cn/doc/spark/voiceclone.html)。

`openai` HTTP TTS、`vllm_http` HTTP TTS 及旧静态 HTTP TTS fallback 均退役。已有数据库绑定、凭据和音色记录不删除、不自动迁移；管理员须在应用语音合成配置手工改绑受支持模型，或者选择本地默认模型，旧绑定会明确不可用。旧静态配置中的 `OMNI_TTS_API_FALLBACK_*` 不再支持。保留 vLLM WebSocket TTS、OpenAI-compatible LLM 及音色管理 HTTP API。原 `seed-tts-2.0` 同样保持退役。

供应商失败沿原生 Stage 错误路径结束。取消会关闭该响应的私有流和对应合成，同时沿用播放队列的响应隔离。火山在结束帧前会尝试发送 `CancelSession`。

本地 Qwen3-TTS 1.7B CustomVoice 的音色、语言和风格指令位于 `native_qwen3_tts`，原生 Talker 与 `vllm` WebSocket 共用该定义。走本地 Talker 时，Realtime 客户端通过 `extra_body` 的 `tts_speaker`、`tts_language`、`tts_instruct` 设置。音色由已加载模型的 `spk_id` 校验。 [本地 CustomVoice 定义](../plugins/omniduplex_native/tts_providers.yaml)

## 实机验收

固定账号、模型、音色、文本、网络和并发。优先使用 [TTS 专项及全链路性能脚本](REALTIME_PERFORMANCE.md) 经 Console Gateway 验证；使用专用已授权应用、现有 .env.test 和有限预算。仅排查私有内部 Worker 时，受控探针需提供当前 Console 模型绑定的私有路由描述符，其 JSON 字段为 `route`、`connection_ref` 和 `model_id`。描述符具有内部授权意义，勿提交、分享或输出；下述命令会把值放入本地进程参数，只允许受信任的隔离运维环境。以下示例以 `tts-route.json` 提供描述符，`--text` 可替换成无标点短句或含标点长文本。

```sh
worker=$(docker ps -q --filter label=com.docker.compose.project=omniduplex-stages --filter label=com.docker.compose.service=tts-api)
docker exec -i "$worker" python - --route "$(cat tts-route.json)" --concurrency 2 --rounds 5 < scripts/api-tts-bench.py
docker exec -i "$worker" python - --route "$(cat tts-route.json)" --cancel-ms 160 < scripts/api-tts-bench.py
```

Worker 探针记录首次提交、首包、文本 EOF、音频时长、最大包间隔、并发 P50/P95 及取消清理时间。逐次缩短 `--text` 验证最小触发长度，增加 `--hold-ms` 区分 EOF 刷新和 EOF 前可播放音频。另用原生 Realtime 验收脚本采集实际音频链路的 TTFT、TTFA 及并发数据，并采样 CPU、内存和 GPU 使用量。真实播放验证覆盖尾音和句中停顿、同会话多轮、不同会话并发、工具续推、语义打断、立即打断及播放期间聆听（按 [公共协议](REALTIME_WIRE.md)），以及取消后无迟到播放。探针的取消时间以服务端传输清理为终点，最终停播时延以客户端播放为终点单独记录。 [原生 Realtime 验收脚本](../scripts/native-bench.py)

## 网关与 Head 版本兼容

托管 API TTS 的应用参数由 Console 网关校验，与 TTS 路由证明绑定后送到 Head。Head 验证证明后再写入私有运行配置。浏览器／SDK 的既有配置字段、供应商凭证和数据库结构不变。

升级时将 Console API 与所有承接托管 API TTS 的 Native Head 配套发布。新旧混用不是托管 TTS 的兼容组合：先排空相关实例并暂缓接入，确认使用同版本后用原供应商新建会话，看到 `session.updated` 再恢复流量。不能只看 `/health`。不匹配时拒绝会话，不会静默回退到本地 TTS。

火山音色目录：在现有连接配置中可填独立 IAM Access Key ID、Secret Access Key 和项目名称（无开关）。仅查询授权项目；两个密钥加密保存、只写不回显，语音 API Key（或旧版 ICL App ID + Access Token）仍独立用于合成及按 ID 校验。未配置目录权限时保留官方 3.0 预置及手工添加音色。点击「刷新音色」后读取 [ListSpeakers](https://docs.volcengine.com/docs/doubao-voice/list-speakers-large-model-sound-list-new-interface) 全部分页并筛选 3.0 资源；使用 [BatchListMegaTTSTrainStatus](https://docs.volcengine.com/docs/doubao-voice/batch-list-mega-tts-train-status-page-query-speaker-id-status) 按配置项目查询 Success / Active 已购复刻槽位，按 ModelTypeDetails 的 ResourceID 和 SupportedModels 区分模型（不能仅按 ModelType=5）。3.0 显示官方预置及经 [3.0 状态查询](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-voice-query) 验证的复刻音色；ICL 2.0 仅显示适配复刻音色，另用 [旧版语音音色查询](https://docs.volcengine.com/docs/doubao-voice/tone-query-http) 验证。目录失败保留同一凭据范围内的上一次成功结果，凭据或项目切换作废原账户目录；不会训练、激活或调用合成。试听仍是用户主动发起的真实合成，可能产生费用。官方 IAM 真实调用与非默认项目仍待用户验证。
