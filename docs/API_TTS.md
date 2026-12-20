# 原生 API TTS Stage

`cascade_judge_9b` 和 `cascade_shared` 可选用独立 CPU 容器 `tts-api`。启用后采用 ASR → Response Judge → LLM → API TTS 四个原生 Stage。Head 按响应 ID 把 LLM 的可朗读文本增量经私有 Unix Socket 送给 Worker，同时收取 24 kHz 单声道 PCM16。纯文本响应、Judge 拒绝和只有工具调用的响应跳过合成。工具续推产生新的合成请求。Realtime 事件、Smart Turn、重叠策略和播放取消沿用原生会话。

## 配置与运行

在 `.env.pipeline` 选择 Worker 的默认 Provider、模型和音色。凭据只传给 `tts-api` 容器。一个 Worker 使用一套部署配置。`OMNI_TTS_API_VOICE` 为空时使用该模型在 YAML 里的 `default_voice`。复刻音色及未登记默认音色的模型须填写实际音色 ID。

```dotenv
OMNI_TTS_API_ENABLED=1
OMNI_TTS_API_PROVIDER=qwen_audio
OMNI_TTS_API_MODEL=qwen-audio-3.1-tts-flash
OMNI_TTS_API_VOICE=longanhuan_v3.1
OMNI_TTS_API_PARAMETERS={"rate":1.0,"pitch":1.0,"volume":50,"language":"zh","instructions":"用温和、清晰的语气朗读，句末自然停顿。"}
OMNI_TTS_API_KEY=<DashScope key>
OMNI_TTS_API_ENDPOINT=wss://<WorkspaceId>.cn-beijing.maas.aliyuncs.com/api-ws/v1/inference
```

构建包含新 Stage 的 Native 镜像，并设置部署使用的 `OMNI_IMAGE`。切换拓扑前先排空并用原配置停止当前部署，再启用 API TTS 启动。Provider 或音色变更可以单独重建 Worker。

```sh
sh scripts/pipeline.sh cascade_shared start
sh scripts/pipeline.sh cascade_shared verify
sh scripts/pipeline.sh cascade_shared api-status tts-api
sh scripts/pipeline.sh cascade_shared restart tts-api
```

若使用本地 LLM 部署，同样可用 `cascade_judge_9b`。`api-status` 显示 Worker 的并发容量、在途量和接收/拒绝/释放计数。`OMNI_TTS_API_MAX_CONCURRENT` 默认为 4。

`OMNI_TTS_API_PARAMETERS` 接受 JSON 对象。可用字段、数值范围、单位、语言选项和默认值由 Provider 与模型共同决定。空对象继承 YAML 默认值，也可用 `OMNI_TTS_API_LANGUAGE` 和 `OMNI_TTS_API_INSTRUCTIONS` 设置支持的语言和指令。JSON 中的同名字段优先。无效配置会在 Worker 启动时报告参数名。供应商可按音色、授权和资源版本进一步限制可用语言及风格。 [参数目录](../plugins/omniduplex_native/tts_providers.yaml)

语音合成提示词使用 `instructions` 字段，可描述播报的语气、情绪和风格。千问 Audio 和适用的 CosyVoice 模型使用 `instruction`，豆包 TTS 2.0 使用 `context_texts`，OpenAI 及 vLLM-Omni 使用 `instructions`。省略字段继承部署提示词，显式传空字符串使用模型默认风格。

私有 Worker 的 `GET /parameters` 返回部署模型、音色选项、参数定义和有效默认值，可用 `?voice=<音色 ID>` 查看指定音色的定义。合成请求首帧可通过 `parameters` 对象提交本次合成覆盖，其中 `voice` 可以选择目录里的系统音色或部署指定的账号音色。未提交字段继承部署值。目录和覆盖沿用同一个 Unix Socket。

## Console 托管模型

