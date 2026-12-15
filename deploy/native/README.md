# Native migration (experimental)
One image derived from official vLLM-Omni v0.34.0, with a pinned upstream Python package update and targeted compatibility patches for listen_only and shared-GPU headless initialization. The native profiles share one image; AURA uses independent headless stages and MiniCPM-o uses the unified end-to-end deployment.

MiniCPM-o uses the existing L20 profile and official duplex plugin. Cascade is a candidate external pipeline (ASR -> Response Judge -> text Qwen3 -> Talker -> Code2Wav) defined independently in `omniduplex_native.topology` using native StagePipelineConfig contracts; it is NOT a verified production deployment. The old Pipecat gateway is not used in this path.

The pinned source commit 06a28821a7f72bdb436c3df656b10f67fded0846 has no engine/duplex/response_judge.py. The latest documentation describes a judge integration, but it must not be assumed available in the pinned image. The unmodified release package is insufficient for the judged profile; the default build installs a pinned newer upstream package and checks its interfaces. No replacement judge or fake stage is supplied.

Build on build host (no separate vLLM-Omni checkout or base build needed):

```sh
cp -n .env.unified.example .env.unified
PUSH=1 sh scripts/unified.sh build
```

Defaults: `OMNI_BASE_IMAGE=vllm/vllm-omni:v0.34.0`, `OMNI_SOURCE_COMMIT=01f5a2e29a4b5ee3717a152122e33ae645950a97`, `IMAGE_TAG=0.34.0-native`. Override them as shell environment variables. The build fetches the pinned upstream archive and installs only the vLLM-Omni Python package using `--no-deps`; it deliberately does not update the vLLM/CUDA/PyTorch stack. Set `OMNI_SOURCE_COMMIT=""` explicitly to keep the package already in a compatible base image. For example, a prevalidated upstream development image can be used that way. The source SHA is recorded in the image label. A full SHA pins source, not the base image digest or isolated packaging tools; use a digest-qualified base reference for stronger reproducibility. The build and pre-push checks import the actual bridge, judge and tool APIs and validate pipeline registration. They do not prove GPU/runtime compatibility. Missing or incompatible dependencies must be resolved explicitly rather than automatically upgrading the inference stack.
Inference host: copy the env file, set OMNI_IMAGE, `sh scripts/pipeline.sh e2e pull`, then `sh scripts/pipeline.sh e2e start`. Stop legacy GPU workloads first. WebUI port defaults to 18081 to avoid collisions. Select MiniCPM-o in the shared WebUI.

Cascade is for integration work only. Set OMNI_EXPERIMENTAL_CASCADE=1 in .env.unified before starting. Official Smart Turn is a runtime/session policy, not a custom gateway. Capability negotiation, stage model loading, data plane, context, Smart Turn and actual audio output all require GPU smoke tests. FC/ReAct, external LLM and dynamic MCP are not claimed supported by the candidate.

The unified WebUI reads `/native-profile.json` from Nginx and locks selection to the deployed model. Native Cascade registers client Function tools and server-side MCP declarations in `session.update.tools` and handles native Realtime `response.function_call_arguments.*`, `function_call_output`, settlement and `response.create` continuation. The upstream model/plugin must advertise `tool_mode=declared` and `function_call_output_continuation=client_response_create`; a legacy image will reject these tools. Choose FC for direct tool calling or ReAct for stepwise planning over **the same upstream FC wire protocol**, deliberately not raw Action/Observation text (which could leak to speech). Both depend on the new Qwen3 JSON-tag completion adapter; this compatibility is **not GPU-validated**. Head discovers and executes MCP tools over Streamable HTTP. Only allow trusted clients on a controlled network because Head can reach internal endpoints. Run `sh scripts/unified.sh check` inside the deployment environment before starting Cascade.

## Judged pipeline and experimental FC
Requires an upstream base image with the Judge and tool APIs inspected at source commit 01f5a2e29a4b5ee3717a152122e33ae645950a97. The old v0.34.0 image is insufficient. The default build installs that exact upstream source commit on the release base; no newer image tag is assumed. Native Cascade uses an independent topology, direct DuplexModelPlugin, generic session state, audio commit buffer, request-scoped history snapshots, native judge and Qwen3-TTS prompt builder. The LLM stage is named llm. Tools use a Qwen3 JSON-tag completion adapter and native Realtime events; the official Hermes ToolParser is not integrated yet. Typed conversation items enter the LLM stage directly. The LLM-to-Talker bridge currently submits complete text, with native streaming codec output. Pre-commit streaming ASR, incremental sentence handoff, direct speech API, remote stages and GPU integration remain unverified or unimplemented. Do not deploy this experimental branch as a production replacement.


