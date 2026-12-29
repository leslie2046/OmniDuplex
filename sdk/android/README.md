# OmniDuplex Android SDK（Java）

> 当前 Android AAR 固定使用全级联 `cascade`。Console MiniCPM-o 端到端路由可通过 [OD-v2 WebSocket 协议](../../docs/REALTIME_WIRE.md#端到端语音) 独立访问，不代表本 AAR 已实现端到端音频设备适配。

Android library，面向机器人及普通 Android App，**Java 8 源码，minSdk 21（Android 5.0）**。
接入现行唯一 OD-v2 公共 Gateway，不访问 Native Head 或任何 Provider 私有接口。
此处仅描述 SDK 接口；WebSocket 字段和模型能力以 [Realtime API 正文](../../console/src/realtime-api.md)、
[公共协议](../../docs/REALTIME_WIRE.md) 为准。

## 构建及集成

JDK 17、Android SDK Platform 35、Build Tools 35.0.0；Gradle Wrapper 8.9、AGP 8.7.3、
OkHttp 4.12.0。compileSdk 是构建使用的 API，不是设备最低版本。SDK 实现全部使用 Java，
依赖的 OkHttp/Okio 及其 Kotlin runtime 不要求业务应用使用 Kotlin 源码。使用 Android
Gradle Plugin 的 Java 8 desugaring，不调用 Android 5.0 缺失的 Java 8 标准库 API。

```sh
cd sdk/android
./gradlew :realtime:testDebugUnitTest :realtime:assembleRelease :realtime:lintRelease
```

产物：`realtime/build/outputs/aar/realtime-release.aar`。仓库 CI 会构建 release AAR，
上传为 Actions artifact `omniduplex-android-aar`。源码/产物随仓库 commit 可追溯；
当前不发布外部 Maven 仓库，也不宣称跨未来协议的二进制兼容。

复制 AAR 到宿主工程的 `app/libs/omniduplex-realtime.aar`。Gradle 依赖：

```groovy
dependencies {
    implementation files('libs/omniduplex-realtime.aar')
    implementation 'com.squareup.okhttp3:okhttp:4.12.0'
}
android {
    compileOptions {
        sourceCompatibility JavaVersion.VERSION_1_8
        targetCompatibility JavaVersion.VERSION_1_8
    }
}
```

AAR **不内嵌第三方依赖**。宿主需从正常 Gradle 仓库解析 OkHttp 及其传递依赖；
不要只复制 AAR 后删除网络依赖。源码集成也可将 `realtime` Android library
作为宿主 Gradle module，`implementation project(':realtime')` 将自动解析依赖。
宿主负责兼容的 Android Gradle Plugin、targetSdk、R8、签名、设备系统配置。Manifest
声明 INTERNET 和 RECORD_AUDIO；Android 6.0+ 启动麦克风前由宿主申请运行时授权，
Android 5.0/5.1 为安装时授权。文本模式无需录音权限。

## Java 快速开始（语音 + 文本）

请由受信任的宿主安全提供当前应用 Key、网关 WSS 地址和不含个人资料的设备/用户标识。
不要把长期应用 Key 硬编码进 APK、URL、日志、SharedPreferences 或分享给不受信任的终端。
当前公共接口使用应用 Key，不提供 SDK 自行签发/刷新应用凭据的能力；不受信任的移动端
应使用业务方控制的凭据供应/隔离方案，不能把客户端中可提取的长期应用 Key 当作保密边界。

下面是非 UI 的可嵌入 Java 示例：[VoiceExample.java](examples/cc/omniduplex/example/VoiceExample.java)
（作为 JVM 测试源码实际编译，未打包进 SDK AAR）。先由宿主获得音频焦点与录音权限；
`connect()` 是异步的，仅发起连接，不代表 READY。示例只在真实 `onState(READY)`
且 `canSendAudio()` 为 true 时开始麦克风。回调不是 UI 线程，界面变更请切至主线程。

```java
// 复制 VoiceExample.java 到宿主工程，或者使用它展示的 SDK 接入方式。
import cc.omniduplex.example.VoiceExample;

// context 为宿主 Android Context；key 由可信业务逻辑即时提供，不硬编码。
// 此时宿主已通过用户操作获得录音权限与音频焦点。
VoiceExample voice = new VoiceExample(context, "wss://your-gateway.example.com");
boolean accepted = voice.connect(key, "robot_001");
// accepted 仅表示本地发起连接，VoiceExample 在 READY 回调内启动麦克风。
```

连接就绪时，宿主可以调用：

```java
String itemId = voice.sendText("你好");
// 另一次用户操作，等待普通回复生成及播放确认完成后再发起播报。
// String speechId = voice.speak("欢迎使用 OmniDuplex。");
```

生命周期结束与上面连接代码分开，由宿主事件触发：

```java
// 用户挂断：
voice.disconnect();
// Activity/Service 销毁或不再使用 SDK 实例：
voice.close();
```

在自己实现监听器时，必须将麦克风启动放入 READY 回调，而不是紧跟 connect()
调用。断开/销毁后释放音频焦点。

显式 input/overlap 需应用允许客户端覆盖。如果应用锁定配置，省略这两项，
沿用应用设置；SDK 仍核对协商格式/实际能力。语义打断未确认不回退为立即打断。语义模式下普通完整文字只经最终 RJ。`overlap.decision` 的 `text_listen` / `text_cancelled` 仅在输入 ID 匹配时结束文字等待，宿主可通过 `onEvent` 展示该状态；不自动重发，也不把旧事件关联到新请求。
纯文本选 `Input.TEXT` + `Output.TEXT`，不启动麦克风。Java SDK 的 `SessionOptions` 对 `Input.TEXT` 要求省略 overlap，继承应用文字打断策略；公共 JSON 协议支持的客户端覆盖范围见[文字打断](../../docs/REALTIME_WIRE.md#文字打断)。文本输入也可选
`Output.AUDIO` 进行普通回复或文字播报。仅一个输出模态；语音输出自带独立转写，
不假装成两个输出模态。

宿主负责音频焦点、蓝牙/扬声器/听筒路由和前后台策略。Android 5.0 可使用
`AudioManager.requestAudioFocus(..., STREAM_VOICE_CALL, AUDIOFOCUS_GAIN_TRANSIENT)`
和 `abandonAudioFocus`；设备/targetSdk 的更新行为由宿主适配。失去焦点、记录权限撤销、
Activity/Service 停止时应停止麦克风，必要时 disconnect/close。SDK 不启动后台录音、
前台服务或更改系统媒体模式。AEC/NS/AGC 仅使用 Android 报告支持的硬件效果，
不承诺所有设备都启用或有相同音质/延迟。

## Java 快速开始（仅文本）

无需播放器或录音：

```java
RealtimeClient text = new RealtimeClient("wss://your-gateway.example.com",
    new RealtimeClient.Listener() {
        @Override public void onText(String response, String item, String value,
                                     boolean audioTranscript, boolean last) {
            // 业务自行维护相同 response/item 的草稿/最终文字。
        }
    }, null);
text.connect(key, "device_001", new RealtimeClient.SessionOptions.Builder()
    .input(RealtimeClient.Input.TEXT).output(RealtimeClient.Output.TEXT).build());
// connect() 是异步的，立即返回并不表示 READY。
```

仅在收到 `onState(RealtimeClient.State.READY)` 后，才从后续宿主事件或 READY
回调调用 `text.sendText("你好")`。退出时另行调用 `text.disconnect()`，不再使用
实例时调用 `text.close()`。

## 会话及接口

Java 包：`cc.omniduplex.realtime`。每个 `RealtimeClient` / `AndroidRealtimeSession`
独立拥有一个 WebSocket、状态、输入时钟、工具调用与播放队列。并发会话用多个实例。
所有返回 `boolean` 的操作只表示本地接受发送/排队，`false` 或 `null` 表示当前
不可执行，不自动重试。仅服务端确认、关联事件及终态表示实际成功。

| 接口 | 语义、边界 |
| --- | --- |
| `RealtimeClient(endpoint, listener, player)` | HTTPS 对应受信任 WSS 完整地址或根地址，不允许 URL 凭据/查询参数或重定向。可选高级构造接受 performance/mcp/reasoning 订阅，默认关闭；非 TLS 仅显式 loopback 测试。 |
| `connect(key,userId,SessionOptions)` | 构造 OD-v2 鉴权握手，不持久化 Key；等待 session.created + session.updated 一致确认，15 秒本地等待上限。无自动重连。 |
| `getState()`、`canSendAudio()` | IDLE / CONNECTING / CONFIGURING / READY / CLOSING / CLOSED；仅 READY 且 PCM/输入能力确认可发音频。 |
| `sendText(text)` / `sendText(text,false)` | 用户消息，返回新 item ID。默认等同 item.added 后发 response.create；false 只写入。串行文本回复，已有输出或工具续答时不插入。 |
| `requestResponse()` | 手动请求生成，只在当前无待处理输出时。不要在服务端自动回复/工具续答时重复请求。 |
| `sendAudio(byte[])` | 恰好 640 字节、16 kHz mono PCM16LE 20ms，输入时钟随成功发送递增；非 WAV 或 ULAW。不得在队列失败后补发旧帧。 |
| `commitAudio()` / `clearInput()` | 明确启用并确认 manualVoiceTurns 才手动 commit；自然 VAD 不重复提交。手动 commit 后根据服务端 committed 和自动回复设置调用 requestResponse。 |
| `updateOutput(Output)` | 发送 session.update 并等待 readback，不在本地伪切换；10 秒未确认关闭。输入/语义策略需要重连。正常语音回复的旧音频仍按原 response 隔离回执。 |
| `interrupt(responseId)` / `cancelResponse(responseId)` | 本地先停止对应音源、丢弃迟到帧，再发定向 output_audio_buffer.clear / response.cancel。 |
| `acknowledgePlayback(PlaybackProgress)` | 按实际累计 PCM 样本游标换算毫秒（向下取整，跨分片保留余量），不能超过已接收 PCM 或回退，按 item_id 关联。内置播放器自动调用。外接 PcmPlayback 使用收到的**不透明播放令牌**原样回传，SDK 转回服务器 response_id；禁止跨会话缓存令牌。无 player 时 onAudio 返回真实服务器 response/item ID，宿主手动确认。 |
| `beginSpeech(Busy)` / `appendSpeech(id,text)` / `commitSpeech(id)` | 同一请求按序追加并等待每片确认，一次 commit。返回 request_id，最多 64 片、2048 Unicode 码点，每片 512；默认 Busy.REJECT。 |
| `speak(text[,Busy])` | 整段文字播报便捷封装，仍走独立播报协议，不创建用户消息、不发 response.create、不进 LLM。 |
| `cancelSpeech(requestId)` | 撤销缓冲或合成，已分配 response 时定向清空播放；不自动重发。 |
| `completeFunction(callId,output)` | 已登记且本连接有效的调用，一次性回传字符串结果；先由宿主验证参数和权限。 |
| `continueAfterFunctions(responseId)` | 仅在所有该批函数结果的 item.added、旧 response.done 成功、无播放余量且服务未自行续答时显式请求续答。 |
| `disconnect()` | session.close，最长等待 5 秒，释放 socket 和会话状态；可显式重新 connect，必须重新鉴权并登记函数。 |
| `close()` | 永久释放客户端、播放器、计时器、回调及网络资源，不能再 connect。 |
| `AndroidRealtimeSession` | Context + 上述 client + AudioRecord/AudioTrack 便捷组合。startMicrophone 仅 READY 并取得权限；setMuted(true) 用零样本替代麦克风输入以保持时钟；stopMicrophone 释放采集。disconnect/close 首先停采集。 |

`SessionOptions.Builder` 默认 output=AUDIO、input/overlap 未指定（继承应用）、
manualVoiceTurns=false、duckVolume=0.25、无自定义参数/函数。instructions、
maxOutputTokens (>0)、temperature 仅在应用允许时覆写，实际服务和模型限制优先。
SDK 不暴露 provider 凭据、内部配置及 Playground 专用控制事件。

## 文字播报

在确认语音会话 `session.omniduplex_speech` 为 buffered 或 incremental 后：

```java
String notice = voice.client().speak("您好，欢迎使用 OmniDuplex。");
String stream = voice.client().beginSpeech(RealtimeClient.Busy.WAIT);
// 同时仅一条播报任务；notice 完全结束后再开始另一条。
if (stream != null) {
    voice.client().appendSpeech(stream, "请注意。");
    voice.client().appendSpeech(stream, "会议即将开始。");
    voice.client().commitSpeech(stream);
}
```

实际事件为 speech_text_buffer.append / commit / clear，按 request_id+seq。
busy=WAIT 依服务有界排队，不能抢占正常回复。onSpeech 的 buffering/queued/synthesizing
是服务端状态；awaiting_playback 表示生成结束但未确认播放；played 只有生成成功且
真实累计回执得到服务端确认才产生。失败不自动重播。服务端时限和模型更严限制优先，
本地首片未提交 30 秒、提交后 90 秒保护，确定性终态无法确认时关闭连接避免把旧任务
误作新任务。播放已听感、设备音质不是 SDK 单独可证明的指标。

## Function 与诊断

```java
// 参数 schema 仅为声明。宿主必须重新校验并实现业务权限、超时和副作用保护。
RealtimeClient.FunctionSpec volume = new RealtimeClient.FunctionSpec(
    "read_volume", "读取音量", new org.json.JSONObject().put("type", "object"));
// 注册到 SessionOptions.Builder.function(volume)
// Listener.onFunction(callId, responseId, name, args) 中：校验后调用 completeFunction。
// 待 function_call_output 的 item.added 和旧 response.done 均到达，若协议要求手动续答：
// client.continueAfterFunctions(responseId);
```

服务端 MCP 按应用授权运行；SDK 可选 diagnostics=mcp 获取观测事件，但不执行服务端 MCP，
也不重复创建服务器续答。客户端 Function 最多 32 个待处理调用，每次调用去重、有界
15 秒响应保护。取消、提交新语音轮次或断开时废弃旧结果，不能撤销已由业务执行的
外部副作用。使用可信 schema、最小权限、人工批准等业务保障；SDK 不执行任意代码。

可选 `diagnostics=reasoning` 仅用于本连接授权 API LLM 所实际公开的用户可见思考摘要。
构造 `RealtimeClient` 或 `AndroidRealtimeSession` 时将 `"reasoning"` 加入 diagnostics 集合，
否则默认关闭。`Listener.onReasoningDelta(responseId, segmentId, delta)` 追加摘要增量；
`Listener.onReasoningDone(responseId, segmentId, status, durationMs)` 结束已观察分段，时长可能为 null。
按 responseId 和 segmentId 分组展示、取消/断线后结束，不混入 onText、PCM、普通历史、日志或通用 onEvent。
没有摘要事件不代表思考禁用；供应商可能没有用户可见公开摘要。该订阅不改变模型设置或工具权限。

Gateway 的音频和音频字幕 delta 不再包含重复 Native stage_metrics / omniduplex_request_trace；宿主需要阶段性能使用可选 performance 订阅及终态摘要，输入关联、播放进度、ACK 不变。无关联的静音/播放期间聆听判定只在状态变化时通知；不要把它们当作语音帧时钟。

Listener.onEvent 提供当前协议 JSON 事件（避免重复复制音频，音频 delta 去掉 payload；
用 onAudio 获取自定义播放器 PCM），包括 VAD、语义判定、Function/MCP、生命周期、
错误、可选 Performance；用户可见摘要仅由独立 reasoning 回调提供。不要将原始事件直接写日志，其中可能含实际对话/工具数据。
onError 给出稳定错误码，不返回握手响应体、异常原文或认证头。已知单轮 provider 错误
可以恢复下一轮；握手拒绝、非法配置、能力缺失、发送或回调积压、异常断开均结束当前
会话。调用者决定是否退避重连；不会重放任何输入或工具。每连接最多 4096 跟踪 ID，
发送缓存、PCM 缓冲及回调队列有限；长会话接近上限应主动重建。

## 验证及兼容边界

- Gradle 单元测试使用真实 localhost MockWebServer WebSocket，模拟 OD-v2 服务端
  确认与事件顺序，不消费模型或 Provider 服务。覆盖鉴权、确认前禁发、文本/语音
  生命周期、ASR 修订、PCM 格式/时钟、生成/播放回执区别、跨会话旧游标、文字播报、
  取消/恢复、输出切换、Function 续答、错误/关闭；播放游标专项独立测试。
- assembleRelease 生成标准 AAR，lintRelease 核对 API 21 兼容边界。
- 尚需真实 Android 5.0/5.1 与较新设备联调：TLS 证书/密码套件、录音/播放硬件、
  AEC/音频焦点/路由、前后台、低速网络、物理听感、并发及本地/API Provider 组合。
  只有实际 service capability 确认的路由可用，不宣称完整 OpenAI Realtime 兼容。
- 本 SDK 包含编译验证的非 UI Java 消费者示例；如果需要独立 Demo App 的交互界面，应先按仓库视觉原型审批
  规则设计审核。上面的非 UI Java 示例可直接用于现有 Android 应用。

播放回执的 played_ms/committed_ms 均为实际累计 PCM 帧换算的整毫秒向下取整（单响应固定采样率）；自定义播放器不得四舍五入或按包分别取整，亦不得将排队时长当作已播放。
