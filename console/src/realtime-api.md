# OmniDuplex Realtime API

<!-- 快速开始 intro -->
## 接入必读

通过 WebSocket 连接 OmniDuplex，在同一会话中发送文字或语音，流式接收回复。以下示例用于全级联；MiniCPM-o 端到端应用使用同一 OD-v2 鉴权与语音事件，但仅发送连续语音，不支持文字输入、手动触发、播报、工具或级联判停策略。连接前先[设置输入模态](#input)，再选择回复方式。首次接入可先跑通[文本示例](#python)。

### 连接地址

```http WebSocket 握手
wss://console.example.com/v1/realtime?model=cascade&protocol=od-v2
Authorization: Bearer <APP_API_KEY>
```

在服务端使用应用密钥。在 Playground 调试可用应用时，无需填写密钥。[查看鉴权说明 →](#auth)

### 输入模态　[配置输入、输出与打断策略 →](#input)

通过 `session.output_modalities` 选择输出。应用密钥客户端可在首次 `session.update` 中设置 [input_modalities](#input) 和[语义打断](#interrupt)。两项均受应用的「允许客户端覆盖」控制。

[[flow]]

### 选择接入方式

| 目标 | 建议阅读 |
| --- | --- |
| 得到第一条回复 | [运行 Python 示例](#python)，再对照[服务端事件](#server)检查终态。 |
| 实现双工语音 | 先配置[音频与轮次](#audio)，再实现[打断策略](#interrupt)和[播放回执](#ack)。 |
| 播报指定文字 | 通过[文字播报](#speech)追加开场白或通知，直接合成语音。 |
| 调用客户端函数 | 了解[Function](#tools)的注册、调用和结果回传流程。 |

<!-- 快速开始 auth -->
## 连接与鉴权

在「应用 → 快速接入」确认接入地址和推理模式。使用受信任的 WSS 地址传输密钥。由当前登录域的已启用用户在「API 密钥」为应用创建并妥善保存密钥，完整值只显示一次。用服务端 WebSocket 客户端发起握手。

```http WebSocket 握手
wss://console.example.com/v1/realtime?model=cascade&protocol=od-v2
Authorization: Bearer <APP_API_KEY>
X-OmniDuplex-User-Id: demo_42
```

| 字段 | 网关规则 |
| --- | --- |
| `model` 查询参数 · 可选 | 仅允许传一次。省略时从密钥绑定的应用解析。显式指定时须和应用一致。本文使用全级联应用，示例值为 `cascade`。 |
| `protocol` 查询参数 | 使用 `od-v2`。省略时也使用此协议，其他值或重复参数会导致握手失败。 |
| `diagnostics` 查询参数 · 可选 | 默认不订阅诊断事件。可按需指定 `performance`（性能）、`mcp`（服务端工具进度）、`reasoning`（公开思考摘要），例如 `diagnostics=performance,mcp`；订阅不授予额外权限。 |
| `Authorization` 请求头 · 密钥接入必填 | 仅一个 Bearer 头。使用应用密钥，不传供应商凭据。密钥握手不可携带 Origin。请勿在浏览器代码、URL 或日志中写入密钥。 |
| `X-OmniDuplex-User-Id` 请求头 · 可选 | 仅限密钥接入，最多一个。取值匹配 `[A-Za-z0-9_.:-]{1,128}`。使用不含个人资料的稳定标识。省略或填 `defaultUser` 时，计入该应用的同一个默认用户组。该字段只用于统计，不能授予权限。 |

### 控制台在线调试

Playground 使用登录态、同源 Cookie 和一次性短期票据。重连时重新申请票据。第三方服务接入使用上面的密钥方式。

### 握手之后

使用 JSON 文本帧，每帧一个对象，顶层 `type` 为事件名。连接后先发 [session.update](#session)，等候配置确认。若握手直接被拒绝，先检查应用状态、密钥和请求头。[查看排查步骤](#errors)

<!-- 快速开始 input -->
## 输入模态与打断

首次发送 `session.update` 时，用 `input_modalities` 声明输入，用 `output_modalities` 选择回复通道，用 `overlap_policy` 指定用户插话时的处理方式。

[[config]]

### 输入模态与权限

| 选择 | 客户端行为 |
| --- | --- |
| 仅文本输入 `["text"]` | 用 `conversation.item.create` 提交 `input_text`。不开启麦克风，关闭自动判停。网关拒绝追加或提交音频。可以请求语音回复。 |
| 语音＋文本输入 `["text","audio"]` | 用 `input_audio_buffer.append` 发送音频，也可单独发送文字。仅需说话时可以只发音频。显式选择这两种输入模态时不附带视频帧。[查看格式与轮次](#audio) |
| 允许客户端覆盖 | 本次连接可选输入模态及[打断策略](#interrupt)。仅文本输入时不启用语音打断。语音输入、仅文本输出时不请求语义打断。若应用默认启用语义打断，请显式选择立即打断或播放期间聆听。 |
| 禁止客户端覆盖 | 省略输入模态和语义打断请求。即使客户端构造请求，网关也会拒绝这两项显式覆盖。权限在应用中配置，不能通过会话自行开启。 |
| 继承配置 | 省略输入模态和语义打断请求时沿用应用策略。纯文本使用 `turn_detection: null` 和 `output_modalities: ["text"]`。语义打断可继承应用设置。纯文本的文字策略与语音判停独立。 |

更改输入模态或启停语义打断请重新连接。Playground 的输入模式在「开始通话」旁设置，内部协商字段不对应用密钥客户端开放。

<!-- 快速开始 python -->
## Python 文本示例

准备一个允许仅文本输出、未启用工具的测试应用。使用 Python 3.11+，在可信服务端安装依赖。确认脚本中的地址属于你的服务，通过进程环境提供 `OMNIDUPLEX_API_KEY`。这是示例脚本读取的变量。

```sh Shell
python -m pip install websockets==15.0.1
```

保存为 `hello.py`，执行 `python hello.py`。下面的客户端一次只发一条消息，只在收到成功终态且有文本时输出回复。

[[quickstart]]

预期终端打印一条回复，随后关闭连接。60 秒是此示例的本地等待上限。若只收到音频，检查应用是否锁定输出。若会话失败，请查看[错误与重连](#errors)。

<!-- 协议参考 session -->
## session.update

客户端 → 服务端。按[输入模态和输出模态](#input)准备首帧，连接后首先发送此事件。收到 `session.updated` 后再投递输入。单独收到 `session.created` 时继续等待。下例适用于允许覆盖的应用。若应用禁止覆盖，请按[首帧示例](#input)继承配置。

```json JSON · 仅文本会话
{
  "type": "session.update",
  "session": {
    "type": "realtime",
    "input_modalities": ["text"],
    "output_modalities": ["text"],
    "turn_detection": null,
    "extra_body": {"auto_response": false}
  }
}
```

### 常用字段

顶层 `type` 和 `session` 必填，可带 `event_id` 标记请求。下表以 session 为根。字段省略时由应用或服务决定，已锁定的设置不能由客户端覆盖。

| 字段与类型 | 用法和适用条件 |
| --- | --- |
| `type` · string | 本文使用 `realtime`。语音输入还需明确协商 16 kHz PCM 格式。 |
| `model` · string | 可省略，传入时应与应用绑定的公开模式一致。 |
| `input_modalities` string[] · 可选 | 首次配置时指定[输入模态](#input)。可选 ["text"] 或 ["text","audio"]。省略保留旧行为。仅应用允许覆盖时可指定，拒绝空数组、重复值、未知模态和单独的 ["audio"]。 |
| `overlap_policy` string · 可选 | [打断策略](#interrupt)。可选 `barge_in_on_speech`、`listen_only` 或 `semantic_interrupt`。语义打断仅可在允许覆盖且支持该能力的会话中首次配置。省略时沿用应用策略；仅文本输入支持独立文字打断，不触发语音判停。 |
| `output_modalities` · string[] | 仅文本用 `["text"]`，语音及其转写用 `["audio"]`。只能选一个值，切换输出不会关闭麦克风。 |
| `audio` · object | 在 `input.format` 和 `output.format` 分别声明 16 kHz 和 24 kHz 的 PCM 格式。[查看语音示例](#audio) |
| `turn_detection` · object 或 null | 服务端轮次判停。显式声明仅文本输入时可省略或传 null。语音应用可继承已设置的轮次策略。[查看语音配置](#audio) |
| `instructions` · string | 会话提示词。沿用应用配置时省略。 |
| `temperature` · number `max_output_tokens` · integer | 采样温度与生成 Token 上限。以应用绑定模型的参数声明和覆盖权限为准。 |
| `extra_body` · object | 文本示例将 `auto_response` 设为 false，通过 `response.create` 主动请求回复。不能任意透传供应商参数。 |
| `playback_commit_policy` · string | 语音播放确认策略。语义打断要求 `ack_only`，按实际已播进度[发送回执](#ack)。纯文本回复无需回执。 |
| `tools` · array | 首次配置注册本连接的 [Function](#tools)。未注册时省略。 |

> 应用的模型和配置版本在鉴权时确定。修改应用设置后请新建连接。更新单个参数前先检查路由支持情况，避免把某个模式的扩展字段发给另一个模式。

<!-- 协议参考 client -->
## 客户端事件

每次发送一个 JSON 文本帧。以下按任务列出网关识别的上行事件。具体能力还要由所选推理服务支持。

### 发送一条文字消息

完成[会话配置](#session)后，给每条消息分配新的 item.id。手动回复模式下，先写入消息。收到 `conversation.item.added` 并核对 item.id 后，再发送第二帧请求生成。

```json JSON · 写入用户消息
{
  "type": "conversation.item.create",
  "item": {
    "id": "item_demo_1", "type": "message", "role": "user",
    "content": [{"type": "input_text", "text": "你好"}]
  }
}
```

```json JSON · 请求生成
{"type": "response.create"}
```

`response.create` 可省略 response 或传空对象。网关拒绝在此事件中携带生成选项。请在 `session.update` 中设置允许的参数。

### 按任务查找事件

| 事件 | 用途 |
| --- | --- |
| `session.update` `session.heartbeat` `session.close` | 配置、心跳和关闭。Playground 在就绪后每 30 秒发一次心跳。心跳不能替代音频或文字输入。 |
| `input_audio_buffer.append` `input_audio_buffer.commit` `input_audio_buffer.clear` | 追加、手动提交或清空输入缓冲。启用自动判停时不要重复提交。[音频格式](#audio) |
| `conversation.item.create` `conversation.item.truncate` `conversation.item.delete` | 创建对话项或写回函数结果。截断和删除请求是否可用需核对服务实现。 |
| `speech_text_buffer.append` `speech_text_buffer.commit` `speech_text_buffer.clear` | 追加、提交或撤销[文字播报](#speech)。 |
| `response.create` `response.cancel` `output_audio_buffer.clear` | 发起生成、请求取消、清空输出。[处理已排队的音频](#ack) |
| `playback.ack` `playback.interrupted` | 回报已播放进度或播放中断。按回复隔离。 |
| `playback.quality` `client.audio_processing` | 网关允许的扩展事件。具体消费行为需按部署核实，基本对话无需发送。 |

<!-- 协议参考 server -->
## 服务端事件

按 type 分发。输入项用 `item_id` 关联，回复用 `response_id` 或 `response.id` 关联，工具调用用 `call_id`。同一连接可能交错返回多条事件。

| 事件 | 客户端处理 |
| --- | --- |
| `session.created` `session.updated` | 创建会话和确认配置。显式指定输入模态时核对返回的 input_modalities。使用语义打断前还要检查[能力确认字段](#interrupt)。 |
| `input_audio_buffer.speech_started` `input_audio_buffer.speech_stopped` `input_audio_buffer.committed` | 检测到发声、停顿和输入提交。检测到发声时旧回复可能仍在播放，按打断策略处理。 |
| `conversation.item.input_audio_transcription.partial` | 有中间结果时，按同一 item_id 递增的 revision 用 partial_transcript 替换草稿，discarded 为 true 时撤回。不要把每次草稿追加到正文。 |
| `conversation.item.input_audio_transcription.completed` `conversation.item.input_audio_transcription.failed` | 用最终 transcript 替换草稿，失败时清除该项。部分路由仅有最终结果。 |
| `conversation.item.added` `conversation.item.done` | 按 item.id 关联消息写入确认和完成通知。 |
| `speech_text_buffer.updated` | 按请求 ID 更新[文字播报](#speech)状态。先核对 `session.omniduplex_speech`。 |
| `response.created` `response.output_text.delta` | 开始回复，按 response_id 匹配并按顺序拼接文本 delta，避免把完整终稿再拼一次。 |
| `response.output_audio.delta` | 解码 Base64 音频并排队。音频字幕事件 `response.output_audio_transcript.delta` 应独立处理；两种增量保留必要的归属与播放数据，不带 Native 重复阶段/请求 Trace 快照。需要性能信息请订阅 `diagnostics=performance` 或读取响应终态摘要。 |
| `response.reasoning_summary_text.delta` `response.reasoning_summary_text.done` | 仅 `reasoning` 订阅、当前授权 API LLM 实际公开的可展示摘要。按 response_id/segment_id 关联，不混入回复/TTS/日志；无事件不代表关闭思考。 |
| `response.function_call_arguments.done` | 参数收齐后校验函数名与参数。只执行本连接注册的[客户端函数](#tools)。 |
| `output_audio_buffer.cleared` | 停止对应播放，丢弃队列和迟到帧。 |
| `response.done` | 读取 response.status。completed 表示本次生成完成，cancelled 表示取消，failed 时检查 status_details.reason。工具可能触发续答，播放器也可能仍有余量。 |
| `error` `session.closed` `session.expired` | 处理错误、关闭或过期。结合连接状态判断[能否继续](#errors)。 |

### 文本回复示意

以下仅展示消费所需的字段。

```json JSON · 文本增量
{"type":"response.output_text.delta","response_id":"resp_1","delta":"你好"}
```

```json JSON · 生成结束
{"type":"response.done","response":{"id":"resp_1","status":"completed"}}
```

<!-- 实时语音 audio -->
## 音频与轮次

本例选择[语音＋文本输入](#input)，沿用应用的语音判停策略，适用于允许覆盖、已配置自动判停和自动回复、允许语音输出的全级联应用。先协商 PCM16，等 `session.updated` 确认 `session.audio.input.format` 的 type 为 `audio/pcm`、rate 为 16000 后再送音频。没有确认时不要上传。

```json JSON · 语音会话
{
  "type": "session.update",
  "session": {
    "type": "realtime",
    "input_modalities": ["text", "audio"],
    "output_modalities": ["audio"],
    "audio": {
      "input": {"format": {"type": "audio/pcm", "rate": 16000}},
      "output": {"format": {"type": "audio/pcm", "rate": 24000}}
    },
    "playback_commit_policy": "ack_only"
  }
}
```

### 每 20 ms 发送一帧

沿用 Playground 的分包方式。16 kHz 单声道、16 位小端 PCM，每 20 ms 包含 320 个采样点，共 640 字节。将原始字节编码为 Base64，去掉 WAV 文件头。下例的 audio 是占位符。

```json JSON · 首帧
{
  "type": "input_audio_buffer.append",
  "audio": "<BASE64_PCM16>",
  "format": "pcm16",
  "sample_rate_hz": 16000,
  "duration_ms": 20,
  "audio_end_ms": 20
}
```

按已发送音频累计更新 audio_end_ms。第二个等长分片应填 40。输出按返回的 sample_rate_hz 播放，本例请求 24 kHz。按[实际播放进度](#ack)确认。

### 从 PCM 采集流构造分片

下面的函数接收已按 20 ms 切好的原始 PCM 字节串。接入实时采集回调时，每取得一帧就调用一次。每次新建连接时将帧序号从 1 重新计数。

```python Python · 构造上行事件
import base64
import json

def audio_frame(pcm: bytes, index: int) -> str:
    if len(pcm) != 640 or index < 1:
        raise ValueError("检查音频帧长度或帧序号")
    return json.dumps({
        "type": "input_audio_buffer.append",
        "audio": base64.b64encode(pcm).decode("ascii"),
        "format": "pcm16", "sample_rate_hz": 16000,
        "duration_ms": 20, "audio_end_ms": 20 * index
    })
```

### 什么时候结束一轮

| 模式 | 判断方式 |
| --- | --- |
| 普通 VAD `server_vad` | 按静音判断停顿。自动提交和自动回复开启时，继续送音频并等待服务端回复，不再手动触发。 |
| 语义 VAD `semantic_vad` | 受支持的全级联路由先检测停顿，再由 Smart Turn 判断是否说完。首次静音、最大静音和完成概率以应用及部署为准。 |
| 手动提交 | 仅在允许手动语音轮次的路由使用 `input_audio_buffer.commit`。关闭自动回复时再发一次 `response.create`。请先检查应用锁定与打断策略。 |

<!-- 实时语音 speech -->
## 文字播报

让当前应用用已绑定的音色读出开场白或业务通知。文字直接送到 TTS，沿用应用的发音和文本规整规则。无需创建用户消息，也无需发送 `response.create`。

> 先检查 `session.updated`。仅在 `session.omniduplex_speech` 返回 `buffered` 或 `incremental` 时发送。字段缺失或为 `disabled` 时停止。

[[speech]]

### 哪些会话可以播报

仅限已授权的全级联会话。使用应用密钥接入，或在 Playground 连接语音输出后点击发送按钮左侧的「文字播报」。在现有消息输入框输入要播报的文字，点击文字播报按钮（一次最多 500 个字符）；普通发送仍走对话流程。确认 `output_modalities` 为 `["audio"]` 且 `playback_commit_policy` 为 `ack_only`。仅文本输入也可以播报，纯文本输出不可以。无法确认语音能力时，不要改用用户消息重试。

服务端在当前连接上复核应用、账号、密钥、会话和 TTS 路由。播报事件不接受目标会话、模型、音色、凭据或额外合成参数。应用禁止客户端覆盖时，继承应用配置。[查看首帧示例 →](#input)

| 能力值 | 什么时候开始合成 |
| --- | --- |
| `buffered` | 允许多次追加。提交后才把完整文本交给 TTS。 |
| `incremental` | 输出空闲时，可在提交前将可朗读的片段送入 TTS。短句可能到提交后才有首音。即使已收到音频，仍需提交一次。 |
| `disabled` 或缺失 | 当前会话不可用。检查路由、输出模态、播放策略及部署版本。端到端不切换到其他模型。 |

### 追加、提交与清除

每条上行播报消息都要带 `type` 和 `request_id`。为每次播报生成新的请求 ID，同一播报沿用该值。使用 1 至 64 位字母、数字、下划线或短横线，推荐 UUID。可选 `event_id` 关联单帧错误。

| 客户端事件 | 必填字段与顺序 |
| --- | --- |
| `speech_text_buffer.append` | `seq` 从整数 0 开始逐片加 1。`text` 为非空、非纯空白字符串。按原顺序拼接，空格随相邻文字发送。仅首片可选 `busy`。 |
| `speech_text_buffer.commit` | `seq` 等于已追加的片数。只发一次，不带正文。不可再追加。 |
| `speech_text_buffer.clear` | 按请求 ID 撤销缓冲、排队或合成中的播报，不带序号。已收到响应 ID 时也可定向使用 `response.cancel`。生成结束后用 `output_audio_buffer.clear` 清除余音。 |

单片最多 512 个 Unicode 码点，每次最多 64 片、2,048 个码点。模型限制更严时按模型限制执行。首片起 30 秒内提交，合成最长 60 秒。模型或服务时限更短时按较短时限执行。每个会话最多保留 4,096 个播报请求 ID，到限后新建会话。

### 在 Python 客户端中发送

沿用[Python 示例](#python)的连接和发送函数，将首帧改为应用允许的语音输出。以下片段在收到 `session.updated` 后使用，`session` 取自该事件。保持接收循环运行，按下表处理音频和回执。

```python Python · 发送一条通知
if session.get("omniduplex_speech") in ("buffered", "incremental"):
    rid = uuid.uuid4().hex
    send("speech_text_buffer.append", request_id=rid, seq=0,
         text="欢迎来电。")
    send("speech_text_buffer.commit", request_id=rid, seq=1)
```

### 忙时如何处理

用户正在说话、正常回复或工具续答未结束、播放器仍有余音时，默认 `busy: "reject"`，返回 `speech_busy`。传 `busy: "wait"` 可短时排队。同一时间最多一条播报占用输出，另可缓冲或排队一条，等待从首片开始最多 10 秒。等待中可继续追加并提交，正常对话优先。

排队时不合成。切换为纯文本输出、撤权或断开连接时丢弃未完成播报。用户新发声仍按[立即打断、语义打断或播放期间聆听](#interrupt)处理。停止时先清本地音频队列，忽略对应响应的迟到帧。不要自动重发，已合成的部分可能产生用量。

### 跟踪播报进度

```json JSON · 已接收首片
{"type":"speech_text_buffer.updated","request_id":"notice_1","state":"buffering","next_seq":1,"committed":false}
```

```json JSON · 开始响应，节选
{"type":"response.created","response":{"id":"res_1","metadata":{"source":"speech","request_id":"notice_1"}}}
```

| 服务端事件 | 客户端处理 |
| --- | --- |
| `speech_text_buffer.updated` | 按 `request_id` 核对 `next_seq` 和 `committed`。`buffering` 正在收集，`queued` 正在等待，`synthesizing` 已启动合成，`cleared` 表示响应创建前已撤销。接收确认不代表合成成功。 |
| `response.created` `response.done` | 用 `response.metadata.request_id` 对应播报，按 `response.id` 收取字幕和音频。每个已创建的响应有一个生成终态。检查 `completed`、`failed` 或 `cancelled`。 |
| `response.output_audio_transcript.delta` `response.output_audio.delta` | 按 `response_id` 拼接原文字幕，解码并播放音频。助手播报标记为 `source: "speech"`，不生成用户输入，也不自动加入后续模型上下文。 |
| `playback.acknowledged` | 按实际播放进度发送 [playback.ack](#ack)。响应生成完成、播放器播完且最后的累计进度得到确认后，才能标记已播完。 |

### 错误与恢复

按 `error.code` 处理拒绝，用 `error.request_id` 关联合法的请求 ID。已创建的响应遇到合成故障时，检查 `response.status_details.reason`。不要把已播放的部分从头再播。

| 错误码 | 如何处理 |
| --- | --- |
| `speech_unavailable` | 检查会话授权、能力与语音输出。撤权或过期可能直接关闭连接。 |
| `speech_busy` `speech_timeout` | 忙时拒绝、队列已满或任务超时。未开始的任务不会进入合成。等待超时后不得继续追加。 |
| `speech_invalid` `speech_limit` | 检查字段、空白文本、长度和分片上限。无可朗读正文时结束本次请求，不产生空的成功播报。 |
| `speech_conflict` | 片段乱序、重复提交、请求已终止或 ID 已使用。拒绝该帧，不重复合成。需要放弃仍在进行的请求时显式清除。 |

<!-- 实时语音 interrupt -->
## 打断策略

用户在 AI 播放期间说话时，`overlap_policy` 决定是否停止当前回复。`turn_detection` 负责判停，`playback_commit_policy` 负责记录实际播放进度。

| 策略 | 用户插话时的行为 |
| --- | --- |
| 立即打断 `barge_in_on_speech` | 满足连续发声条件后中止原回复。Cascade 已授权有效策略为立即打断时同步非空 VAD 的 `interrupt_response=true`。 |
| 播放期间聆听 `listen_only` | 保留当前播放并接收新输入。Cascade 已授权有效策略为聆听时同步非空 VAD 的 `interrupt_response=false`。明确 `turn_detection: null` 不启用 VAD。 |
| 语义打断 `semantic_interrupt` | 由服务端判断插话是否需要打断。客户端可以临时降音。确认取消时停止播放，确认恢复时恢复音量。 |

普通文字在已确认的语义策略下，与非流式 ASR 完整转写使用同一最终 RJ；IJ 仅在流式 ASR 增量期间用于提前打断。RJ YES 时如有旧回复则取消，开始新回复；NO 保留旧回复且本次不回答。文字输入的 `overlap.decision` / `text_listen` 按 `metadata.input_item_id` 关联被忽略消息，客户端不应等待新回复或自动重发。播放期间聆听的排队行为不变；详见[文字打断协议](https://github.com/leslie2046/OmniDuplex/blob/main/docs/REALTIME_WIRE.md#文字打断)。

### 主动请求语义打断

全级联语音会话需允许客户端覆盖、开启语音输入和输出，并由推理服务确认判定能力。以下示例继承应用的判停设置。使用普通或语义 VAD 均可，语义 VAD 本身不会开启语义打断。

```json JSON · 首次发送
{
  "type": "session.update",
  "session": {
    "type": "realtime",
    "input_modalities": ["text", "audio"],
    "output_modalities": ["audio"],
    "overlap_policy": "semantic_interrupt",
    "playback_commit_policy": "ack_only",
    "audio": {
      "input": {"format": {"type": "audio/pcm", "rate": 16000}},
      "output": {"format": {"type": "audio/pcm", "rate": 24000}}
    }
  }
}
```

如果显式配置判停，需使用 `server_vad` 或 `semantic_vad`，并保持 `create_response: true` 和 `interrupt_response: false`。不要把内部语义开关放入 extra_body。

### 先确认，再发送音频

```json JSON · 服务端确认关键字段
{
  "type": "session.updated",
  "session": {
    "type": "realtime",
    "input_modalities": ["text", "audio"],
    "output_modalities": ["audio"],
    "overlap_policy": "semantic_interrupt",
    "audio": {"input": {"format": {"type": "audio/pcm", "rate": 16000}}},
    "omniduplex_semantic_interrupt": true
  }
}
```

核对输入模态、16 kHz PCM 输入格式和回复通道。只有 `session.omniduplex_semantic_interrupt` 为 true 才能按语义打断送音频。仅收到 session.created、能力未确认或连接关闭时停止发送。检查应用权限和实例版本，不要自动换成其他策略。

### 判定期间如何播放

同一重叠上下文连续的无归属静音/噪声 drop 判定只报告首条，不能用该事件计数推断音频帧数或持续时长。听到用户发声时可降低当前回复的音量，继续按[实际播放进度回执](#ack)。收到同一输入和回复的 `overlap.decision`，且 reason 为 `semantic_interrupt_restore` 时恢复音量。收到 `output_audio_buffer.cleared` 或取消终态时停播，丢弃迟到的音频分片。

### 主动停止当前回复

立即停掉本地音源、清空对应队列，再发送定向清空请求。也可用 `response.cancel` 取消生成。一次主动取消不会切换后续的打断策略。

```json JSON · 清空输出
{"type":"output_audio_buffer.clear","response_id":"resp_1"}
```

<!-- 实时语音 ack -->
## 播放回执

`playback_commit_policy` 决定服务端怎样把已播放的回复计入对话历史。收到音频分片、收到 `response.done` 都不能证明用户已听完。

### 选择确认策略

| 策略 | 适用条件 |
| --- | --- |
| `ack_only` | 实时语音推荐使用。服务端按客户端确认的播放进度处理历史。[语义打断](#interrupt)要求此策略。漏报可能阻塞后续回复或工具续答。 |
| `commit_all_on_done` | 原生引擎的另一种策略。正常生成完成且缺少回执时，可能将整段回复计入历史。是否生效取决于实际运行时，不适用于语义打断。 |

### 生成了 10 秒，只播放了 3 秒

如果播放器已经播放到 3 秒，此时用户打断，只确认 3000 ms。不要填入已经下载的音频时长，也不要把排队但尚未播放的部分计入回执。

```json JSON · 客户端发送
{
  "type": "playback.ack",
  "response_id": "resp_1",
  "item_id": "item_audio_1",
  "played_ms": 3000,
  "committed_ms": 3000
}
```

| 字段 | 填写方式 |
| --- | --- |
| `response_id` · string | 下行音频所属的回复 ID。每条回复单独累计，新回复重新计时。 |
| `item_id` · string | 使用下行音频对应的对话项 ID，不能用用户输入项的 ID 代替。 |
| `played_ms` · integer | 当前回复实际播放到的位置，按累计 PCM 样本换算毫秒并向下取整，跨分片保留余量。先播放 200 ms，再播放 120 ms，第二次应报 320。 |
| `committed_ms` · integer | 允许服务端计入历史的累计进度。按已播放的位置递增提交，不超过 played_ms。通常两者填同一数值。 |

### 什么时候发送

在播放器确认分片已播放后发送。即使已收到生成终态，仍需确认剩余的实际播放。主动停止播放时只保留确实已播的进度，丢弃被取消分片的迟到回调。纯文本回复不发送播放回执。

<!-- 应用扩展 tools -->
## Function

应用密钥客户端只能注册 Function。客户端负责执行本连接注册的函数，并将执行结果回传给服务端。

### 注册客户端函数

在首次 [session.update](#session) 中通过 `session.tools` 声明函数。声明仅在当前连接内有效，重连后需要重新注册。

```json JSON · 声明函数
{
  "type": "session.update",
  "session": {
    "type": "realtime",
    "tools": [{
      "type": "function",
      "name": "read_volume",
      "description": "读取设备当前音量百分比",
      "parameters": {"type":"object","properties":{},"required":[]}
    }]
  }
}
```

### 接收调用并回传

以下是 `response.function_call_arguments.done` 的关键字段。确认函数属于本连接，解析 arguments 字符串并按 Schema 校验。对每个 call_id 最多执行一次。

```json JSON · 收到调用
{"type":"response.function_call_arguments.done","call_id":"call_7","name":"read_volume","arguments":"{}"}
```

使用同一个 call_id 回传字符串结果。取消、超时或断开后丢弃旧回调。

```json JSON · 回传结果
{
  "type": "conversation.item.create",
  "item": {
    "type": "function_call_output",
    "call_id": "call_7",
    "output": "{\"volume\":35}"
  }
}
```

### 请求续答

手动续答时，等本次生成结束并回传全部函数结果后，再发送一次 `response.create`。如果服务端已接手续答，请等待下一条回复，避免重复请求。

> 函数名不能与应用已有工具重名。合并时名称须匹配 `[A-Za-z0-9_-]{1,64}`，工具总数不能超过 32 个。更改函数列表后请重连。

<!-- 应用扩展 modes -->
## 模型与输出切换

接入地址使用应用的公开模式名。实际的 ASR、LLM、TTS 选择由应用绑定决定，不在 URL 指定供应商模型。

| 应用模式 | 接入范围 |
| --- | --- |
| 全级联 · `cascade` | 文字与语音。可绑定本地或受管服务。语义 VAD、语义打断等能力依赖实际路由和服务确认。 |
| 端到端 · `minicpm-o` | 当前控制台网关未开放此模式的 Realtime 接入，不生成该模式的连接示例。 |

### 切换回复通道

首次连接通过 `session.output_modalities` 选择输出。[查看输入模态的独立设置](#input)。允许覆盖、服务明确支持会话更新时，检查最新 `session.updated` 中的实际结果。不能确认时请按目标配置重建连接。启用了语义打断的密钥语音会话需要音频输出。

Playground 在支持并确认切换的全级联连接中可以切换文字和语音＋文字输出，确认后从下一条回复生效。历史音频仍可能在播放。Playground 专用控制消息不属于应用密钥协议。

### 参数覆盖

未传的参数先继承应用设置，再沿用服务默认。应用锁定的参数不能覆盖。受管 LLM 不接受 `extra_body.top_k`、`min_p` 和 `repetition_penalty`。其它采样项与 `tts_parameters` 需按所选模型声明、范围和适用条件填写。

<!-- 排查问题 errors -->
## 错误与重连

先区分握手拒绝、会话关闭和单轮失败。保留脱敏时间、事件类型、回复 ID 和明确返回的错误码。请勿记录授权头、原始音频、对话内容或工具参数。

### 首次配置未生效

先检查应用是否允许客户端覆盖。关闭时请省略输入模态和语义打断参数。检查输入数组、打断策略和播放确认是否冲突。仅文本输入不能发音频；文字语义打断须按首次已授权文字策略协商，不请求语音判停。不要反复重发被拒绝的配置。

旧版网关可能不识别输入模态和语义打断参数。未收到匹配的 [session.updated 确认](#interrupt) 时请停止上传，核对网关和推理服务版本。

### 握手或会话中断

```json JSON · 并发已满
{"type":"error","error":{"code":"capacity_exhausted","message":"Platform connection limit reached"}}
```

| 现象或错误码 | 处理方法 |
| --- | --- |
| 握手被拒绝 | 可能只有 HTTP 失败。检查应用和密钥是否有效、是否误带 Origin、model 是否匹配、用户标识是否合规。 |
| 1008 | 检查权限变更、帧格式、事件名与参数。使用 JSON 文本帧，勿发送原始二进制音频。请勿原样循环重试。 |
| 1011 | 可能是上游异常、复核失败或能力未确认。保留已有错误信息，联系管理员检查路由。没有明确原因时不要推断为超时。 |
| 1013 `capacity_exhausted` | 并发已满。释放闲置连接，稍后退避重连。 |
| 1013 `service_maintenance` `no_healthy_instance` | 分别表示维护中或无健康实例。等待服务恢复，持续失败时联系管理员。 |

### 仅本轮失败

检查 `response.done` 的 `response.status` 是否为 failed，再查看 `response.status_details.reason`。以下已知原因在连接仍然有效时可结束本轮、等待新的输入。

| reason | 处理方法 |
| --- | --- |
| `api_asr_turn_failed` | 未完成识别，提示用户重新说话。 |
| `api_llm_turn_failed` | 本次生成失败。由用户决定是否重新提问。 |
| `api_tts_turn_failed` `native_tts_input_stream_closed` | 语音合成失败或输入提前结束。保留已经收到的文字，清理该轮播放状态。 |
| `request_context_budget_exceeded` | 缩短输入或减少上下文后再试。 |

> 连接关闭后清理旧队列、计时器和未完成的工具调用，重新鉴权、配置会话并注册函数。不要自动重放音频或可能产生副作用的调用。
