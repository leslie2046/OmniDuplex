# OmniDuplex

OmniDuplex is a self-hosted, full-duplex voice interaction project built on the native vLLM-Omni runtime and Realtime protocol. Its primary direction is a modular, fully cascaded ASR → LLM → TTS pipeline, with optional native Response Judge and Smart Turn. MiniCPM-o remains a separate native end-to-end backend for comparison.

## Architecture

### Current implementation

```mermaid
flowchart TB
    subgraph Client["WebUI / Realtime client"]
        MIC["Microphone / text input"]
        PLAY["Text display / audio playback"]
        TOOLS["Client tools / MCP"]
    end
    subgraph Runtime["Native vLLM-Omni Duplex Runtime"]
        WS["Realtime WebSocket / session"]
        TURN["Smart Turn / overlap / cancellation"]
        ORCH["Native Duplex Orchestrator"]
        WS <--> ORCH
        TURN -.-> ORCH
    end
    subgraph Cascade["Local Cascade"]
        ASR["Qwen3-ASR-1.7B"]
        J{"Optional Response Judge"}
        LLM["Qwen3-1.7B / Qwen3.5-9B"]
        TTS["Qwen3-TTS Talker"]
        WAV["Code2Wav"]
        ASR --> J
        J -->|YES| LLM
        ASR -.->|Plain cascade| LLM
        LLM -->|Complete reply text| TTS
        TTS -->|Codec chunks| WAV
    end
    MIC --> WS
    WS <--> TOOLS
    ORCH -->|Committed audio| ASR
    ORCH -->|Text turn| LLM
    J -->|NO / listen| ORCH
    LLM -->|Text / tool events| ORCH
    WAV -->|Audio chunks| ORCH
    WS --> PLAY
```

Smart Turn and overlap policies are runtime/session controls, not extra inference stages. Plain cascade omits Judge. Text-only output can bypass TTS. MiniCPM-o is a separate native end-to-end comparison backend. The diagram shows implemented code paths; not every path is GPU-validated.

### Target streaming architecture

```mermaid
flowchart LR
    IN["Live audio"] --> ASR["Streaming ASR"]
    ASR -->|Partial / final transcripts| GATE["Native turn / response policy"]
    GATE -->|Committed eligible turn| LLM["Streaming LLM"]
    LLM -->|Stable incremental text| TTS["Incremental TTS"]
    TTS -->|Codec chunks| WAV["Streaming Code2Wav"]
    WAV --> OUT["Continuous playback"]
    CANCEL["Native interruption / cancellation"] -.-> LLM
    CANCEL -.-> TTS
    CANCEL -.-> OUT
    CLIENT["Realtime client / tools / MCP"] <-->|Native events via runtime| LLM
```

Target logical flow, not an implemented stage topology. Partial ASR must not automatically trigger replies; native Smart Turn and Response Judge control turn commitment and response eligibility. Incremental TTS starts before LLM completion.

### Design principles

- **Native-first:** use vLLM-Omni's Duplex Runtime, Orchestrator, stage scheduling, model plugins, connectors and Realtime API. Extend through documented/native extension points rather than introducing a parallel runtime or a proprietary wire protocol.
- **Independent cascade:** no dependency on AURA-specific models, tokens, input buffers, parsers or plugins. The cascade must remain independently deployable.
- **Modular models:** ASR, Judge, LLM and TTS are independently configurable. Use model-native chat templates and tool parsers where applicable; avoid assuming one LLM family works with every checkpoint.
- **Unified deployment:** one backend image, separate deployment profiles, and one WebUI. Prefer upstream contributions when a missing generic capability requires upstream changes.

## Existing features

These are code paths present on `main`, including partially implemented features. Implementation does not imply GPU or end-to-end verification. Native4 9B startup was reported successful; subsequent changes require regression tests.

