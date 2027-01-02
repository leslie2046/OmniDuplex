# Native Runtime build and deployment
The Native image uses the official `vllm/vllm-omni:v0.36.0` stack with OmniDuplex compatibility patches. The native profiles share one image; Cascade uses independent headless stages and MiniCPM-o uses the unified end-to-end deployment.

MiniCPM-o 4.5 uses the existing L20 profile and official duplex plugin. Cascade is a candidate external pipeline (ASR -> Response Judge -> text Qwen3 -> Talker -> Code2Wav) defined independently in `omniduplex_native.topology` using native StagePipelineConfig contracts; it is NOT a verified production deployment. The old Pipecat gateway is not used in this path.

## Runtime compatibility

- [v0.36.0](https://github.com/vllm-project/vllm-omni/releases/tag/v0.36.0) uses Model Runner V2 and removes the `/v1/duplex` alias. The Native upstream connection already uses `/v1/realtime?duplex=1&autostart=0`. Rebuild the Head and workers together. Do not mix versions.
- [MiniCPM-o 5.5](https://github.com/vllm-project/vllm-omni/blob/v0.36.0/vllm_omni/deploy/minicpmo_5_5.yaml) is experimental. Its default audio duplex pipeline places the Thinker on GPU 0 and Talker/Code2Wav on GPU 1. The image check resolves `minicpmo_5_5_audio` without loading weights. The single-GPU 4.5 deployment and application binding remain unchanged. A 5.5 deployment needs its own resource budget, model declaration and GPU validation of voice, playback, interruption and history.
- [Qwen3-TTS CustomVoice](https://github.com/vllm-project/vllm-omni/pull/9799) supports progressive text within one request. The previous [source override](https://github.com/vllm-project/vllm-omni/tree/01f5a2e29a4b5ee3717a152122e33ae645950a97) already had the incremental interfaces. The local bridge opens `input_stream`, then sends `TextInputUpdate` through `append_text`, including a final update. The [external WebSocket path](../../docs/API_TTS.md) uses a separately deployed service. Upgrading the Native image cannot upgrade that service. Measure first playable audio before LLM completion, EOF, cancellation and next-turn isolation on each path.

## Build

Build on build host (no separate vLLM-Omni checkout or base build needed):

```sh
cp -n .env.build.example .env.build
PUSH=0 sh scripts/pipeline.sh build
```

The wrapper and Dockerfile use the official release with `OMNI_SOURCE_COMMIT` empty. The default output tag is `0.36.0-native`. Shell overrides take precedence over `.env.build`. CI tests the release source at `OMNI_RELEASE_COMMIT`. Optional source and wheel overrides install with `--no-deps` and must match the 0.36.0 stack. Clear stale overrides before upgrading, including any local `omniduplex-base:native` reference. See the [migration steps](../../docs/DEPLOYMENT.md#2-构建镜像).

Inference host: copy the env file, set OMNI_IMAGE, `sh scripts/pipeline.sh e2e pull`, then `sh scripts/pipeline.sh e2e start`. Stop legacy GPU workloads first. WebUI port defaults to 18081 to avoid collisions. Select MiniCPM-o in the shared WebUI.

For Cascade, use [the deployment guide](../../docs/DEPLOYMENT.md) and its current pipeline profiles. The public launcher selects the native topology. Build-time imports and registration checks do not verify GPU model loading, true audio playback, cancellation, or shared capacity; use the [validation matrix](../../docs/VALIDATION.md#20-验证矩阵) before release.

## Optional local wheel installation
Reuse an existing upstream checkout on the build host. Use a separate detached worktree so existing branches are not changed. Build the wheel inside the same official CUDA base for matching Python and platform metadata.

```sh
git -C ~/vllm-omni fetch upstream tag v0.36.0
git -C ~/vllm-omni worktree add --detach ~/vllm-omni-wheel-036 5bbcefc8c974816cc599f1b8e336c6ea8a45eeb4
cd ~/OmniDuplex
mkdir -p wheels
docker run --rm --entrypoint sh \
  -v "$HOME/vllm-omni-wheel-036:/src:ro" \
  -v "$PWD/wheels:/out" \
  vllm/vllm-omni:v0.36.0 -c 'export VLLM_OMNI_TARGET_DEVICE=cuda VLLM_OMNI_VERSION_OVERRIDE=0.36.0+g5bbcefc8c974816cc599f1b8e336c6ea8a45eeb4; cp -a /src /tmp/omni-src; cd /tmp/omni-src; uv build --wheel --out-dir /out'
```

Select the exact wheel filename printed by `ls wheels/*.whl`:
```sh
OMNI_WHEEL=wheels/<exact-vllm_omni-wheel-filename>.whl PUSH=1 sh scripts/pipeline.sh build
```

A supplied wheel takes precedence over online source installation. Wheel files are ignored by Git and mounted from the build context, not copied into an image layer. The wheel install uses no runtime dependencies and does not download the source archive. Wheel creation may need packaging dependencies; fully offline creation requires them to be cached. Without a wheel, explicitly supplying the full source commit selects the pinned archive; an empty `OMNI_SOURCE_COMMIT` retains the prepared base package. All modes must pass the same native compatibility checks.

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
`pipeline.sh <profile> stop` / `start` cycle. Head and each GPU stage have their own
directory in the volume. Both API and local LLM profiles reuse the directories
for their common stages. The remote API worker uses no vLLM cache.

For an existing deployment, stop and start the current profile once with the
updated Compose file to apply the mount. The first start with the volume
populates the cache. Later starts can reuse compatible artifacts. A Compose
`down --volumes` removes the volume.

The original distributed deployment already uses native CLI flags; pulling these cleanup changes does not itself require restarting running containers. Rebuild the image when changing installed Python code.

### 并发上限配置目录权限

容量覆盖仍保存在本部署 checkout 的 `deploy/native/capacity-state/`，不查询 Console 数据库。
运行 UID0 且移除全部 Linux capabilities 的 Node Agent 无法向普通宿主用户创建的 0755 目录写文件，即使 bind 表示 RW。新脚本在显式 `agent start`、`agent upgrade`、`agent restart` 前准备此专用目录；现有部署可仅执行 `sh scripts/pipeline.sh agent prepare-capacity`（不重启 Agent、Stage 或 Pipeline）。准备使用同一 Agent 镜像中的临时无网络容器，只映射该专用目录和只读准备脚本，不映射 Docker socket；仅临时 CHOWN 权限，不增加常驻 Agent 的 capabilities。目录归 Agent 实际 UID/GID，0755 保留宿主脚本路径查询、仅属主可写；已存在的普通单链接项目 JSON 保留字节，归同一属主并限制为0600，非合规链接或其它数据不递归修改。Native 运行时保持只读挂载。迁移部署目录或主机时先以具有记录读取权限的备份流程备份原记录，再执行此准备命令。若采用 rootless Docker/user namespace，请确认实际 UID 映射并在失败时人工核实，不使用 chmod 777。

只读检查（从仓库根目录）：`stat -c '%u:%g %a' deploy/native/capacity-state`；在 Agent 容器内用 `os.access('/capacity-state', os.W_OK | os.X_OK)` 验证写入权限而不创建文件。保存错误时先刷新确认启动配置，不自动重试、不中断当前会话、不触发重启。


## 托管 API ASR 与 CPU Worker

模型、流式识别、连接生命周期及验证以 [API ASR](../../docs/API_ASR.md) 为准；管理接口、探测与统计见 [Console 后端](../../console/backend/README.md)。

### Node Agent 宿主机资源

以 `pipeline.sh agent start` 启动。默认仅挂载宿主 /proc/stat、/proc/meminfo、/proc/cpuinfo 与 checkout/cache 所在文件系统的空探针目录（均只读）。若需独立数据盘，先创建挂载点下空目录，例如 `mkdir -p /data/.omniduplex-monitor`，确认 `mountpoint /data`，再在每次 agent 命令前 export NODE_AGENT_STORAGE_PROBE_DIR=/data/.omniduplex-monitor。缺失、非空或未实际挂载则不显示存储。直接执行 Compose 配置检查无需新增变量；未使用脚本时默认绑定无数据的 /dev/null，存储关闭；仅采用经脚本核对的真实目录采样。不要将业务文件目录或整盘映射为探针。保留 agent-state volume 维持主机身份；新节点不得复制此 volume。仅升级 Console API/Web 与 Node Agent，先执行数据库迁移0050；回滚0050只删除新宿主机历史表及绑定，不删除 GPU 历史。旧 Agent 不上报宿主机指标但原功能保持。真实 Docker 挂载和实际 GPU 主机需上线前实机验证。
