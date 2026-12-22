# 语音合成参数原型 · 待审核

[应用与 Playground 原型](console/tts-parameters-review.html?provider=qwen_audio&open=1)覆盖 TTS 模型绑定、应用默认参数和调试覆盖。[Provider 音色管理原型](console/tts-voice-library-review.html?view=models)从模型供应商进入各 TTS 模型的音色目录。[语音客户端原型](webui/tts-parameters-review.html?provider=qwen_audio)覆盖「设置 → 语音合成设置」。原型使用示例数据，展开页底「原型评审场景」可查看只读和异常状态。

## 默认值实显与本地 TTS · 已审核

- Playground 的系统提示词及会话参数、应用会话配置及工具限制直接显示当前有效值。恢复默认时清除该层覆盖并重新显示继承值。最大历史轮数的自动模式显示为「按上下文容量」，手动指定时允许输入 0。 [Playground 审核稿](console/playground-conversation-review.html)
- 应用实际使用本地合成时，「快速接入」的应用信息与「模型配置」均显示「本地 TTS」。已绑定 API TTS 时显示供应商和模型，失效的绑定保留不可用状态。 [应用审核稿](console/app-session-settings-review.html)
- 在「模型配置 → 配置语音合成」编辑发音人与语音合成提示词，随应用配置保存。在 Playground 调整这两项时，只影响下次调试连接，并遵循应用的客户端覆盖权限。 [本地 TTS 弹窗](console/app-session-settings-review.html?view=model&open=tts)

## Provider 音色管理

- 管理员从「模型供应商 → 模型目录 → 管理音色」进入对应 TTS 模型。列表显示音色名称、供应商 ID 和「预置／自定义」来源，可按名称、ID 和来源筛选。各供应商沿用 vLLM 的紧凑搜索框（桌面 320 px，窄屏自适应），不展示通用的保存供应商连接说明；保留有效的同步、权限和异常提示。
- 单条添加填写名称和 ID。批量导入可选择 UTF‑8 CSV 文件或粘贴两列，预览分别展示可导入项、重复 ID 和格式问题。同一模型下用精确的音色 ID 去重。导入确认只保存预览中的可导入项。
- 单条删除和批量删除均先展示名称和 ID。被引用的应用音色和模型默认音色沿用现有目录的引用保护，换绑后可删除。删除预置音色只从该模型的可选目录移除，按原 ID 添加时仍标记为预置。
- 试听由服务端使用该供应商模型和音色合成固定短句。同一列表一次播放一条，能停止、重播并在失败后重试。交互原型使用共用的本地示例音频。

## 交互

- 应用的「模型配置 → 语音合成」显示当前生效的 Provider、模型与来源。API 级联可选择已授权且可用的 TTS 模型，也可沿用服务默认模型。模型切换后展示新模型的音色、参数选项与默认值，保存时一并提交模型和覆盖值。原生本地级联显示部署指定的模型，应用可设置该模型支持的参数。
- 每个参数显示继承的默认值，开启开关后可修改。关闭开关或点击「恢复服务默认」清除覆盖。当前模型的音色选择同时展示预置和自定义项。
- Playground 显示当前有效值及其来源。临时覆盖在下次调试连接使用。应用关闭客户端覆盖时沿用应用配置，保留有效值供查看。
- 语音客户端显示当前部署模型、服务默认值和本次会话覆盖值。用户应用变更后，以服务端确认的值显示，后续回复生效。播放缓冲沿用现有客户端设置。
- 模型和音色支持时，直接展示「语音合成提示词」文本框，显示继承的提示词与来源。关闭覆盖后继承上一层。开启覆盖并留空时使用模型默认播报风格。提示词随合成请求发送给 TTS Stage。
- 参数按当前 Provider、模型和所选音色展示。切换部署后读取新定义及默认值。缺少可调参数定义时显示可用性状态；读取失败可重试。后端拒绝越界值和当前模型不支持的覆盖，前端保留输入并定位到相应字段。
- 连接、资源和账号音色授权沿用部署配置。应用与会话仅携带允许的语音参数，参数目录返回公开模型、音色 ID、选项、类型、单位、范围、有效默认值及来源。

## 参数展示示例