| ID | Existing capability | Implementation status |
| --- | --- | --- |
| 0 | Native full-cascade architecture | Independent native plain/judged cascade; Qwen3.5-9B startup reported successful on L20 (native4). |
| 1 | Standard Realtime protocol | Native WebSocket session, audio, conversation, response and tool event integration. |
| 4 | Interruption and response policy | Native optional Response Judge with bounded dialogue context; overlap and cancellation baseline. |
| 5 | Native Smart Turn | Native turn policy configuration; behavioral validation pending. |
| 6 | Configurable TTS speaker and instructions | CustomVoice speaker, language and style instructions in session fields and WebUI; reconnect applies settings. |
| 7 | Configurable LLM system prompt | Session system instructions and model-native chat template. |
| 8 | Client tools and MCP | Browser function/MCP registry, discovery and invocation, FC/ReAct continuation code; Qwen JSON-tag adapter. |
| 9 | Pluggable models and inference parameters | Deployment model selection and memory budgets; LLM tokenizer, temperature, max tokens, top-p and top-k. |
| 10 | Multi-turn context and session management | Token-budget trimming of complete turns, system prompt and current tool exchanges. |
| 11 | Multimodal input and output controls | Text-turn path, microphone-optional text input and text-only output selection. |
| 14 | Streaming audio playback and interruption synchronization | Codec DELTA projection and browser response audio queue. |

## Roadmap — pending development

Only unfinished scope and acceptance work are listed below. Stable IDs preserve the original roadmap numbering; an ID may appear in both sections when only part of the feature is implemented.

| ID | Capability | Remaining work / acceptance criteria | Priority |
| --- | --- | --- | --- |
| 0 | Native full-cascade architecture | Regression-test independent native stages and confirm no AURA-specific runtime dependencies. | P0 |
| 1 | Standard Realtime protocol | Verify native protocol with WebUI and independent clients, including errors and cancellation. | P0 |
| 2 | Incremental streaming TTS | Forward stable, speakable LLM text segments to TTS before LLM generation completes, using native partial forwarding/streaming extension points. Synthesize and play consecutive chunks in order, without dropping or repeating text/audio. Distinguish LLM-to-TTS incremental synthesis from existing Talker-to-Code2Wav codec streaming. Test that first audio arrives before LLM completion on sufficiently long responses, and that cancellation stops queued and active audio. | P1 |
| 3 | Streaming ASR | Consume incoming audio incrementally and publish partial/final transcripts with native events. Reconcile revisions correctly and commit a final transcript exactly once per turn. Do not treat whole-utterance transcription after commit as streaming ASR. | P1 |
| 4 | Interruption and response policy | Validate genuine barge-in, unrelated speech, silence, continuation, rejected turns and stale-output prevention. | P1 |
| 5 | Native Smart Turn | Verify pauses, incomplete sentences, end-of-turn and Judge interaction with upstream Smart Turn. | P1 |
| 6 | Configurable TTS speaker and instructions | Validate speaker/language/instructions against model capabilities and verify hot session updates. | P2 |
| 7 | Configurable LLM system prompt | Verify updated instructions persist and take effect in subsequent turns. | P2 |
| 8 | Client tools and MCP | Integrate model-native Tool Parser and verify multi-step FC/ReAct, MCP invocation, timeout, cancellation, CORS and credential isolation. | P2 |
| 9 | Pluggable models and inference parameters | Generalize architecture/template/parser resolution and validate model switching, quantization and supported session parameters; reasoning must not leak into speech. | P0 |
| 10 | Multi-turn context and session management | Support native client history/business context, session reset, complete tool history and playback-aware interrupted-response reconciliation. | P1 |
| 11 | Multimodal input and output controls | Validate capability negotiation, audio-only output where supported, image/video for capable backends and native live modality updates. | P2 |
| 14 | Streaming audio playback and interruption synchronization | Verify ordered playback, adaptive buffering, underrun detection, cancellation by response ID, AEC coordination, no gaps or stale audio. | P1 |

P0 = architecture and protocol foundation; P1 = real-time interaction; P2 = client configuration and extensibility. Priorities indicate implementation order, not completion.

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
