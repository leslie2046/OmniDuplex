# Native migration (experimental)
One image derived from official vLLM-Omni v0.34.0, no upstream source patches. Existing deployments stay intact.

MiniCPM-o uses the existing L20 profile and official duplex plugin. Cascade is a candidate external pipeline (ASR -> text Qwen3 -> Talker -> Code2Wav) derived from the upstream AURA topology; it is NOT a verified production deployment. The old Pipecat gateway is not used in this path.

The pinned source commit 06a28821a7f72bdb436c3df656b10f67fded0846 has no engine/duplex/response_judge.py. The latest documentation describes a judge integration, but it must not be assumed available in the pinned image. The judged profile is intentionally blocked until the compatible upstream implementation and bridge are verified. No replacement judge or fake stage is supplied.

Build on build host: copy .env.unified.example to .env.unified; PUSH=1 sh scripts/unified.sh build.
Inference host: copy the env file, set OMNI_IMAGE, sh scripts/unified.sh pull, then sh scripts/unified.sh start minicpmo. Stop legacy GPU workloads first. WebUI port defaults to 18081 to avoid collisions. Select MiniCPM-o in the shared WebUI. No legacy MCP relay in this deployment.

Cascade is for integration work only. Set OMNI_EXPERIMENTAL_CASCADE=1 in .env.unified before starting. Official Smart Turn is a runtime/session policy, not a custom gateway. Capability negotiation, stage model loading, data plane, context, Smart Turn and actual audio output all require GPU smoke tests. FC/ReAct, external LLM and dynamic MCP are not claimed supported by the candidate.

The unified WebUI reads `/native-profile.json` from Nginx and locks selection to the deployed model. The experimental cascade currently exposes only voice interaction and prompt settings; its judge and tool integration are not implemented. Run `sh scripts/unified.sh check` inside the deployment environment before starting Cascade.

## Judged pipeline and experimental FC
Requires an upstream base image with the Judge and tool APIs inspected at source commit 01f5a2e29a4b5ee3717a152122e33ae645950a97. The old v0.34.0 image is insufficient. Set OMNI_BASE_IMAGE explicitly before build; no newer image tag is assumed. Both plain and judged pipelines preserve the upstream internal stage role "aura" for its stage layout; actual LLM weights are Qwen3-1.7B, not AURA. The native FC candidate uses upstream AURA XML tool formatting, not the Qwen3 Hermes parser. Browser MCP direct transport only; CORS proxy not migrated. ReAct is not yet implemented. Judge uses current transcript only. All require runtime validation.
