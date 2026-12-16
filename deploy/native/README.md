# Native migration (experimental)
One image derived from official vLLM-Omni v0.34.0, with a pinned upstream Python package update and targeted compatibility patches for listen_only and shared-GPU headless initialization. The native profiles share one image; AURA uses independent headless stages and MiniCPM-o uses the unified end-to-end deployment.

MiniCPM-o uses the existing L20 profile and official duplex plugin. Cascade is a candidate external pipeline (ASR -> Response Judge -> text Qwen3 -> Talker -> Code2Wav) defined independently in `omniduplex_native.topology` using native StagePipelineConfig contracts; it is NOT a verified production deployment. The old Pipecat gateway is not used in this path.

The pinned source commit 06a28821a7f72bdb436c3df656b10f67fded0846 has no engine/duplex/response_judge.py. The latest documentation describes a judge integration, but it must not be assumed available in the pinned image. The unmodified release package is insufficient for the judged profile; the default build installs a pinned newer upstream package and checks its interfaces. No replacement judge or fake stage is supplied.

Build on build host (no separate vLLM-Omni checkout or base build needed):

```sh
cp -n .env.pipeline.example .env.pipeline
PUSH=1 sh scripts/pipeline.sh build
```

Defaults: `OMNI_BASE_IMAGE=vllm/vllm-omni:v0.34.0`, `OMNI_SOURCE_COMMIT=01f5a2e29a4b5ee3717a152122e33ae645950a97`, `IMAGE_TAG=0.34.0-native`. Override them as shell environment variables. The build fetches the pinned upstream archive and installs only the vLLM-Omni Python package using `--no-deps`; it deliberately does not update the vLLM/CUDA/PyTorch stack. Set `OMNI_SOURCE_COMMIT=""` explicitly to keep the package already in a compatible base image. For example, a prevalidated upstream development image can be used that way. The source SHA is recorded in the image label. A full SHA pins source, not the base image digest or isolated packaging tools; use a digest-qualified base reference for stronger reproducibility. The build and pre-push checks import the actual bridge, judge and tool APIs and validate pipeline registration. They do not prove GPU/runtime compatibility. Missing or incompatible dependencies must be resolved explicitly rather than automatically upgrading the inference stack.
Inference host: copy the env file, set OMNI_IMAGE, `sh scripts/pipeline.sh e2e pull`, then `sh scripts/pipeline.sh e2e start`. Stop legacy GPU workloads first. WebUI port defaults to 18081 to avoid collisions. Select MiniCPM-o in the shared WebUI.

Cascade is for integration work only. Set OMNI_EXPERIMENTAL_CASCADE=1 in .env.pipeline before starting. Official Smart Turn is a runtime/session policy, not a custom gateway. Capability negotiation, stage model loading, data plane, context, Smart Turn and actual audio output all require GPU smoke tests. FC/ReAct, external LLM and dynamic MCP are not claimed supported by the candidate.

The unified WebUI reads `/native-profile.json` from Nginx and locks selection to the deployed model. Native Cascade registers client Function tools and server-side MCP declarations in `session.update.tools` and handles native Realtime `response.function_call_arguments.*`, `function_call_output`, settlement and `response.create` continuation. The upstream model/plugin must advertise `tool_mode=declared` and `function_call_output_continuation=client_response_create`; a legacy image will reject these tools. Choose FC for direct tool calling or ReAct for stepwise planning over **the same upstream FC wire protocol**, deliberately not raw Action/Observation text (which could leak to speech). Both depend on the new Qwen3 JSON-tag completion adapter; this compatibility is **not GPU-validated**. Head discovers and executes MCP tools over Streamable HTTP. Only allow trusted clients on a controlled network because Head can reach internal endpoints. Run `sh scripts/_unified.sh check` inside the deployment environment before starting Cascade.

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
OMNI_WHEEL=wheels/<exact-vllm_omni-wheel-filename>.whl PUSH=1 sh scripts/pipeline.sh build
```

A supplied wheel takes precedence over online source installation. Wheel files are ignored by Git and mounted from the build context, not copied into an image layer. The wheel install uses no runtime dependencies and does not download the source archive. Wheel creation may need packaging dependencies; fully offline creation requires them to be cached. With no wheel, the pinned online archive remains the default; set `OMNI_SOURCE_COMMIT=""` to retain the base package. All modes must pass the same native compatibility checks. A plain v0.34.0 package is not expected to pass the judged-pipeline check.

## Native distributed stage deployment

The distributed deployment uses the upstream CLI: a head with `--stage-id none`, and independent workers with `--headless --stage-id N`. Native master registration, coordinator heartbeats, dynamic replica membership and stage connectors are retained. Compose and lifecycle scripts are project-owned; the Cascade pipeline and compatibility patches remain project extensions.

```sh
sh scripts/pipeline.sh cascade_judge_9b start
sh scripts/pipeline.sh cascade_judge_9b restart llm
sh scripts/pipeline.sh cascade_judge_9b verify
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

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

## API ASR 性能与 CPU Worker 运维（待验证）

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

## API ASR 独立识别探测与响应无关统计（待验证，迁移 0037）

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。

详见 [console/backend/README.md](../../console/backend/README.md)。