先按 [API LLM](API_LLM.md) 配置动态级联 Head 和路由签名。使用独立的 API 级联 Head，设置 `OD_SHARED_CASCADE=false`。启用 API TTS 会替换该 Head 的本地 Talker 和 Code2Wav，专用 Head 使纯本地服务继续使用原生合成。Console 设置 `OD_API_TTS_ENABLED=true`，并为 `OD_API_TTS_RESOLVE_TOKEN` 设置独立令牌。TTS Worker 设置同一令牌 `OMNI_TTS_API_RESOLVE_TOKEN` 及 `OMNI_TTS_API_RESOLVE_URL`，路径固定为 `/internal/omniduplex/api-tts/resolve`。跨主机使用 HTTPS。Worker 仍使用 `OMNI_TTS_API_PROVIDER` 等设置提供服务默认模型。

迁移 `0040` 由主分支统一全级联，`0041` 增加应用 TTS 绑定及 `provider_voices`。曾运行旧草稿迁移的库可能显示 `0040`，但仍保留原来的两种级联标识。升级前核对 `apps_model_check`、`apps.tts_model_id`、`apps.tts_parameters` 及 `provider_voices`。若发现旧草稿结构，先评估数据保留需求，再从升级前备份恢复或制定修复方案。直接改 Alembic 版本标记无法执行全级联的数据迁移。

管理员在「模型供应商」登记 TTS 模型、配置连接、管理和试听音色。预置音色取自 YAML，管理员添加的音色用供应商提供的 ID。批量导入接受两列 CSV，分别是名称和 ID。模型默认音色及已被应用引用的音色有删除保护。讯飞的加密 API Key 输入框接收不带空格的 JSON，字段为 `app_id`、`key`、`secret`。

全级联应用可在「模型配置」绑定已启用的 TTS 模型，或沿用服务端默认。只绑定 TTS 时，托管 Head 使用本地 LLM。应用的音色、合成提示词及其他参数与模型绑定一起保存。Playground 继承应用设置，允许客户端覆盖时可在下一次调试连接前临时修改。每个响应由 Worker 重新解析已授权的模型版本及凭据。模型、目录或连接版本变化会让旧绑定失效。独立 WebUI 直接连接原生 API TTS 时从会话信息读取部署模型和参数，通过 `extra_body.tts_parameters` 更新后续合成。

## Provider

接口能力、默认地址和系统音色按 Provider 和模型版本登记。`voices` 是可选的公开音色 ID，大小写和内部空格以 YAML 为准。账号新增、设计或复刻的音色可显式配置。云服务可按账号所在区域设置 `OMNI_TTS_API_ENDPOINT`，填写完整 HTTPS 或 WSS 地址。下表描述已对接的协议，真实模型和音色的首包触发条件待逐项实测。 [Provider YAML](../plugins/omniduplex_native/tts_providers.yaml)

