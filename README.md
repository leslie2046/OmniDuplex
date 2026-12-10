# OmniDuplex

OmniDuplex is a self-hosted, full-duplex voice interaction project built on the native vLLM-Omni runtime and Realtime protocol. Its primary direction is a modular, fully cascaded ASR → LLM → TTS pipeline, with optional native Response Judge and Smart Turn. MiniCPM-o remains a separate native end-to-end backend for comparison.

## Roadmap

### Architecture and protocol principles

- **Native-first:** use vLLM-Omni's Duplex Runtime, Orchestrator, stage scheduling, model plugins, connectors and Realtime API. Extend through documented/native extension points rather than introducing a parallel runtime or a proprietary wire protocol.
- **Independent cascade:** no dependency on AURA-specific models, tokens, input buffers, parsers or plugins. The cascade must remain independently deployable.
- **Modular models:** ASR, Judge, LLM and TTS are independently configurable. Use model-native chat templates and tool parsers where applicable; avoid assuming one LLM family works with every checkpoint.
- **Unified deployment:** one backend image, separate deployment profiles, and one WebUI. Prefer upstream contributions when a missing generic capability requires upstream changes.

```mermaid
flowchart LR
    C[Realtime client] <--> R[Native vLLM-Omni Duplex Runtime]
    R --> A[Streaming ASR]
    A --> S[Native Smart Turn]
    S --> J{Response policy / optional native Judge}
    J -->|Respond| L[Streaming LLM]
    J -->|Listen| R
    L -->|Incremental text| T[Incremental TTS]
    T --> W[Code2Wav / streaming audio]
    W --> R
    L <-->|Tool calls and results via Realtime| C
    C <-->|Registered tools| M[MCP servers]
```

The diagram describes the target logical flow, not a new stage topology: Smart Turn, turn policy and interruption are runtime/session controls, and their execution must follow upstream semantics. Smart Turn need not consume ASR text or run as a separate pipeline stage.

### Development milestones

| ID | Capability | Target and acceptance criteria | Priority | Progress |
| --- | --- | --- | --- | --- |
| 0 | Native full-cascade architecture | ASR, optional Judge, LLM, Talker and Code2Wav run through native vLLM-Omni stages. No AURA-specific dependency in the cascade path. Model selection and resource budgets are configurable by deployment profile. | P0 | Startup verified (native4, 9B); regression pending |
| 1 | Standard Realtime protocol | Use upstream WebSocket session, input audio, conversation, response, cancellation, text/audio streaming and tool-call events. Session updates and errors follow the pinned upstream schema; no parallel proprietary protocol. Verify with native Realtime clients as well as WebUI. | P0 | Implemented baseline; protocol integration pending |
| 2 | Incremental streaming TTS | Forward stable, speakable LLM text segments to TTS before LLM generation completes, using native partial forwarding/streaming extension points. Synthesize and play consecutive chunks in order, without dropping or repeating text/audio. Distinguish LLM-to-TTS incremental synthesis from existing Talker-to-Code2Wav codec streaming. Test that first audio arrives before LLM completion on sufficiently long responses, and that cancellation stops queued and active audio. | P1 | Planned |
| 3 | Streaming ASR | Consume incoming audio incrementally and publish partial/final transcripts with native events. Reconcile revisions correctly and commit a final transcript exactly once per turn. Do not treat whole-utterance transcription after commit as streaming ASR. | P1 | Planned |
| 4 | Interruption and response policy | Support native Response Judge to decide whether to answer, with optional bounded dialogue context. Keep interruption/overlap handling distinct from response eligibility; use native cancellation and turn lifecycle semantics to prevent stale output. Verify genuine barge-in, unrelated speech, silence, continuation and rejected turns. | P1 | Partial: native Judge; interruption validation pending |
| 5 | Native Smart Turn | Integrate upstream Smart Turn with audio buffering and turn completion using native configuration and events. Verify pauses, incomplete sentences, natural end-of-turn and interaction with interruption and Judge. Do not introduce a replacement client-side turn detector. | P1 | Partial: native session policy; behavioral tests pending |
| 6 | Configurable TTS speaker and instructions | Expose supported speaker, language where applicable, and speaking-style instructions through standard session configuration or upstream-supported extension fields. Validate against the selected TTS model; updates apply to subsequent synthesis without restarting the backend. | P2 | Implemented: session fields + WebUI; GPU/hot-update validation pending |
| 7 | Configurable LLM system prompt | Expose session-level system instructions through the native Realtime session update mechanism. Preserve the prompt across turns and use the selected model's native chat template; verify updates take effect in subsequent responses. | P2 | Implemented: native template + session instructions; regression pending |
| 8 | Client tools and MCP | Register function schemas from the client using native Realtime tools; execute client-side tools and send native function-call outputs back for model continuation. Support client-side MCP server registration, tool discovery, schema conversion and invocation. Support multi-step tool use (FC/ReAct) through the same native event lifecycle; handle errors, cancellation and timeouts. Keep MCP credentials out of model prompts, and validate browser transport/CORS and trust boundaries. | P2 | Partial: client registry and FC lifecycle; native parser / MCP E2E pending |
| 9 | Pluggable models and inference parameters | Independently configure ASR, LLM, TTS and Judge checkpoints, quantization, GPU budgets and supported sampling parameters. Use model-native architecture resolution, chat templates and tool parsers. Expose supported session-level parameters without requiring a backend restart; deployment-level model changes may require a restart. Verify model switching without editing pipeline code for supported model families. | P0 | Partial: LLM tokenizer and sampling; broader model support pending |
| 10 | Multi-turn context and session management | Accept client-provided conversation history and business context through upstream-supported mechanisms. Enforce token budgets and trim complete dialogue turns while preserving system instructions and intact tool-call/result chains. Support session reset and reconcile interrupted assistant responses with actual playback progress when the protocol provides the necessary information. | P1 | Partial: token budget and complete-turn trim; context injection/playback reconciliation pending |
| 11 | Multimodal input and output controls | Negotiate supported input/output modalities using native Realtime capabilities. Support text and audio input, text-only/audio-only/combined output where supported, and image/video input for capable backends. Permit session-level modality changes where upstream supports them; reject unsupported combinations explicitly rather than pretending every pipeline supports every modality. | P2 | Partial: Cascade text/audio selection; capability and live-update tests pending |
| 14 | Streaming audio playback and interruption synchronization | Implement ordered continuous playback, bounded adaptive buffering, underrun detection and cancellation-aware queue management. On interruption or response cancellation, stop playback promptly and discard stale audio by response identity; coordinate browser/device AEC where available. Verify first-syllable continuity, playback latency, absence of gaps or duplicate chunks, and no stale audio after interruption. | P1 | Partial: codec DELTA and existing client queue; playback regression pending |

