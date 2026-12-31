# 托管 API ASR

全级联的 API ASR Worker 与 Head 使用受控的内部通信通道，凭据由 Console 按已授权的应用模型与连接版本解析，Head 和终端只使用签名路由，不能注入供应商地址、凭据或模型参数。

| 供应商 / 模型 | 传输与模式 | 应用模型参数 |
| --- | --- | --- |
| 硅基流动、vLLM、Xinference 已有 ASR | HTTP multipart，Head 判停后发送完整音频 | 按实际 YAML、现有支持范围，不虚构字段 |
| 千问 AI 平台、阿里云百炼 / `qwen-audio-4-asr-streaming` | 双向 WebSocket，持续上传 PCM 并接收可修订转写，`STREAM-ASR` | 保留方言、识别断句静音、文本润色 |
| 火山引擎 / `seed-asr-realtime-2.0` | WebSocket JSON，真正双向流式；模型标签 `STREAM-ASR` | 识别档位、文本规范化、标点、语义顺滑、首字加速、中文输出变体 |

独立实验 [Realtime ASR](../REALTIME_ASR.md) 属于冻结的本地流式实验，不由 API 模型启用；本地级联保持整段 ASR，应用不会默认切换。

<a id="provider-connection-lifecycle"></a>

## 新 API ASR Provider / Model 接入规则：流式识别与连接生命周期（强制）

