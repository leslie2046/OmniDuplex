# Experimental API LLM pipeline

Run only the native split-stage deployment. Configure `.env.unified` on the server:
```dotenv
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_LLM_API_BASE_URL=http://127.0.0.1:8099/v1
OMNI_LLM_API_KEY=
OMNI_LLM_API_MODEL=qwen3.5-9b
```
Use the exact model ID advertised by the remote router. The root must include
`/v1` if the provider uses that prefix. Do not enter credentials in WebUI.

Build an image that includes `llm-api` and set `OMNI_IMAGE` to that image in
`.env.unified`. Before switching profiles or upgrading the former in-Head API
deployment, stop the profile currently running on the host.

```sh
PUSH=0 sh scripts/unified.sh build
sh scripts/stages.sh cascade_judge_api stop    # For an existing API deployment
sh scripts/stages.sh cascade_judge_api start
sh scripts/stages.sh cascade_judge_api ps
sh scripts/stages.sh cascade_judge_api verify
```

The startup script reports elapsed time for each stage. Head waits for the GPU
workers to attach before serving Realtime requests. Container startup checks
the installed compatibility patches. The build and `verify` run the full
runtime checks.

Stage 2 runs in the CPU-only `llm-api` container, which owns the provider
credentials and streams results to Head over a private Unix socket. Head
routes requests through the native StagePool, forwards sentences to TTS and
handles the tool ledger. It reuses the Judge model configuration as ingress
metadata. The remaining model stages use their normal headless containers.
API requests use standard messages and tools with SSE. Tool follow-up replays
the provider's original tool IDs and available continuation metadata. The
metadata stays in the server-side tool exchange and out of transcripts and TTS.

```sh
sh scripts/stages.sh cascade_judge_api logs llm-api
sh scripts/stages.sh cascade_judge_api restart llm-api
```

Restarting `llm-api` interrupts in-flight API requests. The next request
connects to the restarted worker. Startup and `verify` check the local socket.
Send a text message to verify the provider, then test voice and tool follow-up.
For HTTP 400, the worker logs the status, number of tools and the last message
role. The error can also identify recognized fields such as
`reasoning_content` or `tool_call_id`. A last role of `tool` identifies a
rejected tool follow-up.

Top-k, min-p, repetition penalty and thinking controls are not forwarded in
this portable mode. Usage is provider-reported; token-by-token TPS/TPOT
is unavailable. The input context guard is a byte-based approximation;
the remote service enforces its actual token limit.

Deployment testing confirmed text and voice replies, incremental TTS, and
interruption. Live tool follow-up, multiturn, failure handling, and local-profile
regression still need verification. The current WebUI targets one running
server profile.

## Console API 级联应用绑定（待验证）

迁移 0013 增加 apps.provider_model_id 和 realtime_sessions.llm_model。当前阶段沿用每个 API LLM Worker 的启动时固定配置，采用部署者声明的独立 API 级联 Head 路由，不修改 Native Worker 传输或注入运行时外部凭据。一个固定实例对应一个 provider slot + 模型 ID；需要多个模型时使用隔离的独立 API 级联部署（端口、Compose 项目、通信地址、GPU 等隔离）。这不是单个 Worker 按会话动态切换模型。部署者必须核实每个 Head 的实际 Worker 模型及凭据与声明一致，当前未实现远程身份/模型版本认证。

在私有 .env.console 中配置，例如：

```dotenv
OD_PROVIDER_CONNECTIONS='{"internal":{"base_url":"http://router:8099/v1","api_key":""}}'
OD_CASCADE_API_ROUTES='{"qwen":{"connection_ref":"internal","model_id":"qwen3.5-9b","upstream":"ws://api-head.internal:8090/v1/realtime"}}'
```

API Head 需事先按 cascade_judge_api 启动，Worker 使用匹配的 OMNI_LLM_API_*。Console API 与 Head 之间保持私网连通；不得直接暴露未认证 Head。Console 重建 API 容器使环境生效。管理员在供应商目录绑定 internal 连接并启用对应 LLM，普通已启用用户从 GET /api/me/apps/available-api-models 获得不含 URL/凭据的模型选项。应用创建/更新可传 provider_model_id，缺省兼容原有未绑定草稿；实际连接必须绑定有效 LLM。浏览器/SDK 通过 model=cascade-api 或省略 model 接入，网关只转发原生 Qwen/Qwen3-ASR-1.7B 及公开会话参数。禁止客户端覆盖外部模型、URL、凭据或 Top K/Min P/Repetition Penalty（通用远端协议不支持）。模型/供应商停用、删除、版本修改或应用绑定更新使已有连接在鉴权复核时关闭；不自动回退本地或其他模型。供应商管理员修改已绑定记录后新连接使用修改后的有效绑定。历史记录保存配置声明的模型 ID，不代表独立测量出的模型身份。支持会话默认值、全局并发、MCP 原有权限检查及 Playground；实际多模型、远端 SSE、工具续轮和语音压测仍需实机验收。服务页无路由显示未配置，多实例聚合健康暂显示未知，避免以单个 Head 健康代表全体。OpenAPI 类型生成与单 Worker 按会话选模型仍待开发。
