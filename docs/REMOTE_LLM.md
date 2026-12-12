# API LLM Stage（待验证）

第一版仅支持 Stages 模式的 cascade_judge_api profile。保留原生 ASR、Response Judge、Talker、Code2Wav；逻辑 LLM Stage 2 使用 Head 内的 CPU HTTP Client，不启动本地 LLM EngineCore。无需修改 Realtime 协议。

## 配置

在 GPU 主机的 .env.unified 中配置：

~~~dotenv
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_LLM_API_BASE_URL=http://127.0.0.1:8099/v1
OMNI_LLM_API_MODEL=qwen3.5-9b
OMNI_LLM_API_KEY=
OMNI_LLM_API_TIMEOUT_S=30
OMNI_LLM_API_INCLUDE_USAGE=1
OMNI_LLM_API_VLLM_PARAMS=0
~~~

Base URL 包含实际 API 前缀（通常 /v1），不要包含 /chat/completions。Model ID 与远端 /v1/models 返回值匹配。Stages 使用宿主机网络；替换为实际服务地址。API Key 只传给 Head，不提交 Git，不公开包含凭据的 compose config 输出。外部服务建议使用 HTTPS。

此模式将系统提示词、ASR 转写、对话历史、工具定义及工具结果发送给配置的 API；须确认隐私和授权边界，音频不会直接发给远端 LLM。

~~~bash
PUSH=1 sh scripts/unified.sh build
# 按此前实际运行的 profile 停止旧部署，例如：
sh scripts/stages.sh cascade_judge_9b stop
sh scripts/stages.sh cascade_judge_api pull
sh scripts/stages.sh cascade_judge_api start
sh scripts/stages.sh cascade_judge_api ps
sh scripts/stages.sh cascade_judge_api verify
~~~

预期容器为 head/asr/judge/talker/code2wav/webui，无 llm GPU 容器。Head 日志应有 Remote API LLM stage attached。/health 只表明本地服务状态，不能替代远端实际推理验收。

## 能力及限制

- 标准 Chat Completions SSE；delta.content 增量输出，忽略 reasoning_content；结构化 tool_calls 不发给 TTS。沿用原生分句 TTS 和取消机制。
- 多轮消息、系统提示词、工具定义/调用/结果续接。仅接受已声明的函数；API 地址和凭据由服务端控制。
- 显式处理 HTTP 错误、总超时、断流和取消；不自动重试已经开始的流。
- 通用参数：temperature、top_p、presence_penalty、frequency_penalty、max_tokens。top_k/min_p/repetition_penalty 和禁用思考的 chat_template_kwargs 仅在 OMNI_LLM_API_VLLM_PARAMS=1 时发送；不同 Provider 兼容性需验证。
- Provider 不支持 stream_options 时，设置 OMNI_LLM_API_INCLUDE_USAGE=0。真实 token 统计依赖远端 usage，不重新编码 SSE 文本伪造 token ID 或 TPS。
- 为兼容原生配置及上下文预算，仍需缓存 Qwen/Qwen3-1.7B 配置和 tokenizer（Judge 亦使用该模型）；LLM 不加载其权重。参考 tokenizer 仅用于估算预算，实际上下文限制由远端模型决定。
- 第一版限制为单会话、单 API replica、同宿主机其他原生 stages，不支持通用非 Duplex 路径、LoRA、跨 Stage KV 传递、流式输入 append、Head warm restart。
- 本地 profile 保持原有路径；切换 API/local 仍需要协调 stop/start。API 配置不是会话级热更新。

## 验收

1. Docker 镜像构建及新增 SSE / native adapter 回归测试通过。
2. 检查 /health、GPU 显存以及 Stage 2 无本地 LLM 进程。
3. 真实 API：文本和语音多轮、长答案首句先于 LLM 结束播放。
4. 结构化 tool_calls、FC/ReAct/MCP 结果续接；工具与思考语法不进入播报。
5. 播放中打断、listen_only、取消、401/429/5xx、超时和断流，旧输出不得串轮。
6. Provider usage 有/无两种路径、OTEL/WebUI 指标及 local 9B profile 回归。

通过实际环境功能验收后才标注“已完成”。
