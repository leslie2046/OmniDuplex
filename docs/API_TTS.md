# 原生 API TTS Stage

`cascade` 同时启动本地 Talker、Code2Wav 和独立 CPU 容器 `tts-api`。绑定 API TTS 模型的应用走 API TTS，沿用服务默认模型的应用走本地 Talker 和 Code2Wav。两条链路复用同一套 ASR、Response Judge 和 LLM Stage。

在 API 路径上，Head 按响应 ID 把 LLM 的可朗读文本增量经私有 Unix Socket 送给 Worker，同时收取 24 kHz 单声道 PCM16。纯文本响应、Judge 拒绝和只有工具调用的响应跳过合成。工具续推产生新的合成请求。Realtime 事件、Smart Turn、重叠策略和播放取消沿用原生会话。

## 配置与运行

先按 [托管级联](API_LLM.md#console-托管-api-llm-模型待验证)配置动态 Head 和路由签名。单 Head 共享部署时，Console 的 `OD_CASCADE_UPSTREAM` 和 `OD_CASCADE_MANAGED_UPSTREAM` 指向同一个级联 Head 地址。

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

可用字段、数值范围、单位、语言选项和默认值由 Provider 与模型共同决定。应用未设置的参数继承 YAML 默认值。供应商可按音色、授权和资源版本进一步限制可用语言及风格。 [参数目录](../plugins/omniduplex_native/tts_providers.yaml)

语音合成提示词使用 `instructions` 字段，可描述播报的语气、情绪和风格。千问 Audio 和适用的 CosyVoice 模型使用 `instruction`，豆包 TTS 2.0 使用 `context_texts`，OpenAI 及 vLLM-Omni 使用 `instructions`。留空使用模型默认风格。

## Console 托管模型

迁移 `0040` 由主分支统一全级联，`0041` 增加应用 TTS 绑定及 `provider_voices`。曾运行旧草稿迁移的库可能显示 `0040`，但仍保留原来的两种级联标识。升级前核对 `apps_model_check`、`apps.tts_model_id`、`apps.tts_parameters` 及 `provider_voices`。若发现旧草稿结构，先评估数据保留需求，再从升级前备份恢复或制定修复方案。直接改 Alembic 版本标记无法执行全级联的数据迁移。

「模型供应商」展示预置 TTS 模型。保存连接后自动登记预置项，升级后 Console 启动会补齐缺少的预置项。MiniMax 目录提供 `speech-2.8-hd` 和 `speech-2.8-turbo`。千问目录提供 `qwen-audio-3.1-tts-flash`、`qwen3-tts-flash-realtime`、`cosyvoice-v3.5-flash` 和 `cosyvoice-v3.5-plus`。已绑定旧模型的应用可继续使用原有配置，新绑定从当前目录选择。自托管 vLLM 支持手动添加兼容的 TTS 模型。

所有模型音色管理页默认仅读取已保存目录、手工音色和既有预置；只有管理员点击「刷新音色」才调用支持同步模型的供应商目录接口。打开页面、切换模型、重新加载网页、搜索和分页不会触发供应商同步。MiniMax 调用 [Get Voice](https://platform.minimax.io/docs/guides/speech-voice-management) 同步系统和复刻音色。百炼的 [`list_voice`](https://help.aliyun.com/zh/model-studio/voice-clone-design-http-api) 同步 Qwen Audio 3.1 TTS Flash 和 CosyVoice 3.5 中与当前模型匹配、状态可用的克隆及设计音色，千问系统音色沿用官方预置。CosyVoice 3.5 使用账号音色，Qwen3 TTS Flash Realtime 使用系统预置。

迁移 `0044` 保存每个模型最近一次成功同步的结果。刷新使用已保存的连接和凭据，刷新失败时保留上次结果。已有音色 ID 可手动添加。其他供应商的批量导入接受由名称和 ID 组成的两列 CSV。默认音色及已被应用引用的音色有删除保护。

讯飞的连接配置分别填写同一应用的 APPID、APIKey 和 APISecret。火山引擎可选择新版 API Key 或旧版 App ID 与 Access Key。界面按鉴权方式收集完整凭据，保存后只显示已配置状态。管理 API 继续支持加密存储使用的 JSON 字段格式，讯飞使用 `app_id`、`key`、`secret`，火山引擎旧版使用 `app_id`、`key`。模型单独配置的凭据优先于供应商凭据。历史讯飞凭据格式错误时试听接口返回 `invalid_xfyun_credentials`，更新对应凭据或清除模型覆盖可恢复继承。

讯飞 `x5_clone`、`x6_clone`、豆包 `seed-icl-2.0` 等账号音色模型需要先在供应商平台取得与模型匹配的音色 ID。将至少一个音色添加到对应模型并启用连接和模型后，应用可选择该模型。

在应用「模型配置 → 语音合成」选择已启用的 API TTS 模型，或选择「沿用服务默认模型」使用本地 Qwen3-TTS。ASR、LLM 和 TTS 的模型选择独立应用。只绑定 API TTS 时，托管 Head 使用本地 LLM。Playground 继承应用设置，允许客户端覆盖时可在下一次调试连接前临时修改。每个 API TTS 响应由 Worker 重新解析已授权的模型版本及凭据，模型、目录或连接版本变化会让旧绑定失效。

## Provider

接口能力、默认地址和系统音色按 Provider 和模型版本登记。`voices` 是可选的公开音色 ID，大小写和内部空格以 YAML 为准。账号新增、设计或复刻的音色可在 Console 配置。下表描述已对接的协议，真实模型和音色的首包触发条件待逐项实测。 [Provider YAML](../plugins/omniduplex_native/tts_providers.yaml)

| Provider | 选用的模型或资源 ID | 文本输入与合成方式 |
| --- | --- | --- |
| `qwen_audio` | `qwen-audio-3.1-tts-flash` | DashScope 双向 WebSocket，服务端处理文本边界。 [客户端事件](https://www.alibabacloud.com/help/en/model-studio/qwen-audio-tts-client-events) |
| `qwen_realtime` | `qwen3-tts-flash-realtime` | Realtime WebSocket，以 `server_commit` 处理缓冲，`session.finish` 刷新尾部。 [客户端事件](https://www.alibabacloud.com/help/en/model-studio/qwen-tts-realtime-client-events) |
| `cosyvoice` | `cosyvoice-v3.5-flash`、`cosyvoice-v3.5-plus` | DashScope 双向 WebSocket。文档明确完整句触发合成，结束时刷新尾部。 [WebSocket API](https://www.alibabacloud.com/help/en/model-studio/cosyvoice-websocket-api) |
| `volcengine` | `seed-icl-2.0`（复刻合成资源 ID） | 旧二进制双向 WebSocket。 [V3 协议](https://www.volcengine.com/docs/6561/1329505) |
| `volcengine_seed3` | `doubao-seed-tts-3.0` | 新 JSON 双向 WebSocket：init/ready、增量 text、close 后收到 CLOSED 终止；API Key 鉴权、24 kHz PCM，逐回复连接。 [官方协议](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-websocket) · [系统音色列表](https://docs.volcengine.com/docs/doubao-voice/voice-list-3-0-1) |

原 `seed-tts-2.0` 合成资源已退役，不再提供新选择或推理；旧数据库记录保留供管理员识别和手动更换。不会将既有应用或音色自动迁移至 3.0。
| `minimax` | `speech-2.8-hd`、`speech-2.8-turbo` | `task_continue` 提交独立分段，默认使用客户端断句，逐段接收音频。 [WebSocket API](https://platform.minimaxi.com/docs/api-reference/speech-t2a-websocket) |
| `xfyun_clone` | `x5_clone` 标准版 | WebSocket 分段输入，按 `status=0/1/2` 发送并递增 `seq`。 [标准版](https://www.xfyun.cn/doc/spark/reproduction.html) |
| `xfyun_clone` | `x6_clone` 多风格版 | 确认完整文本后通过 WebSocket 发送一帧，头部和文本字段均为 `status=2`，`seq=0`。Base64 编码后最多 8000 字节，音频可分帧返回。 [多风格版](https://www.xfyun.cn/doc/spark/voiceclone.html) |
| `vllm` | 支持增量输入的 Qwen3-TTS CustomVoice 模型 | `/v1/audio/speech/stream` 使用 `model_input_mode=incremental`。在 Console 填写以 `/v1` 结尾的服务地址，并使用支持该字段的 vLLM-Omni 版本。 |
| `openai` | OpenAI TTS 模型 | Speech 端点接收完整文本请求，分块返回 PCM。 |

HTTP Provider 和讯飞 x6 使用完整文本。讯飞两版均使用训练后的音色 ID，请求时限为 55 秒，取消时关闭连接。有复用能力的 WebSocket 在同一 Realtime 会话内复用，任务 ID 逐响应分配。

供应商失败沿原生 Stage 错误路径结束。取消会关闭该响应的私有流和对应合成，同时沿用播放队列的响应隔离。火山在结束帧前会尝试发送 `CancelSession`。

本地 Qwen3-TTS 1.7B CustomVoice 的音色、语言和风格指令位于 `native_qwen3_tts`，原生 Talker 与 `vllm`、`vllm_http` 共用该定义。走本地 Talker 时，Realtime 客户端通过 `extra_body` 的 `tts_speaker`、`tts_language`、`tts_instruct` 设置。音色由已加载模型的 `spk_id` 校验。 [本地 CustomVoice 定义](../plugins/omniduplex_native/tts_providers.yaml)

## 实机验收

固定账号、模型、音色、文本、网络和并发。通过 Console Gateway 做端到端验收。直连 Worker 的探针需提供当前 Console 模型绑定的私有路由描述符，其 JSON 字段为 `route`、`connection_ref` 和 `model_id`。以下示例以 `tts-route.json` 提供描述符，`--text` 可替换成无标点短句或含标点长文本。

```sh
worker=$(docker ps -q --filter label=com.docker.compose.project=omniduplex-stages --filter label=com.docker.compose.service=tts-api)
docker exec -i "$worker" python - --route "$(cat tts-route.json)" --concurrency 2 --rounds 5 < scripts/api-tts-bench.py
docker exec -i "$worker" python - --route "$(cat tts-route.json)" --cancel-ms 160 < scripts/api-tts-bench.py
```

Worker 探针记录首次提交、首包、文本 EOF、音频时长、最大包间隔、并发 P50/P95 及取消清理时间。逐次缩短 `--text` 验证最小触发长度，增加 `--hold-ms` 区分 EOF 刷新和 EOF 前可播放音频。另用原生 Realtime 验收脚本采集实际音频链路的 TTFT、TTFA 及并发数据，并采样 CPU、内存和 GPU 使用量。真实播放验证覆盖尾音和句中停顿、同会话多轮、不同会话并发、工具续推、语义打断、listen_only / allow_overlap，以及取消后无迟到播放。探针的取消时间以服务端传输清理为终点，最终停播时延以客户端播放为终点单独记录。 [原生 Realtime 验收脚本](../scripts/native-bench.py)

## 网关与 Head 版本兼容

托管 API TTS 的应用参数由 Console 网关校验，与 TTS 路由证明绑定后送到 Head。Head 验证证明后再写入私有运行配置。浏览器／SDK 的既有配置字段、供应商凭证和数据库结构不变。

升级时将 Console API 与所有承接托管 API TTS 的 Native Head 配套发布。新旧混用不是托管 TTS 的兼容组合：先排空相关实例并暂缓接入，确认使用同版本后用原供应商新建会话，看到 `session.updated` 再恢复流量。不能只看 `/health`。不匹配时拒绝会话，不会静默回退到本地 TTS。

火山音色目录：在现有连接配置中可填独立 IAM Access Key ID、Secret Access Key 和项目名称（无开关）。仅查询授权项目；两个密钥加密保存、只写不回显，语音 API Key（或旧版 ICL App ID + Access Token）仍独立用于合成及按 ID 校验。未配置目录权限时保留官方 3.0 预置及手工添加音色。点击「刷新音色」后读取 [ListSpeakers](https://docs.volcengine.com/docs/doubao-voice/list-speakers-large-model-sound-list-new-interface) 全部分页并筛选 3.0 资源；使用 [BatchListMegaTTSTrainStatus](https://docs.volcengine.com/docs/doubao-voice/batch-list-mega-tts-train-status-page-query-speaker-id-status) 按配置项目查询 Success / Active 已购复刻槽位，按 ModelTypeDetails 的 ResourceID 和 SupportedModels 区分模型（不能仅按 ModelType=5）。3.0 显示官方预置及经 [3.0 状态查询](https://docs.volcengine.com/docs/doubao-voice/seed-tts-3-0-voice-query) 验证的复刻音色；ICL 2.0 仅显示适配复刻音色，另用 [旧版语音音色查询](https://docs.volcengine.com/docs/doubao-voice/tone-query-http) 验证。目录失败保留同一凭据范围内的上一次成功结果，凭据或项目切换作废原账户目录；不会训练、激活或调用合成。试听仍是用户主动发起的真实合成，可能产生费用。官方 IAM 真实调用与非默认项目仍待用户验证。
