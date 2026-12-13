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

* The pinned upstream AURA Plugin advertises required video input; turn on a
  real camera in WebUI. Pure audio-only operation and generic typed-text turns
  are not claimed. No fake camera frames are injected.
* The WebUI sends native semantic/server VAD, barge-in, playback ACK,
  instructions and TTS parameters, not old fork-specific interruption fields.
  Initial scope is combined audio/text output. Client tool declarations and
  result continuation use the upstream capability contract; actual tool
  execution must be validated. The WebUI shares the native Cascade ASR,
  Smart Turn, prompt, temperature/max-token fields, TTS and adaptive PCM
  playback settings, plus the native performance panel. AURA's four-stage
  topology is labeled ASR / AURA LLM / Talker / Code2Wav. Missing server
  observations remain unavailable; no inferred stage timing is fabricated.
  Temperature and max-token changes are requests to the native session;
  actual effect requires validation. Additional sampling knobs, history
  limits, output modality selection and listen_only remain disabled for
  AURA until their runtime semantics are verified. Cascade-specific MCP,
  ReAct, OTEL and independent headless restart remain outside this profile's
  acceptance.
* Check all four stages are ready, then use two distinct real audio/video
  turns; confirm input transcript, respond/silent behavior, assistant text
  and PCM, interruption, playback acknowledgement and cleanup on close.
  Measure actual memory and TTFT/TTFA. Test a function result follow-up
  separately. Do not mark completed solely from a successful image build.
* AURA's model license is CC BY-NC 4.0; commercial use requires appropriate
  authorization. Review the model card before deployment.

Status: pending real deployment validation.