## Local wheel installation (preferred for repeated builds)
Reuse an existing upstream checkout on the build host. Use a separate detached worktree so existing branches are not changed. Build the wheel inside the same official CUDA base for matching Python and platform metadata.

```sh
git -C ~/vllm-omni fetch upstream main
git -C ~/vllm-omni worktree add --detach ~/vllm-omni-wheel-src 01f5a2e29a4b5ee3717a152122e33ae645950a97
cd ~/OmniDuplex
mkdir -p wheels
docker run --rm --entrypoint sh \
  -v "$HOME/vllm-omni-wheel-src:/src:ro" \
  -v "$PWD/wheels:/out" \
  vllm/vllm-omni:v0.34.0 -c 'export VLLM_OMNI_TARGET_DEVICE=cuda VLLM_OMNI_VERSION_OVERRIDE=0.34.0+g01f5a2e29a4b5ee3717a152122e33ae645950a97; cp -a /src /tmp/omni-src; cd /tmp/omni-src; uv build --wheel --out-dir /out'
```

Select the exact wheel filename printed by `ls wheels/*.whl`:
```sh
OMNI_WHEEL=wheels/<exact-vllm_omni-wheel-filename>.whl PUSH=1 sh scripts/unified.sh build
```

A supplied wheel takes precedence over online source installation. Wheel files are ignored by Git and mounted from the build context, not copied into an image layer. The wheel install uses no runtime dependencies and does not download the source archive. Wheel creation may need packaging dependencies; fully offline creation requires them to be cached. With no wheel, the pinned online archive remains the default; set `OMNI_SOURCE_COMMIT=""` to retain the base package. All modes must pass the same native compatibility checks. A plain v0.34.0 package is not expected to pass the judged-pipeline check.


## Native distributed stage deployment

The distributed deployment uses the upstream CLI: a head with `--stage-id none`, and independent workers with `--headless --stage-id N`. Native master registration, coordinator heartbeats, dynamic replica membership and stage connectors are retained. Compose and lifecycle scripts are project-owned; the Cascade pipeline and compatibility patches remain project extensions.

```sh
sh scripts/stages.sh cascade_judge_9b start
sh scripts/stages.sh cascade_judge_9b restart llm
sh scripts/stages.sh cascade_judge_9b verify
```

Worker restart waits for a new native replica attachment without recreating other containers. Disconnect active sessions before maintenance. GPU inference recovery has not been independently verified for all workers. Head restart remains a coordinated deployment restart because the head owns the deployment generation and serving sockets. The experimental external runtime IPC transport is removed. If it was deployed previously, use the original Compose configuration from commit 144a0aec to stop that deployment before switching. Do not use the removed OMNI_EXTERNAL_RUNTIME=1 option.

The `omniduplex-stages_vllm-cache` Docker volume preserves vLLM model metadata
and compilation artifacts across container recreation and the normal
`stages.sh stop` / `start` cycle. Head and each GPU stage have their own
directory in the volume. Both API and local LLM profiles reuse the directories
for their common stages. The remote API worker uses no vLLM cache.

For an existing deployment, stop and start the current profile once with the
updated Compose file to apply the mount. The first start with the volume
populates the cache. Later starts can reuse compatible artifacts. A Compose
`down --volumes` removes the volume.

The original distributed deployment already uses native CLI flags; pulling these cleanup changes does not itself require restarting running containers. Rebuild the image when changing installed Python code.

## Managed API ASR：应用级远程识别（待验证，迁移 0036）

新增 apps.asr_model_id（可空）及索引。仅托管的 cascade-api 应用可绑定启用的 ASR 目录模型；GET /api/me/apps/available-api-asr-models 返回可选择的模型，AppInput/AppEdit/AppView 返回/接受 asr_model_id。旧客户端省略字段保留绑定；显式 null 恢复本地 ASR，切换流水线清除不兼容绑定。模型引用统计含 ASR，Provider 计数按应用去重；禁止删除或改变已引用模型的 kind。降级 0036 停用远程 ASR 应用，防止无意切换本地识别。

运行时：客户端只持有 Application API Key。Gateway 固定 LLM 与 ASR 两个独立目录绑定和版本；每次 session.update 附加独立的短期签名 ASR proof，Native Head 验签并将绑定固定在该会话内。Gateway 等待 Native 从真实 runtime_config 返回匹配的内部 ASR 路由确认后才放行其他输入；旧版 Head 或错误配置拒绝会话，不会偷偷走本地 ASR。Proof 和确认字段不返回给客户端。密钥轮换、停用和版本变化使旧绑定/会话失效。

