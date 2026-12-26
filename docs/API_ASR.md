# 托管 API ASR

全级联的 API ASR Worker 与 Head 使用受控的内部通信通道，凭据由 Console 按已授权的应用模型与连接版本解析，Head 和终端只使用签名路由，不能注入供应商地址、凭据或模型参数。

| 供应商 / 模型 | 传输与模式 | 应用模型参数 |
| --- | --- | --- |
| 硅基流动、vLLM、Xinference 已有 ASR | HTTP multipart，Head 判停后发送完整音频 | 按实际 YAML、现有支持范围，不虚构字段 |
| 火山引擎 / `seed-asr-realtime-2.0` | WebSocket JSON，真正双向流式；模型标签 `STREAM-ASR` | 识别档位、文本规范化、标点、语义顺滑、首字加速、中文输出变体 |

独立实验 [Realtime ASR](../REALTIME_ASR.md) 属于本地实验，不由这个模型启用；既有应用不迁移或默认切换 ASR。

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
6. 空闲从最终边界已确认、任务结束并入池时起计，仅闲置 30 秒后主动关闭；活跃上传、等待最终结果均不计空闲。空闲期独占接收器监控 provider 远端关闭或迟到事件，任何异常均退池。连接总龄本地软上限 300 秒（仅轮间轮换），每轮仍 120 秒硬截止，池最大闲置数量为 Worker 并发上限。30／300 秒均为本地保守策略而非供应商承诺；无保活音频、不默认预连接、不自动重放或付费重试；HTTP ASR 及旧 route-only 私有客户端仍逐轮运行。空转写不请求 Judge/LLM，语义打断预检复用同一个已接受转写。

## 对外 Realtime 事件（全级联流式 ASR）

既有最终 `conversation.item.input_audio_transcription.completed` 不变。新事件为临时整轮文本快照，不能作为增量追加，更不能触发新回复。旧客户端可忽略它。

```json
{"type":"conversation.item.input_audio_transcription.partial","item_id":"item_x","content_index":0,"partial_transcript":"帮我看看天气","revision":2,"discarded":false}
```

同一 item 的 revision 单调递增；客户端替换该 item 的临时气泡。收到 `discarded:true`、输入被取消或连接结束时丢弃未完成的临时文本。收到标准 completed 后，以最终文本覆盖；忽略已结束项的迟到 partial。Gateway 仅在已确认的该模型会话转发该临时事件，不记入历史、工具调用或 TTFT/TTFA。TTFT/TTFA 口径仍是 Gateway 接收有效最终转写至第一个有效回复文本／音频。

## 升级与验证

使用已启用 API ASR 的全级联部署，首次接入需兼容的 Native Head/API ASR Worker 和 Console API/Gateway/Web。若已经部署流式 ASR，仅本次复用优化需升级 Native API ASR Worker、再升级 Native Head（新 Worker 兼容旧 Head 的逐轮调用，旧 Worker 不接收新 Head 的私有 scope），无需更换 Console 或数据库。无新增环境变量或数据库迁移。现有服务级 `OMNI_ASR_API_ENABLED` 及内部 Resolver 配置继续使用。实际可用性取决于供应商账号开通、计费、网络及模型能力响应。官方 [错误码文档](https://docs.volcengine.com/docs/doubao-voice/error-query-new?lang=zh) 列出累计解码音频 8 小时上限；本项目每轮 provider 任务设置更短的本地 120 秒硬截止，并受 Head 的已接纳音频与 Worker 容量约束。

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