参数定义由 [Provider YAML](../../plugins/omniduplex_native/tts_providers.yaml) 提供，适配器将公共参数键转换成供应商字段。模型和音色可以缩小选项范围。继承顺序为供应商默认值、部署值、应用覆盖值、允许的会话覆盖值。显式的 `0` 是合法值时必须保留。清除覆盖代表省略该参数，取上一层有效值。

| Provider / 接口 | 基本可调项与协议默认值 | 高级能力或限制 |
| --- | --- | --- |
| 千问 Audio 3.1 Flash | 音色，按音色提供 `language_hints`；`rate` 与 `pitch` 默认 1.0，范围 0.5–2.0；`volume` 默认 50，范围 0–100 | 支持该音色时提供 `instruction`。保留增量输入时可选 Markdown 朗读预处理。 [客户端事件](https://www.alibabacloud.com/help/en/model-studio/qwen-audio-tts-client-events) · [音色与语种](https://www.alibabacloud.com/help/en/model-studio/qwen-audio-tts-voice-list) |
| Qwen3-TTS Realtime | 音色，`language_type` 默认 Auto；`speech_rate` 与 `pitch_rate` 默认 1.0，范围 0.5–2.0；`volume` 默认 50，范围 0–100 | 当前 PCM 路径按该版本的 Realtime 事件字段展示。 [客户端事件](https://www.alibabacloud.com/help/en/model-studio/qwen-tts-realtime-client-events) |
| CosyVoice | 音色和适用的语种提示；`rate`、`pitch` 默认 1.0，范围 0.5–2.0；`volume` 默认 50，范围 0–100 | 按模型和音色开放语音指令及 Markdown 预处理。SSML 单次输入限制需服从合成模式。 [客户端事件](https://www.alibabacloud.com/help/en/model-studio/cosyvoice-client-events) · [音色清单](https://www.alibabacloud.com/help/en/model-studio/cosyvoice-voice-list) |
| 豆包 V3 与声音复刻 | 音色、适用的 `explicit_language`；`speech_rate` 与 `loudness_rate` 默认 0，范围 −50 至 100，0 对应原始倍率；`post_process.pitch` 默认 0，范围 −12 至 12 半音 | 方言、指令及音量随资源版本和音色能力展示。 [V3 协议](https://www.volcengine.com/docs/6561/1329505) |
| MiniMax Turbo | 音色；`language_boost` 默认省略，可选自动增强；`speed` 默认 1.0，范围 0.5–2.0；`vol` 默认 1.0，范围大于 0 至 10；`pitch` 默认 0，范围 −12 至 12 | 仅显示对应模型支持的情绪选项。 [WebSocket API](https://platform.minimaxi.com/docs/api-reference/speech-t2a-websocket) |
| 讯飞标准版与多风格版 | 账号授权音色，合成语种对应训练语种；`speed`、`pitch`、`volume` 默认 50，范围 0–100 | 可提供英文、数字朗读方式。中文多风格选项限定多风格版。 [标准版](https://www.xfyun.cn/doc/spark/reproduction.html) · [多风格版](https://www.xfyun.cn/doc/spark/voiceclone.html) |
| 本地 Qwen3-TTS 1.7B CustomVoice | 音色默认 Vivian，合成语言默认中文，风格指令默认空 | 原生 Talker 的设置项对应当前 CustomVoice 接口。 |
| vLLM-Omni Qwen3-TTS | 已支持的音色、合成语言和语音指令，并按传输模式生成参数表 | 当前 Qwen3-TTS 流式 PCM 接口按音频 WS / HTTP 协议限制展示。 |
| OpenAI Speech | 音色，`speed` 默认 1.0，范围 0.25–4.0 | 支持指令的模型可设置 `instructions`。 [Speech API](https://platform.openai.com/docs/api-reference/audio/createSpeech) |

模型选择、音色示例和默认值用于原型演示。实施时 API TTS 路由将沿用 ASR、LLM 的应用绑定与服务端凭据解析。Head 将应用的已授权模型和音色交给 API TTS Stage，Console 与独立 WebUI 消费对应的参数定义。列表、删除、试听、应用保存和会话处理均使用服务端校验。