ASR Worker 独立 CPU 容器 asr-api，使用内部 Unix socket，独立私有解析接口 /internal/omniduplex/api-asr/resolve（不进入公开 OpenAPI、公开 nginx 不转发）及独立 resolver token；复用 Provider/Model 数据库加密凭据，模型密钥优先，无明文客户端配置。每个语音轮次重新解析精确版本。首版适配 SiliconFlow、vLLM、Xinference 的官方 multipart /audio/transcriptions；千问实时协议、MiniMax 未接入，DeepSeek 不在 ASR 支持范围。目录类型 asr 不是模型真实能力认证。

Native 在提交已归一化的 16kHz 单声道 float32 PCM 时执行整段识别，Worker 转换为 PCM16 WAV（最多 30 秒），调用供应商官方 ASR API（15 秒请求上限、最大 4 个并发、限长、无重定向/自动重试、不读取环境代理）；结果接既有 Response Judge → API LLM → TTS。文本轮次不调用 ASR。远程失败或空结果不回退本地 ASR；会话 epoch 改变、关闭或配置失效不得提交迟到结果；Worker 取消断开的内部请求。远程识别不是流式识别，本地 ASR 仍需运行以服务未绑定的应用，不承诺减少显存。现有 Stage0 GPU ASR 耗时统计不代表远程识别耗时，远程阶段端到端计时/ASR 探测及实机语音测试仍待完成。选择远程 ASR 意味着应用提交的语音发送给所配置的服务，供应商数据政策另行适用。

部署须先迁移 Console、升级匹配的 Native 镜像并排空服务。Console 配置 OD_API_ASR_ENABLED=true、OD_API_ASR_RESOLVE_TOKEN（随机 32-256 字符，与 LLM resolver token / route secret 不同），保留原 dynamic API Head 设置。同主机使用 --provider-resolver-host，私有 resolver 路径为 /internal/omniduplex/api-asr/resolve。Native .env.unified 中配置 OMNI_ASR_API_RESOLVE_URL 和 OMNI_ASR_API_RESOLVE_TOKEN（后者与 Console ASR token 相同）；执行 stages.sh 前显式 export OMNI_ASR_API_ENABLED=1，启停/重启/verify 时使用相同值。开关变更需要协调 stop/start，不得混用旧 Head。供应商 API Key 仍只在数据库管理，不进入环境变量。支持独立 restart asr-api，不重启 GPU 模型。现有 Console 的 Stage Control 未扩展 asr-api 监控/操作，暂用脚本维护。

本轮新增后端 HTTP 契约、模拟官方 multipart/私有 resolver、请求取消、路由确认、密钥轮换及生命周期回归测试。Native pinned patch/容器、真实供应商识别和语音整链路待部署验证。未调整任何 UI 页面/布局/组件/视觉基线，新增模型选择须先原型设计并审核。

## API ASR 性能与 CPU Worker 运维（待验证）

远程 ASR 识别在 Native 提交边界以 perf_counter 记录开始和完成，清除客户端可能传入的私有计时字段；只有已验证的远程语音轮次才能进入 Judge。每个请求的 StageTiming 以 ASR 开始为统一原点，Stage 0 记录 omni_api_asr_completed 与 omni_api_asr_total_ms，后续 Judge/LLM/Talker/Code2Wav 延续同一时钟基准。该耗时包括 Head→UDS Worker、私有 resolver、音频转换、供应商请求及返回，不是纯供应商推理时间；整段转录的首输出与末输出同为转录完成，不是流式首字。请求级 trace whitelist 与 Gateway 合并保留有类型且有限的观测，不保存音频或转录正文。现有 PostgreSQL JSON trace 字段直接兼容，无新迁移。失败/空识别、未形成响应的轮次可能没有响应 trace，不能据此推算成功率或完整用量。TTFT/TTFA 仍使用 Gateway 原有输入关联口径。

Monitor 的 Snapshot 新增可空 api_asr_worker（Replica 列表），仅在 cascade_judge_api 存在该独立 CPU 容器时上报；与原 GPU stage 顺序/编号和 GPU 显存归属分离，保留旧 Monitor 兼容。管理员可通过现有 Stage Operations 和 Stage Logs API 选择 service=asr-api，不新增 UI。仍要求部署配置的 Agent、维护暂停与 Gateway 排空、明确确认、当前容器 ID/启动代次和操作幂等；日志仍限长且审计，不持久化日志内容。Agent 独立重启前确认 Head 标签启用 API ASR、唯一运行中的 Worker 健康且 Head 实际能访问其 UDS；重启后须确认同一容器的新启动代次、Head 未变化且 UDS 健康。不依赖 GPU StagePool 注册日志，不重启 Head 或 GPU 模型。service_routable 在此仅代表 CPU Worker transport 就绪，不代表供应商凭据或实际识别已通过。基线不健康或容器退出仍需管理员使用主机脚本人工恢复，不盲目自动重启；不开放 API cascade 滚动重启。需同步升级 Native、Console、Monitor 和 Stage Control Agent。

