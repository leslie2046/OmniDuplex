# Realtime 公共事件协议

本规范适用于 Console Gateway 的 `/v1/realtime` WebSocket，区别于 Native
Head 私有协议及 Provider WebSocket。参考 [OpenAI Realtime GA 客户端事件](https://developers.openai.com/api/reference/resources/realtime/client-events)、
[服务端事件](https://developers.openai.com/api/reference/resources/realtime/server-events)
和 Dockerfile.unified 的 vLLM-Omni 固定源码。OmniDuplex 是 GA 风格的有界子集并支持全双工扩展，不是 OpenAI API 的完全替代。Provider、模型、工具和服务器控制权限仍由应用决定。

## 唯一协议及订阅

**当前只支持 od-v2。** 省略 protocol 同样为 od-v2；
`protocol=legacy` 拒绝。不再双发、转译或容忍历史事件别名。Native Head、Console API、Console Web 和 SDK 应使用匹配的 OD-v2 版本。内部 Native WebUI 不属于公共 Gateway 兼容承诺。

```
wss://<gateway>/v1/realtime?model=cascade&protocol=od-v2
wss://<gateway>/v1/realtime?model=cascade&protocol=od-v2&diagnostics=performance,mcp,reasoning
```

协议参数和诊断订阅在认证前严格解析，同一连接内不可更改；不影响应用 Key、
浏览器票据或 tool 权限。重复、未知参数拒绝。诊断默认关闭。
`performance` 订阅首包（现有浏览器能力）、被忽略轮、完整性能详情；
`mcp` 订阅服务端工具进度。订阅不扩大权限、不改变性能入库、工具执行或取消。
`reasoning` 独立订阅实际公开的用户可见 Provider 摘要增量及分段终态，默认关闭。
Console Playground 明确请求三类诊断；普通 SDK 不订阅即可保持轻量。

## 端到端语音

`minicpm-o` 仍使用同一 OD-v2 协议、应用密钥与同源浏览器票据，仅开放模型原生连续语音能力。连接：

```text
wss://console.example.com/v1/realtime?model=minicpm-o&protocol=od-v2
Authorization: Bearer <APP_API_KEY>
```

首次发送：

```json
{"type":"session.update","session":{"model":"minicpm-o","type":"realtime","output_modalities":["audio"],"audio":{"input":{"format":{"type":"audio/pcm","rate":16000},"turn_detection":null},"output":{"format":{"type":"audio/pcm","rate":24000}}},"overlap_policy":"listen_only","playback_commit_policy":"ack_only","extra_body":{"auto_response":true}}}
```

等待 `session.updated` 确认真正端到端模型；支持按应用许可提供 `instructions`，建连后不能热修改。连续发送 16kHz mono PCM16LE `input_audio_buffer.append`，模型自行触发回复。收取 `response.output_audio.delta`、实际模型文本/转写及生命周期，按音频包实际采样率播放、累计向下取整毫秒发送同 response/item 的 `playback.ack`。主动取消当前生成使用 `response.cancel`，清理待播放使用 `output_audio_buffer.clear`；禁止旧输出跨响应或跨会话，正常退出发送 `session.close`。

未开放文字输入/播报、手动 commit/create、纯文本输出、摄像头/参考音频、工具、采样覆盖及级联 VAD/IJ/RJ 策略。真实模型的自动打断能力需另外验收，不由级联 Judge 推导。详细配置与两轮 smoke 见 [端到端部署](END_TO_END.md#console-gateway)。

## 上行

| 事件 | 来源与语义 | 规则 |
| --- | --- | --- |
| session.update | GA 名称、应用参数 | 先等待 session.updated 生效确认 |
| input_audio_buffer.append | GA，音频帧 | 无需逐帧应答；PCM16 采样率见下文 |
| input_audio_buffer.commit / clear | GA，输入提交/清空 | 自然 VAD 模式不要重复手动 commit |
| conversation.item.create / delete / truncate | GA，Item 生命周期 | 输入/函数结果属于当前连接，截断至实际播放位置 |
| speech_text_buffer.append / commit / clear | OmniDuplex [文字播报](#文字播报) | 当前已授权连接，按 request_id 和 seq 提交，不允许指定目标、模型、凭据或音色 |
| response.create / cancel | GA，生成请求/取消 | create 仅支持空 response 对象，不支持任意响应级覆写 |
| output_audio_buffer.clear | OmniDuplex WebSocket 扩展；GA 用于 WebRTC/SIP | 按回复归属停止播放 |
| session.close / heartbeat | 双工扩展 | 确定性关闭；心跳是租约机制，不代表新一轮输入 |
| playback.ack / interrupted / quality | 双工扩展 | 按响应/Item 上报累计播放、打断及质量 |
| client.audio_processing | 双工扩展 | 客户端音频处理状态 |
| console.output.update / console.performance.playback | 鉴权浏览器扩展 | 仅现有 Playground；不授予 SDK |
| 其他事件（例如 conversation.item.retrieve） | 可能有 GA 或 Native 对应项 | 当前公开 Gateway 不开放，不承诺接受 |

### GA 形状子集（od-v2）

支持 `session.type="realtime"`、单值 `session.output_modalities`、
正整数 `max_output_tokens`（仍受应用/模型限制）以及 PCM format、嵌套
`audio.input.turn_detection`。冲突的旧/新字段明确拒绝。
`["audio"]` 映射为 OmniDuplex 的音频及对应文本；`["text"]` 为纯文本输出。
Cascade SDK 可在首次、尚未提交输入且应用允许覆盖时指定 `input_modalities: ["text"]` 或 `["text", "audio"]`，与输出模态独立协商；锁定应用应省略该字段。仅文本输入禁发音频，输入模式/语义打断策略变更需重连。见 [文字打断](#文字打断) 与 [Android SDK](../sdk/android/README.md)。

Cascade 应用允许客户端覆盖打断策略时，有效 `overlap_policy=listen_only`
或 `barge_in_on_speech` 分别同步非空 VAD 对象的 `interrupt_response=false/true`，
保留其余字段（包括 `create_response`）。锁定应用仍以应用策略为准。
明确的 `turn_detection=null` 仍禁用 VAD；首次已明确协商语音输入且省略检测器时可沿用应用模式。
未协商输入的原始 SDK 首次省略检测器不被此规则擅自启用；后续显式覆盖非语义打断策略时必须同时提供当前 VAD 对象（或符合原策略的 null），避免用未确认的旧设置覆盖当前判停配置。
语义打断的既有独立协议和权限规则不变。

```json
{"type":"session.update","session":{"type":"realtime","output_modalities":["audio"],"audio":{"input":{"format":{"type":"audio/pcm","rate":16000}},"output":{"format":{"type":"audio/pcm","rate":24000}}}}}
```

纯文本示例：

```json
{"type":"session.update","session":{"type":"realtime","output_modalities":["text"],"turn_detection":null,"extra_body":{"auto_response":false}}}
```

确认 session.updated 后发送带唯一 Item ID 的 conversation.item.create；等待同一
Item 的 added / done 确认，手动模式再发送 response.create，消费相应 response ID 的
output_text.delta / done 与最终 response.done，最后 session.close 等 session.closed。

本项目已验证的内部语音输入口径为 **PCM16 LE 单声道 16 kHz**，音频输出通常
24 kHz（以实际输出事件的采样率为准）。OpenAI GA 默认 PCM 输入为 24 kHz。
`session.updated` 的 VAD 生效回读可位于 `session.turn_detection`（Gateway 将 GA 请求归一化至 Native 配置后实际发布的位置）或 `session.audio.input.turn_detection`；同时出现时值不能相互矛盾。回读缺失、被应用策略覆盖为不匹配的值或冲突不能判定生效。

od-v2 的 GA 形状不默认把 24k 音频当 16k；只有明确以 16k PCM format 声明输入并收到实际 session.updated 格式确认后
才接受音频 append，且拒绝冲突 packet rate。暂不提供经验证的 24k 输入重采样、
无限 token、转写专用 session、外部 voice/降噪参数或任意 response.create overrides；
不支持的字段拒绝，后续单独扩展，而非静默忽略。服务端实际确认值
包含实际模型/应用的 OmniDuplex 扩展参数，不保证第三方 GA SDK 可不经适配直接使用。

## 用户可见思考摘要（可选订阅）

仅当供应商协议明确主动提供给调用者用于展示的公开内容时，经过已授权 API LLM 路由发送。
不发送内部隐藏推理、签名、加密或 redacted 数据，不因配置开启思考就虚构状态或文本。
订阅不更改模型配置、工具执行或输出模态；文字播报、本地模型及没有公开内容的模型不产生摘要。

```json
{"type":"response.reasoning_summary_text.delta","response_id":"resp_1","segment_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","delta":"公开摘要示例"}
{"type":"response.reasoning_summary_text.done","response_id":"resp_1","segment_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","status":"completed","duration_ms":350}
```

`response.created` 后才接受同一 `response_id` 的分段。首条非空白真实增量标记正在思考，
其后按序追加同 `segment_id`（32 位小写十六进制匿名 ID）的 `delta`，终态 `status` 为 `completed`、`cancelled` 或 `failed`。
`duration_ms` 可省略（非负整数，小于 86400000），仅由实际分段观察的单调时钟耗时提供，不是模型内部计算时间。
回复完成、取消、替换时终结未结束的分段，关闭连接后本地结束显示且丢弃迟到事件。
每个增量最多 4096 UTF-8 字节，每回复最多 65536 字节、16 个分段、1024 个增量；超限部分丢弃，不影响普通回复。
这是独立的实时展示通道，不属于普通文本、语音字幕、TTS、输入历史、工具或持久化 Trace；
客户端不得写入通用事件日志/导出，也不能发送这些下行事件作为上行输入。
无事件不代表未启用思考，也不等于已完成；不能从普通输出延时推断。

## 下行与保留原则

| 事件组 | 用途 | od-v2 |
| --- | --- | --- |
| session.created / updated | 建连与配置确认，生命周期不同 | 均保留 |
| session.closed / expired / heartbeat_ack | 双工明确关闭、过期、租约 | 保留 |
| input_audio_buffer.speech_started / stopped / committed / cleared | VAD 边沿、输入提交、清理 | 保留 |
| input_audio_buffer.processed | Native input-clock 流控确认（支持该模式时） | 保留，不当作无意义的通用逐帧 ACK |
| conversation.item.added / done | GA Item 新增及完成 | 保留，Native 不再产生旧版 created，Gateway 不转译该别名 |
| conversation.item.deleted / truncated | Item 清除、播放截断确认 | 保留 |
| conversation.item.input_audio_transcription.completed / failed | 最终识别与错误 | 保留 |
| conversation.item.input_audio_transcription.partial | OmniDuplex 可修订累计识别快照（不像 GA delta 追加）；revision/discarded | 保留并仅在流式 ASR 已授权且绑定确认时透传 |
| speech_text_buffer.updated | 当前请求的接收、排队、合成或撤销状态 | 保留，不作为成功或播放回执 |
| response.created / done | 回复起止，done 的 status 可为 completed、failed、cancelled 等 | 保留 |
| response.output_item.added / done、response.content_part.added / done | 回复中条目与内容分段 | 保留，不能用 Item done 互相替代；按 [GA 事件定义](https://developers.openai.com/api/reference/resources/realtime/server-events#response-content-part-done)，独立 `part.type` 为 `text` / `audio`，条目 `item.content[].type` 为 `output_text` / `output_audio`，二者不可混用，不是旧协议兼容别名 |
| response.reasoning_summary_text.delta / done | 独立的用户可见 Provider 摘要；非普通答复 | 仅 `reasoning` 订阅、已鉴权且当前 API LLM 路由确认后透传 |
| response.output_text.delta / done | 纯文本以 content_index 关联 | 保留 |
| response.output_audio.delta / done | 音频增量与结束 | PCM、格式、归属与播放进度保留；Gateway 对 delta 不重复下发 Native stage_metrics / omniduplex_request_trace，终态不变 |
| response.output_audio_transcript.delta / done | 音频对应文本 | 无内容的空 delta 不发送；Gateway 对音频转写 delta 同样去除重快照，done 保留 |
| response.function_call_arguments.delta / done | 客户端 FC，call_id 关联 | 保留，MCP 执行器独立守护 |
| response.listen | 双工扩展，Judge 结果或显式空提交 | 逐静音 append 的无归属通知从 Native 源头消除；有归属的拒答、显式空提交保留 |
| response.speak / output_audio_buffer.cleared / playback.acknowledged | 双工播放与打断、回执 | 保留 |
| overlap.decision | 双工重叠判定，含同输入同响应的语义恢复 | Native SessionEmitter 按会话/epoch、响应与输入归属、配置、播放 gate、action/reason 等状态变化发布无关联被动 drop/silence_or_noise 与 listen/policy_listen_only（已知缓冲/延后追加形状）；仅累计时长变化不逐帧通知；未知、明确关联、语义恢复和真正打断等所有其他事件完整保留。内部检测、计时、ACK、音频、诊断订阅不变 |
| rate_limits.updated | GA 配额 | Native 不再产生空额度通知，非空仍发送 |
| error | GA 形状或 Gateway 稳定原因，按实际连接与轮次区分 | 保留 |
| console.performance.first_packet / ignored / response | 首包、Judge 统计、响应 trace | 可订阅，采集与落库不变 |
| console.mcp.started / completed | 服务端已授权工具的运行状态 | 可订阅，不影响执行或续轮 |
| Native 私有 Stage I/O、签名路由、ASR/preflight 观测 | 服务器内部 | 不转发、不允许客户端注入 |

被动重叠治理验收：在已更新 Native Head 的专用测试 App 选择播放期间聆听，等待一段语音回复期间保持静音，再开口并完成会话，导出 Playground Realtime 事件。同一响应/输入/gate 上下文内连续 `drop / silence_or_noise` 或已知无关联 `listen / policy_listen_only` 仅首条及状态变化通知，不依赖逐帧累计时长；身份、配置、语音边缘、播放 gate、终态变化后首条保留。`semantic_interrupt_restore`、text_*、真正打断、未知形状、明确归属判定以及播放 ACK 不合并。

性能订阅中，`console.performance.response` 的 `trace.trace_detail.native_requests[]` 和 `console.performance.ignored` 的 `native_request` 可带 `preflight_offset_ms`。该值是辅助请求提交相对网关收到本轮输入（最终转写或文字提交）的估算偏移，单位毫秒，允许负值。缺失时不能推断同步。请求内各 Stage 仍使用原生请求自己的计时。网关只关联相同会话与明确输入的观测，忽略重复或冲突的归属，预判不参与生成 Token 统计。文字 RJ 判定无需回复时，订阅性能的浏览器可按 `input_item_id` 匹配判定耗时，回复行为仍由 `overlap.decision` 表达。

音频和音频字幕增量：Gateway 在服务端观察完整 Native 事件后，仅对 `response.output_audio.delta` 与 `response.output_audio_transcript.delta` 去除 `vllm_omni.stage_metrics` 和 `vllm_omni.omniduplex_request_trace` 的重复快照；保留 `omniduplex_input_item_id`、其他归属字段、PCM/delta、格式、播放 cursor / epoch / audio_text_marks、终态摘要及原服务端采集。需要实时阶段耗时使用 `diagnostics=performance` 的 `console.performance.first_packet / response / ignored`，不从媒体包估算；Console 与 Android 的关联/ACK 无需改变，直连 Head 的内部 Native WebUI 仍可用其独立 Native 指标，非 Gateway OD-v2 SDK 公共承诺。测试脚本对 Gateway 媒体包中重新出现的两个重快照报 `redundant_media_trace_snapshot`。导出日志的媒体占位不等于线上 Base64 字节，重放比较仅度量同一导出 JSON 口径。


其他 Native 双工事件（如会话恢复、内部处理、session.stats、turn.event）不是全部的
公开保证。Gateway 仍依现有 Native 能力和授权过滤，不能将上游的完整事件字典当作
公开 SDK 合约。新事件应增加权限、生产者、消费者、关联 ID、终止语义和测试后再列入此文档。

## 文字打断

全级联（Cascade）的普通文字消息和语音输入遵循同一应用打断策略。发送带唯一 `item.id` 的用户 `conversation.item.create`（内容为 `input_text`），再发送一次 `response.create`。没有正在生成或尚未播完的回复时，语义打断策略仍执行一次最终 RJ，其他策略直接走原文字请求路径。播放期间无需先清空音频、取消回复或伪造播放回执。直接播报仍使用下节的独立协议。

仅文字输入可在允许覆盖的应用首次更新时指定 `input_modalities: ["text"]`，保留 `turn_detection: null`。可沿用应用策略，或在允许覆盖时同次指定 `overlap_policy`。使用语音输出时按实际播放进度发送 `playback.ack`，包括尾包。累计实际 PCM 帧的时长按毫秒向下取整（跨分片保留小数余量，不能逐包取整或四舍五入），与服务端 sent_ms 同口径；禁止上报超过已收到的音频。等待 `session.updated` 确认再发送。仅文字输入配置了明确策略时，网关校验新版 Head 的 `session.text_overlap_policy` 并回显生效的 `session.overlap_policy`。未确认时拒绝建连。语音＋文字输入沿用原有语音策略协商。

- 立即打断（`barge_in_on_speech`）收到已提交的文字后立即中断旧回复并回答。
- 播放期间聆听（`listen_only`）等待旧回复生成结束、任务退出和实际播放完成，再自动回答。单独收到 `response.done` 不代表客户端已播完。
- 语义打断（`semantic_interrupt`）完整文字与非流式 ASR 最终转写使用同一最终 Response Judge（RJ）提示词及 YES/NO 标签，不再执行 IJ。RJ YES 取消仍在生成或尚未播完的旧回复并回答；旧回复已结束则直接答复。RJ NO 不取消旧回复，不产生新回复，并明确关联被忽略的输入。文字不经 ASR、VAD 或麦克风降音。明确只停止播放请使用显式取消。IJ 仅在流式 ASR 增量期间提前判断，提前停止后最终 RJ NO 不会恢复已取消的回复。文字判定超过 1 秒、不可用或结果不确定时不主动取消、不标记已忽略，仍保留原有有界等待与正常放行退路。

通过 `overlap.decision.metadata.input_item_id` 关联本次输入，`metadata.response_id` 标记之前的回复（空闲时无旧回复关联）。只对关联的消息更新状态。使用以下 `reason` 区分处理结果。

| reason | 客户端处理 |
| --- | --- |
| `text_judging` | 等待判定，仍可追加文字 |
| `text_queued` | 播放期间聆听策略排队；继续播放并正常确认 |
| `text_fallback` | 判定异常或超时退路，不是语义判定结果；等待服务端放行 |
| `text_interrupt`、`text_released` | 按原协议处理旧回复的取消或清空，等待新 `response.created` |
| `text_listen` | RJ NO，保留旧回复（若有），无需等待新回复，用户消息保留 |
| `text_cancelled` | 排队期间输入被删除或待答集合改变，原请求不再自动生成 |

`text_listen` 表示无需回复，可在对应消息下显示「已忽略」。多条文字一起被忽略时，`metadata.ignored_input_item_ids` 按消息顺序列出本组 ID。单条只返回 `metadata.input_item_id`。迟到的判定只标记原消息，不修改新输入的等待状态。

判断和排队期间可以继续发送普通文字。每条消息使用新的 `item.id`，按顺序发送对应的 `conversation.item.create` 和一次 `response.create`。若上一组还在等待，新消息会使旧判定失效，最新请求按会话策略一起处理仍未回答的消息。客户端保留各条消息，只用匹配当前输入 ID 的事件更新等待提示。旧请求的 `text_cancelled` 不代表已删除消息，不要重发。收到 `response_already_active` 时，用户消息可能已被接收，不应自动重发。

## 文字播报

全级联客户端先用应用密钥或 Playground 票据建立连接，配置语音输出、24 kHz PCM16 和
`playback_commit_policy: "ack_only"`。仅在 `session.updated.session.omniduplex_speech`
为 `buffered` 或 `incremental` 时可用。缺失或 `disabled` 时不可用，包括
仅文本输出、未确认路由和旧 Head。仅文本输入可搭配语音输出。Gateway 在派发前复核账号、
应用和凭据版本、会话租约与绑定。客户端不能发送内部信号，外部 Agent 不获得主动投递权限。

```jsonl
{"type":"speech_text_buffer.append","request_id":"notice_1","seq":0,"text":"您好。","busy":"wait"}
{"type":"speech_text_buffer.append","request_id":"notice_1","seq":1,"text":"请在提示音后留言。"}
{"type":"speech_text_buffer.commit","request_id":"notice_1","seq":2}
```

- 每行一帧。每次请求用新的 `request_id`，可选单帧 `event_id`，均匹配 `[A-Za-z0-9_-]{1,64}`。每连接最多 4096 个已接收的请求 ID，终止后不可复用。只接受表内事件的明示字段。
- `append` 从整数 0 依次递增，非空且非纯空白，单片最多 512 个 Unicode 码点，每次最多 64 片、2048 码点。按序拼接，沿用原 TTS 的正文规整、应用音色、参数和更严格的模型限制。首片可指定 `busy`，默认 `reject`，可选 `wait`。正常说话、输出、工具续答和未确认的余音优先，最多排队一条，首片起最多等 10 秒，不插播。
- 首片起 30 秒内提交一次 `commit`，序号等于片数。仅声明支持增量输入的 API TTS 可提前合成，无首音时点保证。本地 Talker 和整段模式等提交后启动。合成上限 60 秒，受现有推理容量、Worker 超时和[连接复用边界](API_TTS.md#provider-connection-lifecycle)约束。无自动重试、续播或跨连接恢复。
- `clear` 仅带 ID，撤销接收、排队或合成中的播报。已创建的响应支持现有定向取消和打断。生成结束后清余音用 `output_audio_buffer.clear`。同步停止对应本地音源，丢弃迟到帧。切为纯文本输出、撤权、会话关闭时清理未完成请求。
- `speech_text_buffer.updated` 返回 `request_id`、`next_seq`、`committed`、`state`（`buffering`、`queued`、`synthesizing`、`cleared`），已分配响应时附 `response_id`。响应创建前撤销可直接结束。创建后按 `response.created` 和 `response.done` 的 `response.metadata.source = "speech"`、`request_id` 关联，按 `response.id` 处理字幕、PCM、终态和播放回执。仅生成成功、音源播放结束且最后的累计游标获确认后标记播完。
- 帧拒绝返回 `error.code` 和合法的 `error.request_id`。能力、忙碌、顺序或重复、格式、容量和超时分别为 `speech_unavailable`、`speech_busy`、`speech_conflict`、`speech_invalid`、`speech_limit`、`speech_timeout`。上游故障沿用现有单轮错误和失败终态。失去授权会断开连接。
- 播报直接进入 TTS，正常用户发声仍走原打断策略。字幕按 assistant 保存并标记来源，播放回执不将其写入模型上下文。响应记录 `origin=speech`，不关联用户输入，不计 LLM 用量和普通 TTFT/TTFA。`trace_detail.speech` 分别给出从接收至提交、派发、首末音和终态的耗时，从创建响应至首末音的耗时、PCM 采样数和确认游标。播放进度来自客户端，不能证明听感或供应商结算用量。

控制台 Realtime API 的「文字播报」章节提供可复制的整段、流式、排队和取消示例。验证见 [S01](VALIDATION.md)。

## 消息大小与测试

`python3 scripts/realtime-wire-budget.py` 是纯离线的 60 秒固定 PCM/ACK 负载模拟：
20/40/60ms 输入分别 3000/1500/1000 个 append，JSON 字节约 2.94/2.75/2.68 MB，
额外最坏帧聚合等候 0/20/40ms。采样容量相同，JSON 包装减少但不能推断实机延迟。
模拟 20ms 播放片段时，20/50/100ms 累计 ACK 分别 3000/1001/601 条（最终游标补报）。
供应商输出片段节奏不固定，此非现场测量。**不改变 20ms 音频默认帧长及实际 ACK 行为。**

测试遵循事件 JSON、关联、终态、独立会话和消息体字节计数，不需要额外 AI。
记录计数、字节及时间，而不是 Base64 或真实对话正文；原始 event-debug export
含脱敏预览，不能当作传输字节的实测。

- Console 后端：`cd console/backend && python -m unittest tests.test_realtime_wire -v`。
  覆盖协议协商、GA 子集、未知参数、关联与终态、MCP 订阅、Gateway 实际 relay 和
  FastAPI / 本地上游 WebSocket（数据库鉴权/租约使用测试替身）。
- Native 源码/构建 CI：使用 Dockerfile.unified 固定 pin，应用实际补丁并执行
  `OMNI_WIRE_PINNED_SOURCE=/path/to/pinned/vllm_omni PYTHONPATH=plugins python -m unittest discover -s tests -p test_realtime_wire_projection.py -v`。
  使用 pinned 投影与真实 typed event serializer，执行静音 append 分支，不需 GPU。
- 无参数验收/性能入口根据原有 `.env.test` 自动选择唯一 od-v2；分别
  按需订阅 performance 并记录每类上下行包数、UTF-8 JSON 字节，按会话检查实际
  ACK、输出样式、Item/Response 归属、事件终态与并发。不再接受旧别名、仅文本
  回复中的语音转写、空 quota 通知。性能测试检查静音不逐帧产生无关联 listen。
  原有预算、费用确认和自动停止策略保持。仍需升级同批组件后用授权测试应用现场验证。
  C03 并发取消已纳入 `all`，亦可单独运行 `cancel`；条件、预算与判定见 [共享测试配置](REALTIME_TEST_CONFIG.md#c03-并发取消)。