任何新增 ASR Provider/Model 必须落实 [ASR／LLM／TTS 通用性能、缓存与连接生命周期规则](API_PROVIDER.md#provider-connection-lifecycle)，按真实协议填写[每模型接入清单](API_PROVIDER.md#provider-acceptance-checklist)，前三项不得任意省略：

- **凭据/配置缓存必须接入**：使用现有 Worker 版本化 Resolver cache，TTL、每真实任务权威校验、轮换与撤销、权限隔离遵循通用规则；流式及 HTTP 转写都适用，不重复解析相同配置或重新解密。
- **安全跨轮复用必须在适用时实现**：真正支持跨轮分段提交及继续音频的 WS 复用同一已授权会话连接；不能证明最终边界或短尾安全时按官方 close 后重连。新 HTTP ASR Provider/Model 应优先接入有界授权作用域 HTTP keepalive Client 池（TCP/TLS复用不是跨轮识别状态复用）；[当前部分非流式 HTTP adapter](../plugins/omniduplex_native/api_asr.py) 仍逐请求创建 Client，本规则是新接入的放行要求，不宣称这些旧路径均已实现池化。
- **适用流式协议必须支持会话级异步预连接**：已鉴权、实际选择流式 ASR 且具备语音 VAD 的 Realtime 会话配置后，默认开启（现有 `OMNI_ASR_PRECONNECT=1`，未设置同样生效，可显式关闭）；仅协议已确认允许的握手/初始化，不上传音频/静音/伪造识别/commit，不阻塞音频或判停。HTTP/本地 ASR、协议不支持或未确认安全的模式只按需运行，不能发假探活/识别。记录限制、替代及同会话验证，按下面当前 Seed2 实现细节核对，不复制供应商特殊时限到其他模型。

ASR 另须落实以下专项约束与性能考虑：

1. **协议与能力声明。** PR 必须引用实际启用模型的官方协议及版本，核对鉴权、创建/配置/就绪、音频格式与分包、增量转写（delta 或可修订快照）、提交/最终转写、内部自动分句、取消/清空和连接关闭事件。区分真正持续上传音频的双向流式模式、结束后上传整段的非流式模式，以及是否能在一次识别任务内部或跨任务复用连接。支持双向增量且适合本项目时实现真实 partial/revision/final；不把提交后的输出当流式。评估官方音频格式、帧大小/包开销、必要且一次性的编码/采样率转换、有界背压和短窗口准确性；不硬套统一供应商分帧时限或为了减包丢帧/补静音。新增模型按 [Provider YAML Schema](CONSOLE.md#应用详情与-provider-参数定义v6) 声明与 adapter 实际匹配的支持范围；在本文件的模型矩阵说明传输、流式、复用及限制。不得因 WebSocket 传输或模型名称而自动声明跨轮复用，不得把尚未生效的能力作为功能标识。
2. **Head 独立拥有轮次。** 有效发声后立即启动上游，补传本轮已接纳的实际前置音频并持续传输，不等待立即打断门槛；不因延迟 I/O 阻塞 VAD、Smart Turn 或其他会话。Provider 的 VAD、自动分句、partial 和局部 completed 均不等于平台轮次结束。Head 判停才提交当前轮，准确匹配实际 PCM 范围、输入标识、epoch、任务及每段原生 ID；所有属于当前轮的最终文本完整确认后，且仅此一次交给 Response Judge/LLM。临时转写可用于显示及同轮旧回复的流式语义打断预判，但不是最终输入、不能触发新回复；可修订快照不得重复拼接；空转写不触发回复，Gateway TTFT/TTFA 起点仍为权威最终转写。
3. **安全跨轮边界。** 官方明确支持同一 WebSocket 上分段提交及继续接收新音频、且 adapter 能确认当前轮无未决尾音和未完成结果时，优先在最终分段完成后保留连接，下一轮在同一 Realtime scope 内复用。记录并验证协议中最短分段、短尾冲刷、自动分段窗口、分段与本地 commit 竞争的语义；乱序、重复、迟到及关联不明确的结果不能进入下一轮。无法准确证明完整提交、较短尾音不足合法提交阈值或必须关闭连接才能取到最终结果时，采用官方关闭/冲刷路径后逐轮重连；不人为补静音凑阈值、不提前截断、不重发已提交音频，不为复用而牺牲识别完整性。
4. **资源及异常。** 仅在真实最终边界完成、任务结束后开始空闲计时；语音输入、上传、等最终结果的活跃阶段均不算空闲。按供应商官方约束与实测选择本地 TTL/总龄上限，未知值如实注明，不冒充官方超时；闲置远端关闭、迟到事件、路由/凭据/参数变化立即淘汰，取消/回滚/清空/重叠输入或会话关闭后不得继续使用旧输入所属 scope。对于尚无明确安全复用协议或适配证据的 Provider，默认逐轮按需建连，后续只有取得依据且验证通过才开启复用；这不是请求失败后的自动重试或模型降级。
5. **放行验证。** 除通用连接测试外，需用独立 mock WebSocket 按真实事件语义覆盖首轮 VAD onset 即上传、跨轮提交及修订、短尾和中间多分句、自动提交竞争、完整 final 或报错、空转写不回复、关闭/取消时旧结果晚到、下一轮恢复且每轮最终转写至 Judge/LLM 仅一次；测试所有实际支持的 VAD/语义 VAD、打断、播放期间聆听与输出热切换。明确区分模拟通过和真实服务验证，报告实际首有效 partial、speech end→endpoint 与 endpoint/commit→final、Stage0起止、首音频发送、provider commit/final、缓存与连接真实状态（非流式不虚构 partial），对照并发下的隔离与识别准确性，不以未测量的性能或计费改善代替证据。错误仅记录脱敏阶段、文档错误码与资源状态，不输出语音、转写、凭据、响应正文。

## 共享模型声明与路由

Console 和 Native Head/Worker 从同一份仓库 `console/backend/app/providers` YAML 声明构建能力；Native 镜像打包该目录，必须与 Console 使用兼容版本的声明。新增已验证的流式模型需声明确切 `model`、`asr_mode: streaming`、已实现的 `adapter` 和参数规则。没有已验证的适配器实现则不能声明可用。注册表支持火山 JSON Realtime 及千问 AI 平台、百炼的流式识别。适配器仍独立校验其官方地址、认证、协议参数字段与响应，不由 YAML 导入任意代码或客户端指定地址。签名 descriptor 保持原字段；其 streaming 模型 ID 必须全局唯一、准确拼写并绑定合法供应商。对已声明流式 ID 的错误参数、伪造供应商或大小写变体，不能走 HTTP batch，也绝不重传录音。既有非流式供应商的合法自定义模型继续使用 HTTP 适配器。

本地 ASR 可调参数由 `models.yaml` 的 `profiles.local_asr.models` 与 `asr_parameters` 声明；Head 仍校验实际加载模型身份与签名一致。共享/本地 Cascade 默认 Qwen/Qwen3-ASR-0.6B；同时保留原 1.7B 的明确参数声明，以便识别模型身份；Gateway 签名仍固定为当前部署内部模型标识，不根据目录顺序猜测实际模型，旧本地部署须使用成套对应版本。两者都按现有整段 ASR 轮次运行，不开启本地流式实验。实际签名参数仍核对 Head 加载模型，切换时需配套升级 Console API 与 Native Head/Stage 0 ASR；GPU 加载、准确率、实测性能由部署验收确认。

## 千问 Audio 4 流式识别

按 [千问北京连接配置](CONSOLE.md#qianwen-audio-4) 启用模型。[千问 AI 平台](https://platform.qianwenai.com/docs/api-reference/speech-recognition/qwen-audio-asr-streaming/websocket-api)和[阿里云百炼](https://help.aliyun.com/zh/model-studio/qwen-audio-asr-streaming-websocket-api)的 WebSocket 接口均使用 `streaming: duplex`。收到 `task-started` 后，Worker 同时上传 16 kHz 单声道 PCM16 二进制帧和接收识别事件。沿用 Head 的 20 ms 音频帧，末帧按实际长度发送。固定开启 `intermediate_result_enabled`。[百炼](https://help.aliyun.com/zh/model-studio/qwen-audio-asr-streaming-client-events)仅为部分语种提供中间结果。

[应用参数](https://platform.qianwenai.com/docs/api-reference/speech-recognition/qwen-audio-asr-streaming/client-events)包括保留方言 `keep_dialect`、文本润色 `disfluency_removal_enabled`（均默认关闭）和识别断句静音 `max_sentence_silence`（整数 200–6000 ms，默认 800 ms）。接口未声明原生 Smart Turn。整轮判停沿用会话的 VAD 或 Smart Turn 设置。

[服务端结果](https://platform.qianwenai.com/docs/api-reference/speech-recognition/qwen-audio-asr-streaming/server-events)按本轮 `task_id` 校验，忽略心跳，同一 `sentence_id` 的新文本覆盖旧快照。`sentence_end` 只确认当前句。Head 判停后发送 `finish-task`，收到 `task-finished` 并确认各句完整后才把非空结果交给 Judge/LLM。缺句、未定稿或任务不匹配会报错并关闭连接。

[千问 AI 平台](https://platform.qianwenai.com/docs/developer-guides/speech/best-practices)和[百炼](https://help.aliyun.com/zh/model-studio/speech-recognition-best-practices)允许同一连接顺序执行任务，任务间空闲约 60 秒会断开。预连接只握手。成功后仅同一授权会话可复用，每轮分配新任务 ID。项目限制预连接空闲 5 秒、任务间空闲 30 秒、连接总龄 300 秒。取消、超时和授权变化会淘汰旧连接，不重发音频。

## 火山实时识别接口

[官方 Realtime ASR](https://docs.volcengine.com/docs/doubao-voice/real-time-speech-recognition?lang=zh) 使用 `wss://openspeech.bytedance.com/api/v3/speech-to-text/realtime`，握手头 `X-Api-Key`。服务端允许的固定模型为 `seed-asr-realtime-2.0`，不使用旧版二进制协议或资源 ID。请使用语音控制台已开通该模型权限的 API Key；旧 APPID/Access Token、音色 IAM AK/SK 不可替代。启用模型不会购买套餐或调用识别。

应用的模型参数由供应商 YAML 声明并经后端校验签名：

- `delay`: low／medium／high（默认 high）。
- `enable_itn` / `enable_punc`: 默认 true。
- `enable_ddc` / `enable_accelerate_text`: 默认 false。
- `output_zh_variant`: 未选择时不下发；可选 traditional / tw / hk。

默认的文本处理选项使用官方默认行为，创建会话时省略冗余 extension；任何非默认设置按原值下发，不隐式取消配置或失败后重试。这些参数独立于 Head 的 VAD、Smart Turn、打断及客户端输出模态。配置在应用级保存，切换模型不会携带旧模型参数；供应商协议、内部地址及凭据不可由应用客户端覆盖。

### 轮次与双向流

1. Head 判定本轮有效发声后，对本轮实际已接纳的 PCM 创建流任务，补发已保留的前置样本。直接发送真实 16 kHz mono PCM（Head float32 转 PCM16 LE）并在同一 socket 接收结果；网络、队列与上游错误不阻塞正常采集，也不等待立即打断的 320 ms 门槛。
2. 初始化只用 `session.create`；`session.audio.input.turn_detection=null`（手动分句），收到 `session.created` 后发送 `input_audio_buffer.append`（Base64 PCM16，20 ms 帧，尾帧按真实长度）。`extension.request` 为创建事件的同级扩展，识别档位在 `session.audio.input.transcription.delay`。
3. 火山内部 partial/分句 completed 是识别进展，不是平台轮次结束。Head 的实际 commit 决定本轮边界；只有尚未分句、累计有效 PCM 至少 300ms 但不足 50 秒且无状态不确定性时，优先只发送一次 `input_audio_buffer.commit`，等待唯一当前段的 committed 顺序和最终 completed，确认该段完整后返回本轮文本。不得以 item.done 或 partial 当作最终结果。已确认的旧段 ID 不得归入新轮。
4. 当累计发送真实音频达到 20 秒且 Head 已观测连续 320ms 自然停顿、仍未判停时，可发送内部 `input_audio_buffer.commit`；持续说话由厂商在 50–60 秒自动分句。存在内部提交、超过自动分句窗口、观察到多个段、短尾不足 300ms 或有分句不确定性时，发送一次 `session.close` 强制提交真实尾音，按 `item_id`、`previous_item_id` 有序汇总，等所有已观察段完成且收到 `session.closed` 才接受最终结果；若一次最终 commit 被匹配请求 ID 的官方明确保留音频错误拒绝，转为 close 冲刷，不重传、不人为添加静音。其它错误、缺段、矛盾结果、超限均只拒绝本轮。
5. 每个 Head 输入仍有独立任务/输入/epoch 和有界队列。仅同一 Realtime 会话内部随机 scope、同一授权路由版本、实际密钥、模型及不可变参数，并且前一轮 Head 确认采用最终转写时，才允许串行复用已确认无未识别音频的 provider WS；下一轮发声仍发送真实前置音频。上一轮尚未确认采用时的新轮使用独立 scope。取消、回滚、清空、替换、语义否决后弃用旧 scope；挂断、异常、排队满则及时清理，迟到事件不得进入新轮。旧 scope 的迟到关闭绝不影响新 scope。
6. 空闲从最终边界已确认、任务结束并入池时起计，仅闲置 30 秒后主动关闭；活跃上传、等待最终结果均不计空闲。空闲期独占接收器监控 provider 远端关闭或迟到事件，任何异常均退池。连接总龄本地软上限 300 秒（仅轮间轮换），每轮仍 120 秒硬截止，池最大闲置数量为 Worker 并发上限。30／300 秒均为本地保守策略而非供应商承诺；无保活音频、不自动重放或付费重试（首次 READY-only 预连见下）；HTTP ASR 及旧 route-only 私有客户端仍逐轮运行。空转写不请求 Judge/LLM，语义打断预检复用同一个已接受转写。

### Realtime 会话级预连接

`OMNI_ASR_PRECONNECT=1` 默认开启（未设置同样生效；显式 0/空值/非 1 禁用）。仅在 Head 接受已鉴权且具有语音 VAD 的真实 Realtime 会话配置后，依据打包 YAML 声明及 Worker 权威 Resolver 所选流式 ASR 模型（当前 Seed ASR 2.0），后台准备该会话私有 scope 的供应商 socket，不阻塞 session ready 或音频接入。无 VAD／纯文本、HTTP 或本地 ASR、未支持模型和未确认路由仍按需运行。

- [官方实时 ASR 协议](https://docs.volcengine.com/docs/doubao-voice/real-time-speech-recognition?lang=zh) 将 session.create/created 与后续音频上传分开；预连只握手及原参数初始化（手动分句 turn_detection=null），不得上传音频、静音、commit、空合成或伪造识别。未使用时直接关闭 transport，不发 provider session.close 来冲刷空段。供应商实际空闲期限、连接用量及并发/计费需按账号验证；不得保证免费。
- Head 最多 16 个在途投机任务；Worker 投机数不超 16，预留时同时受配置并发与实际活动请求约束，无投机排队或重试。READY 后未使用最多 5 秒（或原本地闲置配置更短者）；专属 idle 监视器拒绝迟到/异常帧、远端关闭。实际输入更早到达且预连未完成时取消投机，只等待有界连接清理而不等待 READY。过期、跳过或失败则正常按需建连，不要求客户端等候。
- 实际每轮仍重新权威 Resolver 校验 route/模型/凭据版本及参数；仅 scope 精确匹配且健康才借用。撤权、换代、配置变化、取消/关闭及 shutdown 均回收未使用连接，晚到结果不能重新占用已废弃 scope。预连使用独立暂存配置缓存，不能阻塞真实 lookup 或覆盖新凭据；已有配置预热对非流式/显式禁用路径保留。已成功的正常任务跨轮复用与短段清理规则不变。
- `stream_asr_timing` 固定日志新增 `preconnected` 布尔值：首次命中 READY-only 是 preconnected=True/reused=True，跨轮已完成任务 socket 是 preconnected=False/reused=True，真实新建两者 False。只从实际 Worker 观测判断，不根据轮次猜测；客户端脚本 Stage0 首输出仍是 final 归并时长，不是 partial。不改变 TTFA、VAD 及 final 统计口径。

## 流式语义打断（Head）

语义打断与是否回复是两个独立决策，复用现有 Native Judge Stage 的模型资源而不增加物理 Stage。立即打断的有效发声 320ms 门槛、播放期间聆听策略及 Head VAD/Smart Turn 的最终判停均不改变。

- **Interruption Judge**：仅旧回复仍有效且正在流式识别当前用户输入时，可根据完整可修订 partial 快照提前判断 `INTERRUPT / KEEP / WAIT`。明确要求停止、有效纠正或明确的新请求才允许 INTERRUPT；单纯附和、环境声、否定与引用、语义不完整或不确定均不提前断。KEEP/WAIT 是暂时判断，不阻止后续增量或最终判断。
- 以新语义内容触发，局部观察窗 150ms、两次请求启动间隔至少 300ms、单次请求截止 400ms、每输入最多四次、每会话同时一个 early probe、每个 Head 进程全局最多一个（忙立即跳过）；最新文本覆盖待判文本，相同文本快照（仅忽略首尾空白）不重复发起判断；标点、大小写、符号改变可能改变语义，须按相同稳定窗口重新判别；任何语言和表达遵循同一规则：当前稳定快照经一次明确 INTERRUPT 判定且所有权仍有效，才取消旧输出，不含硬编码停词表或双次肯定门槛。此处稳定只是本地稳定观察，不是供应商置信度。超时、异常、忙或结果已过时均不提前取消；最终判停立即取消未决 early probe，最终 Judge 不等待其 verdict。固定上游 Stage 接口没有经验证的 GPU 调度优先级控制；共享 GPU 上仍可能与短暂的提前任务竞争，需实机测量，不能承诺零额外排队。
- **Response Judge**：保留既有最终识别后 YES/NO 判定及上下文策略。提前硬停只取消旧输出，不提交当前 ASR 输入、不启动 LLM/TTS、不发起工具动作；继续接收完整用户语音，Head 判停并确认本轮最终转写后才进行新回复判定。非流式 ASR、未提前硬停、没有足够证据或早期判断失败时仍走原最终判定路径。
- 软降音量可恢复；确认硬停是不可逆旧输出取消，不重播已清理的音频或恢复已取消的生成。只允许当前输入与同一旧回复所有权匹配的 verdict 生效，最终提交、输入清空、配置修改、手动打断、换轮、流失败或会话关闭使旧 verdict 失效。旧回复自然结束不允许晚到 verdict 打断其他回复。
- 150/300/400ms 等均为本地初始策略，而非模型延迟承诺。实机验收应测量发声或明确意图至旧音频实际停播的延迟、附和误断率、真实打断漏判率、ASR 修订、Judge 排队与并发、取消后完整转写及最终 NO 时无新回复。与 Gateway TTFT/TTFA 指标分开，不使用 partial 作为其起点。

## 对外 Realtime 事件（全级联流式 ASR）

OD-v2 的 `conversation.item.input_audio_transcription.completed` 是最终结果；`partial` 为临时整轮文本快照，不能作为增量追加，更不能触发新回复。未显示临时结果的客户端可忽略 partial；Head 可内部消费快照执行提前停旧回复的独立判断。

```json
{"type":"conversation.item.input_audio_transcription.partial","item_id":"item_x","content_index":0,"partial_transcript":"帮我看看天气","revision":2,"discarded":false}
```

同一 item 的 revision 单调递增；客户端替换该 item 的临时气泡。收到 `discarded:true`、输入被取消或连接结束时丢弃未完成的临时文本。收到标准 completed 后，以最终文本覆盖；忽略已结束项的迟到 partial。Gateway 仅在已确认的该模型会话转发该临时事件，不记入历史、工具调用或 TTFT/TTFA。TTFT/TTFA 口径仍是 Gateway 接收有效最终转写至第一个有效回复文本／音频。

## 升级与验证

使用已启用 API ASR 的全级联部署，首次接入需兼容的 Native Head/API ASR Worker 和 Console API/Gateway/Web。部署流式 ASR 使用一致版本的 Head、API ASR Worker 与 Console；升级前排空实例，按实际变更组件升级并核对实际模型、流式 partial/final 与跨轮复用。共享 `cascade` 启动脚本设置服务级 `OMNI_ASR_API_ENABLED`；内部 Resolver 配置见 [部署规范](DEPLOYMENT.md#cascade_shared)。实际可用性取决于供应商账号开通、计费、网络及模型能力响应。官方 [错误码文档](https://docs.volcengine.com/docs/doubao-voice/error-query-new?lang=zh) 列出累计解码音频 8 小时上限；本项目每轮 provider 任务设置更短的本地 120 秒硬截止，并受 Head 的已接纳音频与 Worker 容量约束。

在仓库根目录运行：

```sh
PYTHONPATH=plugins python -m unittest discover -s tests -p test_volcengine_realtime_asr.py -v
PYTHONPATH=plugins python -m unittest discover -s tests -p 'test_api_asr*.py' -v
```

供应商独立模拟验证初始化、音频先于提交、同句修订、多分句、短尾 flush、提前关闭、Worker 流及取消；额外覆盖同一 scope 跨轮复用、短尾/自动分段下退池、关联拒绝后 close、两个并发 scope、等待最终结果不启动空闲计时、远端关闭/迟到及参数版本切换、取消后旧 scope tombstone。需要用户实际验证账号权限、真实流式首条和尾部延迟、ASR 准确率、并发及打断等场景。模型目录的显式诊断使用真实流式路径并按 20ms 节奏上传已授权样本；不主动调用真实供应商。


### 实时语音识别连接失败排查

请先在豆包语音控制台开通「流式语音识别2.0」。已有 TTS API Key 能合成语音不代表同时具有 ASR 权限。必须使用该账号／项目具有对应 ASR 权限的 API Key，不是 IAM AK/SK 或旧资源 ID。官方 [接入必读](https://docs.volcengine.com/docs/doubao-voice/realtime-voice-access-guide?lang=zh) 和 [错误码](https://docs.volcengine.com/docs/doubao-voice/error-query-new?lang=zh)。

部署最新兼容 ASR Worker（不需要修改环境变量或数据库）后，在应用 Playground 复现一轮，然后只查看安全诊断：

```sh
docker logs --since 2m omniduplex-stages-asr-api-1 2>&1 \
  | grep -E 'stream_asr_(failure|worker_failure|timing|pool)' | tail -30
```

- `stream_asr_worker_failure phase=route_resolve`：内部凭据解析、路由或配置校验失败；HTTP 状态若实际取得才显示，不是供应商 HTTP 状态。
- `stream_asr_failure phase=handshake kind=http_rejected`：外部 WebSocket 升级请求被供应商拒绝，401 优先查 API Key，403 查开通/权限，429 查额度；DNS、TLS、网络、超时亦有独立固定分类。
- `ws_connected_ms` 有值、`session_created_ms=None` 且 `phase=session_create`：握手成功，创建会话尚未成功。以官方错误类型、错误码和受控字段路径定位请求，不以无首包泛称 VAD 问题。
- 新连接 `session_created_ms` 有值后，或旧连接 `reused=True`，检查 `first_audio_ms`、`first_partial_ms`、`provider_commit_ms`、`provider_final_ms`（安全跨轮提交）或 `session_close_ms`、`session_closed_ms`（终止冲刷）定位上传、识别及收尾问题。池日志只显示 miss/reuse/close 及原因。所有时间均为实际本任务单调时钟的相对毫秒，未达到的里程碑保留 None。

诊断不输出 Key、音频、转写、上游原始消息、响应体、未知任意字段字符串或关闭原因正文；错误码与字段采用固定白名单。每次失败仍局部隔离，下一真实用户输入独立重新建连。现网账户权限、实际响应码和真实识别性能须由使用者实际验证，不能从模拟推断。