新增 CPU 时钟/metadata、Gateway trace、Monitor inventory、Stage Control Agent 及维护保护测试；旧 GPU 阶段不受影响。真实 ASR 模型转录-only 探测、失败/无响应轮次独立 ASR 统计、实时流式识别及实机验收仍待完成。新增 ASR 页面、控制按钮和指标显示仍必须先提交原型获批，本次未改 UI 组件、页面、样式及视觉基线。

## API ASR 独立识别探测与响应无关统计（待验证，迁移 0037）

管理员沿用 POST /api/admin/providers/{provider_id}/models/{model_id}/probes，mode=asr、confirm=true、唯一 id、audio_pcm16（base64 的 16kHz 单声道 little-endian PCM16，0.25–10 秒、非全零）、expected_text（已知测试参考文本，1–256 字符）。只允许启用的托管 ASR 目录模型；不得把 LLM 目录项当 ASR。管理员明确确认音频会发送给所选供应商，请使用无个人隐私的已知测试短句，不上传真实生产通话。复用原 Provider probe 维护暂停/排空、共享互斥、冷却、幂等、审计及模型版本失效机制。诊断不创建 Gateway 生产会话、不产生 LLM/Judge/TTS 请求，也不计入生产用量。

Console 从固定的 managed API Head 地址派生私有 POST /internal/omniduplex/api-asr/probe，使用短期签名 ASR route proof 及独立 HMAC 域绑定精确请求正文；Head 验签、限长、单并发、短期一次性 proof、防重放、断开取消，无重定向或自动重试，再调用真实 asr-api UDS /transcribe（每次重新解析精确版本、沿用数据库加密凭据）。只接受内部配置的 Head，不能由浏览器选择任意网络地址；禁止公网反代此内部路径，跨主机使用受保护网络及 TLS。输出只含固定 code 与 total_ms，不保存或返回录音、参考文本、转录正文或原始错误。NFKC+casefold 后只保留字母/数字/组合标记做严格等值判断；ok 是单条测试成功，不是 ASR 准确率认证。asr_mismatch、asr_empty、asr_failed、timeout 明确区分，first_output_ms 为空（非流式）。结果持久化到原 provider_model_probes（每模型/能力最新记录）；凭据/版本变化旧结果 stale。Console 需可达已启用 OMNI_ASR_API_ENABLED=1 的匹配 Head 私有 HTTP 路径。

0037 在 realtime_sessions 固定 asr_provider_id / asr_provider_model_id / asr_upstream_model，新增 provider_asr_samples（会话级盐化 attempt ID，状态、可选盐化 input_ref、首次观测时间、有限毫秒耗时）。Native 在提交的远程识别边界发送无正文的内部 lifecycle observation（开始 unknown，结束 succeeded/empty/failed/cancelled）；Gateway 仅对已确认 ASR 路由的连接采信，拦截内部事件不返回客户端或 MCP，独立队列持久化，唯一键和条件 UPSERT 防重复及迟到开始覆盖终态。没有观测到结束保留 unknown，不能当成成功或失败；晚到/因 epoch 变化不再用于生成的识别成功仍属于 ASR 成功，不代表助手已回复。只统计观察到的尝试，不保证捕获所有断开、进程异常或写入失败请求。时延为真实 Head-to-Worker 识别往返，包含凭据解析/转换/供应商通信，不是供应商 GPU compute 时间。会话保留策略级联清理这些记录。

管理员 GET /api/admin/providers/{provider_id}/asr-usage 支持 UTC start/end（含首尾最多 31 天）、历史 model_id、app_id、key_id；返回各状态请求数、有效成功耗时样本数、平均成功识别时延、按历史 ASR 模型分组，以及 ended_without_response_trace（已结束会话中已知 input_ref 但没有匹配的持久化 response trace）。后者只是观测到的关联缺失，不能直接认定 Judge 拒绝、无语音回复或用户输入未识别。普通用户/管理员按原会话可见性规则 GET /api/me/sessions/{session_id}/asr-calls（分页，每页10条）查看自己的识别尝试及是否有已关联 response trace；无法关联输入的返回 null。旧数据不反推归属，缺测耗时不填 0；ASR 与 LLM Token 账本独立。升级迁移 0037 及 Native/Console 匹配版本。旧 Native 不会发此观测，旧 Console 不应接入新 Native 的内部观测；先升级 Console 再重启匹配 Head。

新增签名防重放/篡改、输入/结果限长、转录-only、权限、维护保护、幂等、凭据变化、Gateway 内部事件过滤、失败/取消/未知状态、历史模型归属、去重、跨租户及保留清理回归测试。真实录音与供应商实机探测、流式 ASR、其余供应商账务集成仍待完成。本轮未改变 UI 页面、布局、组件、样式或视觉基线，UI 必须先提交原型获批。
