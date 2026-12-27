# OmniDuplex Realtime API

<!-- 快速开始 intro -->
## 接入必读

通过 WebSocket 连接 OmniDuplex，在同一会话中发送文字或语音，流式接收回复。连接前先[设置输入模态](#input)，再选择回复方式。首次接入可先跑通[文本示例](#python)。

### 连接地址

```http WebSocket 握手
wss://console.example.com/v1/realtime?model=cascade
Authorization: Bearer <APP_API_KEY>
```

在服务端使用应用密钥。在 Playground 调试可用应用时，无需填写密钥。[查看鉴权说明 →](#auth)

### 输入模态　[配置输入、输出与打断策略 →](#input)

通过 `session.modalities` 选择输出。应用密钥客户端可在首次 `session.update` 中设置 [input_modalities](#input) 和[语义打断](#interrupt)。两项均受应用的「允许客户端覆盖」控制。

[[flow]]

### 选择接入方式

| 目标 | 建议阅读 |
| --- | --- |
| 得到第一条回复 | [运行 Python 示例](#python)，再对照[服务端事件](#server)检查终态。 |
| 实现双工语音 | 先配置[音频与轮次](#audio)，再实现[打断策略](#interrupt)和[播放回执](#ack)。 |
| 连接业务工具 | 了解[客户端 Function 与云端 MCP](#tools)的执行位置和续答规则。 |

<!-- 快速开始 auth -->
## 连接与鉴权

在「应用 → 快速接入」确认接入地址和推理模式。使用受信任的 WSS 地址传输密钥。由应用所有者在「API 密钥」创建并妥善保存密钥，完整值只显示一次。用服务端 WebSocket 客户端发起握手。

```http WebSocket 握手
wss://console.example.com/v1/realtime?model=cascade
Authorization: Bearer <APP_API_KEY>
X-OmniDuplex-User-Id: demo_42
```

| 字段 | 网关规则 |
| --- | --- |
| `model` 查询参数 · 可选 | 仅允许传一次。省略时从密钥绑定的应用解析。显式指定时须和应用一致。本文使用全级联应用，示例值为 `cascade`。不接受其他查询参数。 |
| `Authorization` 请求头 · 密钥接入必填 | 仅一个 Bearer 头。使用应用密钥，不传供应商凭据。密钥握手不可携带 Origin。请勿在浏览器代码、URL 或日志中写入密钥。 |
| `X-OmniDuplex-User-Id` 请求头 · 可选 | 仅限密钥接入，最多一个。取值匹配 `[A-Za-z0-9_.:-]{1,128}`。使用不含个人资料的稳定标识。省略或填 `defaultUser` 时，计入该应用的同一个默认用户组。该字段只用于统计，不能授予权限。 |

### 控制台在线调试

Playground 使用登录态、同源 Cookie 和一次性短期票据。重连时重新申请票据。第三方服务接入使用上面的密钥方式。

### 握手之后

使用 JSON 文本帧，每帧一个对象，顶层 `type` 为事件名。连接后先发 [session.update](#session)，等候配置确认。若握手直接被拒绝，先检查应用状态、密钥和请求头。[查看排查步骤](#errors)

<!-- 快速开始 input -->
## 输入模态与打断

首次发送 `session.update` 时，用 `input_modalities` 声明输入，用 `modalities` 选择回复通道，用 `overlap_policy` 指定用户插话时的处理方式。

[[config]]

### 输入模态与权限

| 选择 | 客户端行为 |
| --- | --- |
| 仅文本输入 `["text"]` | 用 `conversation.item.create` 提交 `input_text`。不开启麦克风，关闭自动判停。网关拒绝追加或提交音频。可以请求语音回复。 |
| 语音＋文本输入 `["text","audio"]` | 用 `input_audio_buffer.append` 发送音频，也可单独发送文字。仅需说话时可以只发音频。显式选择这两种输入模态时不附带视频帧。[查看格式与轮次](#audio) |
| 允许客户端覆盖 | 本次连接可选输入模态及[打断策略](#interrupt)。仅文本输入时不启用语音打断。语音输入、仅文本输出时不请求语义打断。若应用默认启用语义打断，请显式选择立即打断或播放期间聆听。 |
| 禁止客户端覆盖 | 省略输入模态和语义打断请求。即使客户端构造请求，网关也会拒绝这两项显式覆盖。权限在应用中配置，不能通过会话自行开启。 |
| 旧客户端 | 不指定输入模态和语义打断时保留现有行为。纯文本沿用 `turn_detection: null` 和 `modalities: ["text"]`。语义打断可继承应用设置。 |

更改输入模态或启停语义打断请重新连接。Playground 的输入模式在「开始通话」旁设置，内部协商字段不对应用密钥客户端开放。

<!-- 快速开始 python -->
## Python 文本示例

准备一个允许仅文本输出、未启用工具的测试应用。使用 Python 3.11+，在可信服务端安装依赖。确认脚本中的地址属于你的服务，通过进程环境提供 `OMNIDUPLEX_API_KEY`。这是示例脚本读取的变量。

```sh Shell
python -m pip install websockets==15.0.1
```

保存为 `hello.py`，执行 `python hello.py`。下面的客户端一次只发一条消息，只在收到成功终态且有文本时输出回复。

```python Python · hello.py
import json
import os
import time
import uuid
from websockets.sync.client import connect

url = "wss://console.example.com/v1/realtime?model=cascade"
if url.startswith("wss://console.example.com/"):
    raise ValueError("请先替换为可信的应用接入地址")
key = os.environ["OMNIDUPLEX_API_KEY"]
headers = {"Authorization": "Bearer " + key}

with connect(url, additional_headers=headers, open_timeout=10) as ws:
    def send(kind, **fields):
        ws.send(json.dumps({"type": kind, **fields}))

    send("session.update", session={
        "modalities": ["text"], "turn_detection": None,
        "extra_body": {"auto_response": False}
    })
    deadline = time.monotonic() + 60
    sent = False
    parts = []
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("等待回复超时")
        event = json.loads(ws.recv(timeout=remaining))
        kind = event["type"]
        if kind == "error":
            raise RuntimeError("请检查连接和应用配置")
        if kind == "session.updated" and not sent:
            send("conversation.item.create", item={
                "id": "item_" + uuid.uuid4().hex,
                "type": "message", "role": "user",
                "content": [{"type": "input_text", "text": "你好"}]
            })
            send("response.create")
            sent = True
        elif sent and kind in ("response.output_text.delta",
                               "response.text.delta"):
            parts.append(event["delta"])
        elif sent and kind == "response.done":
            status = event["response"]["status"]
            if status != "completed" or not "".join(parts):
                raise RuntimeError("没有完整的文本回复")
            print("".join(parts))
            break
```

预期终端打印一条回复，随后关闭连接。60 秒是此示例的本地等待上限。若只收到音频，检查应用是否锁定输出。若会话失败，请查看[错误与重连](#errors)。

<!-- 协议参考 session -->
## session.update

客户端 → 服务端。按[输入模态和输出模态](#input)准备首帧，连接后首先发送此事件。收到 `session.updated` 后再投递输入。单独收到 `session.created` 时继续等待。下例适用于允许覆盖的应用。若应用禁止覆盖，请按[首帧示例](#input)继承配置。

```json JSON · 仅文本会话
{
  "type": "session.update",
  "session": {
    "input_modalities": ["text"],
    "modalities": ["text"],
    "turn_detection": null,
    "extra_body": {"auto_response": false}
  }
}
```

### 常用字段

顶层 `type` 和 `session` 必填，可带 `event_id` 标记请求。下表以 session 为根。字段省略时由应用或服务决定，已锁定的设置不能由客户端覆盖。

| 字段与类型 | 用法和适用条件 |
| --- | --- |
| `model` · string | 可省略，传入时应与应用绑定的公开模式一致。 |
| `input_modalities` string[] · 可选 | 首次配置时指定[输入模态](#input)。可选 ["text"] 或 ["text","audio"]。省略保留旧行为。仅应用允许覆盖时可指定，拒绝空数组、重复值、未知模态和单独的 ["audio"]。 |
| `overlap_policy` string · 可选 | [打断策略](#interrupt)。可选 `barge_in_on_speech`、`listen_only` 或 `semantic_interrupt`。语义打断仅可在允许覆盖且支持该能力的语音会话中首次配置。省略时沿用应用策略，纯文本输入不触发语音打断。 |
| `modalities` · string[] | 输出模态。文本用 ["text"]，语音和文本用 ["text","audio"]。仅切换输出不会关闭麦克风。 |
| `turn_detection` · object 或 null | 服务端轮次判停。显式声明仅文本输入时可省略或传 null。语音应用可继承已设置的轮次策略。[查看语音配置](#audio) |
| `instructions` · string | 会话提示词。沿用应用配置时省略。 |
| `temperature` · number `max_tokens` · integer | 采样温度与生成 Token 上限。以应用绑定模型的参数声明和覆盖权限为准。 |
| `extra_body` · object | 文本示例将 `auto_response` 设为 false，通过 `response.create` 主动请求回复。不能任意透传供应商参数。 |
| `playback_commit_policy` · string | 语音播放确认策略。语义打断要求 `ack_only`，按实际已播进度[发送回执](#ack)。纯文本回复无需回执。 |
| `tools` · array | 首次配置注册本连接的 [Function](#tools)。未注册时省略。 |

> 应用的模型和配置版本在鉴权时确定。修改应用设置后请新建连接。更新单个参数前先检查路由支持情况，避免把某个模式的扩展字段发给另一个模式。

<!-- 协议参考 client -->
## 客户端事件

每次发送一个 JSON 文本帧。以下按任务列出网关识别的上行事件。具体能力还要由所选推理服务支持。

### 发送一条文字消息

完成[会话配置](#session)后，给每条消息分配新的 item.id。手动回复模式下依次发送以下两帧。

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
| `response.created` `response.output_text.delta` `response.text.delta` | 开始回复，按到达顺序拼接文本 delta。兼容不同事件名，避免把完整终稿再拼一次。 |
| `response.output_audio.delta` `response.audio.delta` | 解码 Base64 音频并排队。音频字幕事件 `response.audio_transcript.delta` 或 `response.output_audio_transcript.delta` 应独立处理。 |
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

本例选择[语音＋文本输入](#input)，沿用应用的语音判停策略，适用于允许覆盖、已配置自动判停和自动回复、允许语音输出的全级联应用。先协商 PCM16，收到 `session.updated` 后按真实采集节奏送音频。

```json JSON · 语音会话
{
  "type": "session.update",
  "session": {
    "input_modalities": ["text", "audio"],
    "modalities": ["text", "audio"],
    "input_audio_format": "pcm16",
    "output_audio_format": "pcm16",
    "sample_rate_hz": 16000,
    "audio": {
      "input": {"sample_rate_hz": 16000},
      "output": {"sample_rate_hz": 24000}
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

<!-- 实时语音 interrupt -->
## 打断策略

用户在 AI 播放期间说话时，`overlap_policy` 决定是否停止当前回复。`turn_detection` 负责判停，`playback_commit_policy` 负责记录实际播放进度。

| 策略 | 用户插话时的行为 |
| --- | --- |
| 立即打断 `barge_in_on_speech` | 满足连续发声条件后中止原回复。使用服务端 VAD 时将 `interrupt_response` 设为 true。 |
| 播放期间聆听 `listen_only` | 保留当前播放并接收新输入。使用服务端 VAD 时将 `interrupt_response` 设为 false。 |
| 语义打断 `semantic_interrupt` | 由服务端判断插话是否需要打断。客户端可以临时降音。确认取消时停止播放，确认恢复时恢复音量。 |

### 主动请求语义打断

全级联语音会话需允许客户端覆盖、开启语音输入和输出，并由推理服务确认判定能力。以下示例继承应用的判停设置。使用普通或语义 VAD 均可，语义 VAD 本身不会开启语义打断。

```json JSON · 首次发送
{
  "type": "session.update",
  "session": {
    "input_modalities": ["text", "audio"],
    "modalities": ["text", "audio"],
    "overlap_policy": "semantic_interrupt",
    "playback_commit_policy": "ack_only",
    "input_audio_format": "pcm16",
    "output_audio_format": "pcm16",
    "sample_rate_hz": 16000
  }
}
```

如果显式配置判停，需使用 `server_vad` 或 `semantic_vad`，并保持 `create_response: true` 和 `interrupt_response: false`。不要把内部语义开关放入 extra_body。

### 先确认，再发送音频

```json JSON · 服务端确认关键字段
{
  "type": "session.updated",
  "session": {
    "input_modalities": ["text", "audio"],
    "modalities": ["text", "audio"],
    "overlap_policy": "semantic_interrupt",
    "omniduplex_semantic_interrupt": true
  }
}
```

核对输入模态和回复通道。只有 `session.omniduplex_semantic_interrupt` 为 true 才能按语义打断送音频。仅收到 session.created、能力未确认或连接关闭时停止发送。检查应用权限和实例版本，不要自动换成其他策略。

### 判定期间如何播放

听到用户发声时可降低当前回复的音量，继续按[实际播放进度回执](#ack)。收到同一输入和回复的 `overlap.decision`，且 reason 为 `semantic_interrupt_restore` 时恢复音量。收到 `output_audio_buffer.cleared` 或取消终态时停播，丢弃迟到的音频分片。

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
| `played_ms` · integer | 当前回复实际播放到的位置，单位毫秒。先播放 200 ms，再播放 120 ms，第二次应报 320。 |
| `committed_ms` · integer | 允许服务端计入历史的累计进度。按已播放的位置递增提交，不超过 played_ms。通常两者填同一数值。 |

### 什么时候发送

在播放器确认分片已播放后发送。即使已收到生成终态，仍需确认剩余的实际播放。主动停止播放时只保留确实已播的进度，丢弃被取消分片的迟到回调。纯文本回复不发送播放回执。

<!-- 应用扩展 tools -->
## Function 与 MCP

应用密钥客户端只能注册 Function。MCP 服务只能在 Console 注册和启用，并在应用中授权，由平台执行。客户端不能注册 MCP、提交服务地址或凭据，也不能代交云端调用结果。

### 注册客户端函数

把 tools 合并进首次 [session.update](#session)。重连后重新注册。声明仅在当前连接内有效。

```json JSON · 声明函数
{
  "type": "session.update",
  "session": {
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

### 由谁发起续答

仅客户端工具的手动续答流程中，等待本次生成完成、相关结果全部回传，再发一次 `response.create`。云端或混合调用由网关协调续答。收到 `console_mcp_pending: true` 时继续等待，不要代交云端结果或重复触发。

> 客户端函数不要与 Console 已授权的工具重名。合并时名称须匹配 `[A-Za-z0-9_-]{1,64}`，总数最多 32 个。更改工具集后请重连。切勿在 tools 中提交 MCP 地址或凭据。

<!-- 应用扩展 modes -->
## 模型与输出切换

接入地址使用应用的公开模式名。实际的 ASR、LLM、TTS 选择由应用绑定决定，不在 URL 指定供应商模型。

| 应用模式 | 接入范围 |
| --- | --- |
| 全级联 · `cascade` | 文字与语音。可绑定本地或受管服务。语义 VAD、语义打断等能力依赖实际路由和服务确认。 |
| 端到端 · `minicpm-o` | 当前控制台网关未开放此模式的 Realtime 接入，不生成该模式的连接示例。 |

### 切换回复通道

首次连接通过 `session.modalities` 选择输出。[查看输入模态的独立设置](#input)。允许覆盖、服务明确支持会话更新时，检查最新 `session.updated` 中的实际结果。不能确认时请按目标配置重建连接。启用了语义打断的密钥语音会话需要音频输出。

Playground 在支持并确认切换的全级联连接中可以切换文字和语音＋文字输出，确认后从下一条回复生效。历史音频仍可能在播放。Playground 专用控制消息不属于应用密钥协议。

### 参数覆盖

未传的参数先继承应用设置，再沿用服务默认。应用锁定的参数不能覆盖。受管 LLM 不接受 `extra_body.top_k`、`min_p` 和 `repetition_penalty`。其它采样项与 `tts_parameters` 需按所选模型声明、范围和适用条件填写。

<!-- 排查问题 errors -->
## 错误与重连

先区分握手拒绝、会话关闭和单轮失败。保留脱敏时间、事件类型、回复 ID 和明确返回的错误码。请勿记录授权头、原始音频、对话内容或工具参数。

### 首次配置未生效

先检查应用是否允许客户端覆盖。关闭时请省略输入模态和语义打断参数。检查输入数组、打断策略和播放确认是否冲突。仅文本输入不能发音频或请求语义打断。不要反复重发被拒绝的配置。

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