P0 establishes the architectural, protocol and model-configuration baseline. P1 delivers real streaming, turn-taking, context management and interruption-safe playback. P2 completes session configuration, modality controls and client-side extensibility. Roadmap IDs are stable; gaps indicate unselected proposals. Priorities indicate implementation order, not a claim of completion.

Progress labels distinguish implementation from verification. **Implemented** means the code path exists, not that all acceptance tests pass. **Partial** means outstanding scope; **Planned** means the core feature is not implemented.

### Current baseline and verification

- The standalone native Cascade and Cascade + Judge profiles have been introduced; the Qwen3.5-9B BF16 judged profile has been reported running on a single NVIDIA L20 (after local GPU budget adjustments).
- Startup and import checks do not establish end-to-end feature correctness. Full streaming ASR, incremental LLM-to-TTS synthesis, native turn control, tool continuation and cross-model compatibility require explicit integration tests.
- Track TTFT, TTFA, ASR partial/final latency, interruption-to-audio-stop latency, tool-call success rate and audio continuity. Record test conditions and distinguish first received audio from first audible playback.
- A milestone is complete only when its native protocol behavior and real audio interaction have been verified, including regression tests for the other supported profiles.

## Native unified backend

See [native deployment](deploy/native/README.md) for deployment details. The native profiles share one vLLM-Omni-based image.

```sh
# Use an existing configured .env.unified and native backend image.
# Stop the active profile before switching on the same GPU.
sh scripts/unified.sh stop
sh scripts/unified.sh start cascade_judge_9b
sh scripts/unified.sh logs
```

Other profiles: `cascade`, `cascade_judge`, and `minicpmo`. Check the deployment guide and local model cache before starting. The 9B profile is experimental and may require GPU budget adjustments.

## Legacy AURA deployment (rollback only)

Self-hosted AURA 2 full-duplex console with Qwen3-ASR and Qwen3-TTS served by vLLM-Omni.

### Quick start

Requires Linux, Docker Compose, NVIDIA Container Toolkit and a GPU. See the [L20 deployment guide](AURA2.md) for Docker and registry setup.

```sh
# For a fresh checkout without an existing .env
cp .env.example .env
sh scripts/aura-v2.sh prepare
sh scripts/aura-v2.sh start
sh scripts/aura-v2.sh logs
```

Open http://localhost:8080. For browser access from another machine, use SSH port forwarding, for example `ssh -L 8080:127.0.0.1:8080 user@server`, or use an authenticated HTTPS reverse proxy for microphone access.

In the legacy AURA deployment, Smart Turn controls automatic speech commits. AURA's Silent/Respond decision controls whether the session answers. Proactive visual turns can be enabled in session settings. The browser measures TTFT and TTFA from received Realtime events.
