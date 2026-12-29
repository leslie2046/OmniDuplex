# Native AURA 2 (experimental)

AURA uses the pinned upstream vLLM-Omni `aura_omni` pipeline and the same
`testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native` image as the other native profiles. No old AURA
fork or separate gateway image is needed. The four stages are:

`Qwen3-ASR-1.7B -> AURA_2 (Silent/Respond + LLM) -> Qwen3-TTS Talker -> Code2Wav`

There is no independent Response Judge. The shared-image headless deployment is the only supported AURA deployment.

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
`.env.pipeline` supplies the image, GPU, cache and port settings. Use
`HF_HUB_OFFLINE=0` only if an online model download is intended.

The new `deploy/native/aura.yaml` is adapted from the pinned upstream
`aura_omni_v2.yaml`, with experimental single-L20 fixed KV cache budgets:
ASR 1 GiB, Thinker 2 GiB, and Talker 1 GiB. Fixed cache sizing addresses
observed zero-cache startup failures in Talker and ASR when using device-level
profiling on the shared GPU. Thinker retains a 16K context with a bounded
2048-token prefill batch, eager execution, one session and disabled hybrid
prefix reuse. Talker uses one sequence and a 512-token batch. Code2Wav
retains its 0.12 utilization setting (non-autoregressive audio decoding).
These are starting values, not total VRAM budgets or qualified memory
measurements; verify all four stages and actual 16K context capacity on GPU.
The same native WebUI reads `deploy/native/aura.json` via Nginx.

## Independent Stage deployment

The `aura` entry launches the headless deployment. No separate Judge is created.

Start or manage the independent stages normally:

```sh
sh scripts/pipeline.sh aura config
sh scripts/pipeline.sh aura pull
sh scripts/pipeline.sh aura start
sh scripts/pipeline.sh aura ps
sh scripts/pipeline.sh aura verify
```

The native head manages Stage 0 ASR, Stage 1 AURA (service `llm`, alias `aura`),
Stage 2 Talker, and Stage 3 Code2Wav. Disconnect active sessions before
maintenance. Pull/recreate one worker at a time and wait for a fresh native
membership attachment:

```sh
sh scripts/pipeline.sh aura restart asr
sh scripts/pipeline.sh aura restart aura
sh scripts/pipeline.sh aura restart talker
sh scripts/pipeline.sh aura restart code2wav
sh scripts/pipeline.sh aura logs aura
sh scripts/pipeline.sh aura stop
```

Other workers must retain their container IDs. Head restart requires a full
coordinated stop/start, and live session continuity during worker restart
is not guaranteed. The GPU budgets are unchanged; verify free VRAM and fresh
attachment after every restart.

## TTS live parameters

In the native AURA or Cascade TTS settings, edit speaker/style/instructions
and click Apply to current session. The client sends a partial
`session.update` containing only `extra_body.tts_speaker`,
`tts_language` and `tts_instruct`. The server validates them and returns
the accepted values in `session.updated.session.tts_parameters`. The
UI reports confirmation only when all three match. New inference requests
use the updated values; already submitted requests and buffered audio are
unchanged. No model restart, MCP re-registration or history reset is needed.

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
  OMNI_OTEL_ENABLED=1 and OTEL_EXPORTER_OTLP_ENDPOINT. The external exporter is Logs-only; native StageTiming and Console
  performance data remain independent. See [OpenTelemetry Logs](OPENTELEMETRY.md).
  Missing timings remain missing. Headless stage restart and TTS
  live updates are implemented and await real deployment validation.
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
  and stage metrics/OTLP collector receipt. Check live voice changes with a
  second response on the same session, then restart each model worker and
  verify fresh membership, unchanged other container IDs, and two subsequent
  successful turns. Do not mark completed solely
  from a successful image build.
* AURA's model license is CC BY-NC 4.0; commercial use requires appropriate
  authorization. Review the model card before deployment.

Deployment/acceptance status: [OmniDuplex Development](https://github.com/users/leslie2046/projects/1). The checks above define the required real deployment evidence.
