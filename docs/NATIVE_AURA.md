# Native AURA 2 (experimental)

AURA uses the pinned upstream vLLM-Omni `aura_omni` pipeline and the same
`omniduplex:0.34.0-native` image as the other native profiles. No old AURA
fork or separate gateway image is needed. The four stages are:

`Qwen3-ASR-1.7B -> AURA_2 (Silent/Respond + LLM) -> Qwen3-TTS Talker -> Code2Wav`

There is no independent Response Judge. The original legacy AURA deployment
remains separate for rollback. The new profile does not promise compatibility
with legacy fork-only behavior.

## Start

On the build host, update the repository and rebuild/push the shared image.
On the deployment host, update the repository, stop the active pipeline
explicitly, and pull the new image.

```sh
git pull
PUSH=1 sh scripts/pipeline.sh build
# On the deployment host:
git pull
sh scripts/pipeline.sh aura config
sh scripts/pipeline.sh aura pull
sh scripts/pipeline.sh aura start
sh scripts/pipeline.sh aura logs
sh scripts/pipeline.sh aura verify
```

If starting with a fresh cache, download the three models first. The existing
`.env.unified` supplies the image, GPU, cache and port settings. Use
`HF_HUB_OFFLINE=0` only if an online model download is intended.

The new `deploy/native/aura.yaml` is adapted from the pinned upstream
`aura_omni_v2.yaml`, with conservative single L20 budgets (0.14/0.55/0.12/0.12),
16K Thinker context, eager execution, one session and disabled Thinker hybrid
prefix reuse. These are starting values, not qualified memory measurements.
The same native WebUI reads `deploy/native/aura.json` via Nginx.

## Scope and acceptance

* The unified image makes AURA video input optional. Audio-only, video-only
  and mixed input are accepted; empty appends are rejected. WebUI attaches
  real camera frames only when available. Typed input bypasses ASR using
  conversation.item.create + response.create. Choose text-only input to
  disable microphone capture. No fake camera frames are injected.
* The WebUI sends native semantic/server VAD, barge-in, playback ACK,
  instructions and TTS parameters, not old fork-specific interruption fields.
  The shared output selector supports combined audio/text, audio-only, and
  text-only (no Talker/Code2Wav request). Audio-only suppresses assistant
  text at the Realtime projection boundary, preserving internal history,
  ASR transcription, function events and empty audio-transcript markers.
  Client Function Calling and server-side Streamable HTTP MCP share the
  native function-call protocol and tool coordinator. FC/ReAct use shared
  WebUI prompt policies and native tool continuation (not a separate parser).
  The client and server enforce 1–5 tool rounds; the last continuation
  removes tool declarations and cannot publish more function calls. The WebUI shares the native Cascade ASR,
  Smart Turn, prompt, temperature/max-token fields, TTS and adaptive PCM
  playback settings, plus the native performance panel. AURA's four-stage
  topology is labeled ASR / AURA LLM / Talker / Code2Wav. Missing server
  observations remain unavailable; no inferred stage timing is fabricated.
  The image patches the pinned upstream AURA Plugin to apply temperature,
  max_tokens, top_p, top_k and min_p to the AURA stage only; two-token
  streaming requires presence_penalty=0 and repetition_penalty=1. The shared
  history control sends aura_history_turns (blank uses upstream default;
  zero retains no prior user rounds; current tool exchanges stay together).
  Both overlap policies use the shared runtime and ACK gate. Text-only
  bypasses downstream synthesis; validate that no codec requests are launched.
  Stage observations share Cascade's monotonic request-local metrics and
  codec observations; the OTLP HTTP exporter is opt-in with
  OMNI_OTEL_ENABLED=1 and OTEL_EXPORTER_OTLP_ENDPOINT. Root/stage spans and
  metrics carry the AURA pipeline label; MCP RPC spans use the shared
  exporter. Missing timings remain missing. Independent headless restart
  is outside this profile's acceptance. All new behavior needs GPU acceptance.
* Check all four stages are ready, then use two distinct real audio/video
  turns; confirm input transcript, respond/silent behavior, assistant text
  and PCM, interruption, playback acknowledgement and cleanup on close.
  Measure actual memory and TTFT/TTFA. Test a function result follow-up
  separately, including text-only tool continuation, zero/two history rounds,
  configured sampling and two turns committed during listen_only playback.
  Verify typed input with both output modes and mixed speech/text history,
  including a tool-result follow-up. Confirm no ASR request for typed input.
  Verify camera-off and camera hot switch, audio-only wire events, mixed
  client/server tool batches in FC and ReAct, tool limit 1/5, cancellation,
  and stage metrics/OTLP collector receipt. Do not mark completed solely
  from a successful image build.
* AURA's model license is CC BY-NC 4.0; commercial use requires appropriate
  authorization. Review the model card before deployment.

Status: pending real deployment validation.
