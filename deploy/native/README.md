# Native migration (experimental)
One image derived from official vLLM-Omni v0.34.0, with a pinned upstream Python package update and no upstream source patches. Existing deployments stay intact.

MiniCPM-o uses the existing L20 profile and official duplex plugin. Cascade is a candidate external pipeline (ASR -> text Qwen3 -> Talker -> Code2Wav) defined independently in `omniduplex_native.topology` using native StagePipelineConfig contracts; it is NOT a verified production deployment. The old Pipecat gateway is not used in this path.

The pinned source commit 06a28821a7f72bdb436c3df656b10f67fded0846 has no engine/duplex/response_judge.py. The latest documentation describes a judge integration, but it must not be assumed available in the pinned image. The unmodified release package is insufficient for the judged profile; the default build installs a pinned newer upstream package and checks its interfaces. No replacement judge or fake stage is supplied.

Build on build host (no separate vLLM-Omni checkout or base build needed):

```sh
cp -n .env.unified.example .env.unified
PUSH=1 sh scripts/unified.sh build
```

Defaults: `OMNI_BASE_IMAGE=vllm/vllm-omni:v0.34.0`, `OMNI_SOURCE_COMMIT=01f5a2e29a4b5ee3717a152122e33ae645950a97`, `IMAGE_TAG=0.34.0-native3`. Override them as shell environment variables. The build fetches the pinned upstream archive and installs only the vLLM-Omni Python package using `--no-deps`; it deliberately does not update the vLLM/CUDA/PyTorch stack. Set `OMNI_SOURCE_COMMIT=""` explicitly to keep the package already in a compatible base image. For example, a prevalidated upstream development image can be used that way. The source SHA is recorded in the image label. A full SHA pins source, not the base image digest or isolated packaging tools; use a digest-qualified base reference for stronger reproducibility. The build and pre-push checks import the actual bridge, judge and tool APIs and validate pipeline registration. They do not prove GPU/runtime compatibility. Missing or incompatible dependencies must be resolved explicitly rather than automatically upgrading the inference stack.
Inference host: copy the env file, set OMNI_IMAGE, sh scripts/unified.sh pull, then sh scripts/unified.sh start minicpmo. Stop legacy GPU workloads first. WebUI port defaults to 18081 to avoid collisions. Select MiniCPM-o in the shared WebUI. No legacy MCP relay in this deployment.

Cascade is for integration work only. Set OMNI_EXPERIMENTAL_CASCADE=1 in .env.unified before starting. Official Smart Turn is a runtime/session policy, not a custom gateway. Capability negotiation, stage model loading, data plane, context, Smart Turn and actual audio output all require GPU smoke tests. FC/ReAct, external LLM and dynamic MCP are not claimed supported by the candidate.

The unified WebUI reads `/native-profile.json` from Nginx and locks selection to the deployed model. Native Cascade registers browser-owned Function and MCP tools in `session.update.tools` and handles native Realtime `response.function_call_arguments.*`, `function_call_output`, settlement and `response.create` continuation. The upstream model/plugin must advertise `tool_mode=declared` and `function_call_output_continuation=client_response_create`; a legacy image will reject these tools. Choose FC for direct tool calling or ReAct for stepwise planning over **the same upstream FC wire protocol**, deliberately not raw Action/Observation text (which could leak to speech). Both depend on the experimental upstream AURA XML tool parser handling Qwen3 text-model output; this compatibility is **not GPU-validated**. Client MCP uses browser-direct Streamable HTTP/SSE and requires permissive CORS, without an MCP gateway. Registration errors block connection to avoid silently losing tools. Run `sh scripts/unified.sh check` inside the deployment environment before starting Cascade.

## Judged pipeline and experimental FC
Requires an upstream base image with the Judge and tool APIs inspected at source commit 01f5a2e29a4b5ee3717a152122e33ae645950a97. The old v0.34.0 image is insufficient. The default build installs that exact upstream source commit on the release base; no newer image tag is assumed. Both plain and judged pipelines now construct their own explicit topology without importing or cloning AURA pipeline templates. The internal role "aura" remains a temporary compatibility requirement of the inherited AuraDuplexPlugin, data plane, history, XML tool parser and bridges. Actual LLM weights are Qwen3-1.7B, not AURA. This is the first separation step, not a fully AURA-independent duplex implementation. The native FC candidate uses upstream AURA XML tool formatting, not the Qwen3 Hermes parser. Browser MCP direct transport only; CORS proxy not migrated. ReAct planning is now available via browser prompt policy and sequential tool rounds, not a separate server-side Action parser. Judge uses the current transcript plus the last adjacent committed spoken user/assistant pair (up to 256 characters per message), using the upstream judge_input callback. Tool followups/empty transcripts retain upstream fail-open behavior. This context depends on the upstream session history being visible to the bridge in the runtime process; verify in GPU integration. The new prompt is not the previously benchmarked prompt verbatim. All require runtime validation.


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