| Provider | 选用的模型或资源 ID | 文本输入与合成方式 |
| --- | --- | --- |
| `qwen_audio` | `qwen-audio-3.1-tts-flash` | DashScope 双向 WebSocket，服务端处理文本边界。 [客户端事件](https://www.alibabacloud.com/help/en/model-studio/qwen-audio-tts-client-events) |
| `qwen_realtime` | `qwen3-tts-flash-realtime` | Realtime WebSocket，以 `server_commit` 处理缓冲，`session.finish` 刷新尾部。 [客户端事件](https://www.alibabacloud.com/help/en/model-studio/qwen-tts-realtime-client-events) |
| `cosyvoice` | `cosyvoice-v3-flash`，或账号开通的兼容 CosyVoice 版本 | DashScope 双向 WebSocket。文档明确完整句触发合成，结束时刷新尾部。 [WebSocket API](https://www.alibabacloud.com/help/en/model-studio/cosyvoice-websocket-api) |
| `volcengine` | 账号开通的 `X-Api-Resource-Id`，如 `seed-tts-2.0` | 豆包合成或复刻的 V3 双向 WebSocket。用 `VOICE` 填音色或复刻 ID。旧鉴权另填 `APP_ID`，`KEY` 填 Access Key。 [V3 协议](https://www.volcengine.com/docs/6561/1329505) |
| `minimax` | `speech-2.8-turbo` 等账户开通的语音模型 | `task_continue` 提交独立分段，默认使用客户端断句，逐段接收音频。 [WebSocket API](https://platform.minimaxi.com/docs/api-reference/speech-t2a-websocket) |
| `xfyun_clone` | `x5_clone` 标准版 | WebSocket 分段输入，按 `status=0/1/2` 发送并递增 `seq`。 [标准版](https://www.xfyun.cn/doc/spark/reproduction.html) |
| `xfyun_clone` | `x6_clone` 多风格版 | 确认完整文本后通过 WebSocket 发送一帧，头部和文本字段均为 `status=2`，`seq=0`。Base64 编码后最多 8000 字节，音频可分帧返回。 [多风格版](https://www.xfyun.cn/doc/spark/voiceclone.html) |
| `vllm` | 支持增量输入的 Qwen3-TTS CustomVoice 模型 | `/v1/audio/speech/stream` 使用 `model_input_mode=incremental`。通过 `BASE_URL` 填到 `/v1` 的地址。需使用支持该字段的 vLLM-Omni 版本。 |
| `vllm_http`、`openai` | 兼容的 Qwen3-TTS CustomVoice 或 OpenAI TTS 模型 | 完整文本请求，分块返回 PCM。前者用 `BASE_URL`，后者默认使用 OpenAI Speech 端点。 |

表中的 `KEY`、`APP_ID` 等配置项带 `OMNI_TTS_API_` 前缀。`OMNI_TTS_API_INPUT_MODE=delta|sentence|complete` 可选择直接追加、客户端断句或整段提交。HTTP Provider 和讯飞 x6 使用 `complete`。讯飞两版均需填写训练后的音色资源 `VOICE`、`APP_ID`、`KEY` 与 `SECRET`。请求时限为 55 秒，取消时关闭连接。有复用能力的 WebSocket 在同一 Realtime 会话内复用，任务 ID 逐响应分配。

配置 `OMNI_TTS_API_FALLBACK_BASE_URL` 和 `OMNI_TTS_API_FALLBACK_MODEL` 可在当前响应首个 PCM 输出前失败时，使用独立 vLLM-Omni HTTP TTS 提交完整文本。`OMNI_TTS_API_FALLBACK_VOICE` 可覆盖已登记模型的默认音色，未登记模型须填写音色。首包已输出的失败响应会沿原生 Stage 错误路径结束。取消会关闭该响应的私有流、取消对应合成，同时沿用播放队列的响应隔离。火山在结束帧前会尝试发送 `CancelSession`。

本地 Qwen3-TTS 1.7B CustomVoice 的音色、语言和风格指令位于 `native_qwen3_tts`，原生 Talker 与 `vllm`、`vllm_http` 共用该定义。走本地 Talker 时，Realtime 客户端通过 `extra_body` 的 `tts_speaker`、`tts_language`、`tts_instruct` 设置。音色由已加载模型的 `spk_id` 校验。 [本地 CustomVoice 定义](../plugins/omniduplex_native/tts_providers.yaml)

## 实机验收

固定账号、模型、音色、文本、网络和并发。支持分段输入的模型对比 `sentence` 和 `delta`，完整输入的模型使用 `complete`。每次调整模式后重建 `tts-api`。以下命令在默认 Compose 项目运行已启动的 Worker，`--text` 可替换成无标点短句或含标点长文本。

```sh
worker=$(docker ps -q --filter label=com.docker.compose.project=omniduplex-stages --filter label=com.docker.compose.service=tts-api)
docker exec -i "$worker" python - --concurrency 2 --rounds 5 < scripts/api-tts-bench.py
docker exec -i "$worker" python - --cancel-ms 160 < scripts/api-tts-bench.py
```

Worker 探针记录首次提交、首包、文本 EOF、音频时长、最大包间隔、并发 P50/P95 及取消清理时间。逐次缩短 `--text` 验证最小触发长度，增加 `--hold-ms` 区分 EOF 刷新和 EOF 前可播放音频。另用原生 Realtime 验收脚本采集实际音频链路的 TTFT、TTFA 及并发数据，并采样 CPU、内存和 GPU 使用量。真实播放验证覆盖尾音和句中停顿、同会话多轮、不同会话并发、工具续推、语义打断、listen_only / allow_overlap，以及取消后无迟到播放。探针的取消时间以服务端传输清理为终点，最终停播时延以客户端播放为终点单独记录。 [原生 Realtime 验收脚本](../scripts/native-bench.py)
