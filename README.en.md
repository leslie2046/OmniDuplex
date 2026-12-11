# OmniDuplex

[简体中文](README.md)

OmniDuplex is a self-hosted, full-duplex voice interaction project built on the native vLLM-Omni runtime and Realtime protocol. Its primary direction is a modular, fully cascaded ASR → LLM → TTS pipeline, with optional native Response Judge and Smart Turn. MiniCPM-o remains a separate native end-to-end backend for comparison.

## Architecture

### Current implementation

![Current OmniDuplex architecture: client, native runtime and five-stage cascade](docs/architecture-current.svg)

Smart Turn and overlap policies are runtime/session controls, not extra inference stages. Plain cascade omits Judge. Text-only output can bypass TTS. MiniCPM-o is a separate native end-to-end comparison backend. The diagram shows implemented code paths; not every path is GPU-validated.

### Target streaming architecture

![Target streaming architecture: incremental ASR and TTS](docs/architecture-target.svg)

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
| 2 | Incremental TTS (experimental) | Default-on native PartialStageForward and upstream sentence splitter; queued Talker updates. Supported Qwen JSON/XML tool turns stream safe natural-language prefixes. Tool continuation GPU validation pending. |
| 4 | Interruption and response policy | Native optional Response Judge with bounded dialogue context; overlap and cancellation baseline. |
| 5 | Native Smart Turn | Native Semantic VAD eagerness and both overlap modes. A minimal build-time patch to the pinned upstream turn_detection.py, session/runner.py and session/emitter.py permits listen_only with interrupt_response=false, retaining native deferred audio commits until playback ACK. The WebUI acknowledges the server cumulative cursor after the corresponding PCM chunk finishes, and deferred commits reserve the prior assistant history position before newer input is committed. Requires image rebuild; GPU validation pending. |
| 6 | Configurable TTS speaker and instructions | CustomVoice speaker, language and style instructions in session fields and WebUI; idle session.update support; GPU validation pending. |
| 7 | Configurable LLM system prompt | Session instructions, model-native template, business context and idle update requests. |
| 8 | Client tools and MCP | Browser function/MCP registry, discovery and invocation, FC/ReAct continuation code; official vLLM ToolParserManager with Qwen3 JSON / Qwen3.5 XML selection; end-to-end validation pending. |
| 9 | Pluggable models and inference parameters | Deployment model selection and memory budgets; LLM tokenizer, temperature, max tokens, top-p and top-k. |
| 10 | Multi-turn context and session management | Token-budget trimming, native history injection and business context helpers (not exposed in WebUI), reset and current tool exchanges; uses native per-stage sampling snapshot (native5 append regression fixed in source). |
| 11 | Multimodal input and output controls | Text-turn path, microphone-optional input, text/audio/combined output selection and native update requests. |
| 14 | Streaming audio playback and interruption synchronization | Codec DELTA projection, ordered response audio queue, native cascade adaptive startup/rebuffering and cancellation/error discard; browser validation pending. |

## Roadmap — pending development

Only unfinished scope and acceptance work are listed below. Stable IDs preserve the original roadmap numbering; an ID may appear in both sections when only part of the feature is implemented.

| ID | Capability | Remaining work / acceptance criteria | Priority |
| --- | --- | --- | --- |
| 0 | Native full-cascade architecture | Regression-test independent native stages and confirm no AURA-specific runtime dependencies. | P0 |
| 1 | Standard Realtime protocol | Verify native protocol with WebUI and independent clients, including errors and cancellation. | P0 |
| 2 | Incremental streaming TTS | Validate the default-on sentence forwarding implementation on GPU. Verify ordered consecutive chunks without dropped/repeated speech, terminal markers and cancellation; validate tool-enabled turns and multi-step continuations. Distinguish LLM-to-TTS incremental synthesis from existing Talker-to-Code2Wav codec streaming. Test that first audio arrives before LLM completion on sufficiently long responses, and that cancellation stops queued and active audio. | P1 |
| 3 | Streaming ASR | Consume incoming audio incrementally and publish partial/final transcripts with native events. Reconcile revisions correctly and commit a final transcript exactly once per turn. Do not treat whole-utterance transcription after commit as streaming ASR. | Frozen |
| 4 | Interruption and response policy | Validate genuine barge-in, unrelated speech, silence, continuation, rejected turns and stale-output prevention. | P1 |
| 5 | Native Smart Turn | Verify pauses, incomplete sentences, end-of-turn and Judge interaction with upstream Smart Turn. | P1 |
| 6 | Configurable TTS speaker and instructions | Validate speaker/language/instructions against model capabilities and verify hot session updates. | P2 |
| 7 | Configurable LLM system prompt | Verify updated instructions persist and take effect in subsequent turns. | P2 |
| 8 | Client tools and MCP | Validate native Tool Parser against real model output and verify multi-step FC/ReAct, MCP invocation, timeout, cancellation, CORS and credential isolation. | P2 |
| 9 | Pluggable models and inference parameters | Generalize architecture/template/parser resolution and validate model switching, quantization and supported session parameters; reasoning must not leak into speech. | P0 |
| 10 | Multi-turn context and session management | Validate native history/business context and session reset; complete tool history and playback-aware reconciliation. | P1 |
| 11 | Multimodal input and output controls | Validate capability negotiation, audio-only output where supported, image/video for capable backends and native live modality updates. | P2 |
| 14 | Streaming audio playback and interruption synchronization | Verify ordered playback, adaptive buffering, underrun recovery, cancellation by response ID and AEC coordination in real browsers, with no gaps or stale audio. | P1 |

P0 = architecture and protocol foundation; P1 = real-time interaction; P2 = client configuration and extensibility. Priorities indicate implementation order, not completion.

## Platform Roadmap — Admin Console and Control Plane (planned)

> **Status: planned, not implemented.** This roadmap does not imply that `main` currently has OIDC login, API Key authentication, an MCP Registry, or a persistent platform database. It runs alongside the existing native Realtime/Cascade roadmap without replacing the vLLM-Omni engine.

### Architecture and ownership

- **Admin Console frontend:** a standalone web application for overview dashboards, users/roles, API Keys, MCP Servers, model/session health, Metrics/Traces visualization and audit logs.
- **Admin API backend:** a separate service providing OIDC SSO, local identities/RBAC, API Key lifecycle, MCP registration/sharing, policy, audit history and observability queries.
- **API Gateway:** the **only required endpoint for Realtime WebUI, Kwano/robots and SDK clients** (HTTPS/WSS). Authenticates API Keys or short-lived session tokens, checks quota/scope/policies, applies rate limits, and proxies the existing standard Realtime WebSocket protocol. Clients do not connect directly to Admin API, PostgreSQL or MCP Servers.
- **Data Plane:** keep the native vLLM-Omni Head and independent ASR/Judge/LLM/Talker/Code2Wav stages. An isolated MCP Executor handles authorized server-side tools. Admin/Gateway deployment must not force GPU model restarts.
- **Persistence and monitoring:** PostgreSQL is authoritative for users, organizations, Keys, MCPs, grants and audits; Redis is optional for cache/rate limiting. OpenTelemetry exports OTLP **Metrics and Traces** to Collector/Prometheus/Tempo/Jaeger/Grafana, with native Console visualizations for the common dashboards and trace waterfalls.

```text
OIDC IdP (GitLab / Keycloak / Authentik / compliant OIDC provider)
                         |
Admin Web --> Admin API (OIDC / RBAC / Keys / MCP Registry / Audit)
                         |                   |
                    PostgreSQL            Redis (optional)

Realtime WebUI / Kwano / SDK
              |
         API Gateway (Auth / ACL / Quota / WSS)
              |
      vLLM-Omni Realtime Head ----> MCP Executor ----> registered MCP Servers
              |
      ASR / Judge / LLM / Talker / Code2Wav

Gateway / Head / MCP Executor --> OpenTelemetry --> monitoring backends
```

### Identity and resource permissions

- **Generic, environment-configured OIDC — not GitHub-specific OAuth login.** Configure `OIDC_ISSUER_URL`, `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET`, `OIDC_REDIRECT_URI`, scopes and claim mapping from environment variables. Use Discovery, Authorization Code + PKCE, issuer/audience/signature/state/nonce validation and secure browser sessions. Support standard providers such as GitLab, Keycloak and Authentik. Store external identity by unique **(issuer, sub)**; never key identities by mutable username or email. Do not create a local password login path.
- **Local users/roles/organizations:** invitation/allowlist by default; Super Admin, Admin, Developer, Viewer roles; reserve `organizations` and `organization_members` for later multi-tenancy (one default organization suffices initially). OIDC authenticates; platform RBAC and ACL authorize.
- **API Keys:** create, rotate, revoke, expire, set scopes/quotas and inspect usage. Reveal secret once, then store only a prefix and a secure hash. A Key is a restricted calling principal, not inherited administrator access; reserve service accounts for production robots. Browser clients use short-lived Gateway-issued credentials.
- **MCP Registry:** user-/organization-owned servers, Streamable HTTP connection tests, tool/schema discovery, health/disable controls, encrypted server-side credentials and tool allowlists. Visibility defaults to **Private**, with explicit Organization or admin-managed Global sharing.
- **Defense in depth:** a call requires an active Key, `mcp:invoke` scope, MCP server grant and tool grant. Enforce the **Key → Server → Tool** ACL at MCP Executor execution time, including when the model emits a tool name not exposed in discovery. Registration does not grant every Key automatic access. Restrict MCP outbound network access to prevent SSRF; avoid forwarding arbitrary client-supplied MCP URLs directly to Head.
- **Client simplicity:** Realtime clients only need Gateway URL, credentials and the standard Realtime protocol. Authorized server-side MCP discovery and execution remain transparent; separately authorized client-side Function tools may coexist.

### Planned milestones (none completed yet)

| Phase | Priority | Deliverables | Acceptance criteria |
| --- | --- | --- | --- |
| Platform P0 · Foundation | P0 | Standalone Admin Web/API, PostgreSQL/Alembic, generic OIDC config, sessions, RBAC, user management, audit events | Works with interchangeable compliant OIDC IdPs; unauthorized logins denied; no model restart for Admin changes |
| Platform P1 · API Gateway | P0 | Key issuance/revocation/rotation, scoped WSS proxy, cached authorization, quotas and rate limits, short-lived browser credentials, service-account-ready schema | Realtime clients use only Gateway; invalid/unauthorized Keys rejected; regression-test active audio sessions |
| Platform P2 · MCP Registry | P0 | Server CRUD, discovery/tests, credential encryption, Private/Organization/Global policy, Key→Server→Tool grants, isolated Executor | Cross-user and cross-Key isolation; unauthorized generated tool calls refused; revocation effective |
| Platform P3 · Observability | P1 | OTLP Metrics/Traces, per-session/Key usage, latency percentiles, trace waterfalls, MCP call/error monitoring | Trace/metrics correlation; server-observed versus browser TTFT/TTFA clearly distinguished; no sensitive telemetry |
| Platform P4 · Operations | P2 | Model/stage health, quotas, alerts, audit search, backup/restore, policy cache invalidation, releases/rollback | Admin-only deployment does not restart GPU models; revocation, failure and rollback integration tests |

**Proposed directories (not yet created):** `admin-web/`, `services/admin-api/`, `services/api-gateway/`, `services/mcp-executor/`, `migrations/`, `deploy/platform/`, and `docker-compose.platform.yml`. Keep `webui/` as the Realtime client and `docker-compose.stages.yml` for inference. Admin frontend/backend and Gateway must build and roll back independently.

### Automated checks

Run `sh scripts/test-native.sh --frontend-only` for syntax/frontend checks and `OMNI_TEST_IMAGE=omniduplex:0.34.0-native sh scripts/test-native.sh` for image-backed Python tests. With the GPU server running, `python3 scripts/native-smoke.py` checks text turns and session updates; use `--wav sample-16k.wav --require-streaming-asr` for the strict pre-commit transcript test (requires websockets). The pinned turn-commit Cascade has no verified live incremental ASR path, so this strict criterion remains pending.

### Current baseline and verification

- The standalone native Cascade and Cascade + Judge profiles have been introduced; the Qwen3.5-9B BF16 judged profile has been reported running on a single NVIDIA L20 (after local GPU budget adjustments).
- Startup and import checks do not establish end-to-end feature correctness. Full streaming ASR, incremental LLM-to-TTS synthesis, native turn control, tool continuation and cross-model compatibility require explicit integration tests.
- Track TTFT, TTFA, ASR partial/final latency, interruption-to-audio-stop latency, tool-call success rate and audio continuity. Record test conditions and distinguish first received audio from first audible playback.
- A milestone is complete only when its native protocol behavior and real audio interaction have been verified, including regression tests for the other supported profiles.

## Native disaggregated stages (experimental)

Use the upstream frontend-only head (`--stage-id none`) and independent headless model workers (`--headless --stage-id N`). See the [Chinese deployment guide](README.md) and [architecture](docs/architecture-stages.svg). All services share the fixed image tag and existing pipeline YAML. Same-host only: host networking, IPC and shared initialization locks. Master/API bind loopback; the WebUI is configurable.

```sh
sh scripts/unified.sh stop
sh scripts/stages.sh cascade_judge_9b config
sh scripts/stages.sh cascade_judge_9b pull
sh scripts/stages.sh cascade_judge_9b start
sh scripts/stages.sh cascade_judge_9b ps
sh scripts/stages.sh cascade_judge_9b verify
# After ending the current session, replace only the LLM worker:
sh scripts/stages.sh cascade_judge_9b pull llm
sh scripts/stages.sh cascade_judge_9b restart llm
sh scripts/stages.sh cascade_judge_9b logs llm
```

Rebuild the image first: the opt-in headless initialization patch enables upstream SH/EX device phase locks in a shared /tmp volume. The new script does not recreate other services on a targeted restart. Native Duplex re-registration and GPU memory usage still require integration validation. The head owns the deployment ID and transport endpoints: restarting it or changing head-owned topology/tokenizer/bridge configuration requires coordinated restart; preserving model weights across a head restart is not yet supported. WebUI updates remain bind-mounted. Do not run both deployments on the same GPU/ports.

## Native unified backend

One vLLM-Omni-based image serves all native profiles. Requires Linux, Docker Compose v2, NVIDIA Container Toolkit, and the corresponding model checkpoints. See [native deployment](deploy/native/README.md) for details.

### 1. Prepare the repository

```sh
git clone https://github.com/leslie2046/OmniDuplex.git
cd OmniDuplex
# On an existing checkout, use git pull origin main instead.
test -f .env.unified || cp .env.unified.example .env.unified
```

Set `HF_CACHE` in `.env.unified` to your existing Hugging Face cache directory. The default offline mode (`HF_HUB_OFFLINE=1`) requires the models to be cached before startup.

### 2. Build the backend image

Build locally using the official base image and the script's pinned vLLM-Omni commit:

```sh
IMAGE_REPOSITORY=omniduplex \
IMAGE_TAG=0.34.0-native \
sh scripts/unified.sh build
```

The build script also runs the native compatibility/import checks. These checks do not replace GPU integration tests.

**Alternative: build and push to a private registry** (replace the registry address with your own if necessary):

```sh
IMAGE_REPOSITORY=60.171.108.62:6000/leslie2046/omniduplex \
IMAGE_TAG=0.34.0-native \
PUSH=1 \
sh scripts/unified.sh build
```

Authenticate first if the registry requires it. Prefer HTTPS; a trusted private HTTP-only registry requires Docker daemon insecure-registry configuration on both build and deployment hosts.

**Faster rebuild from an existing compatible native image:** if the local 0.34.0-native image already contains the pinned upstream vLLM-Omni commit, reuse it without reinstalling the upstream package:

```sh
docker tag 60.171.108.62:6000/leslie2046/omniduplex:0.34.0-native omniduplex-base:native

OMNI_BASE_IMAGE=omniduplex-base:native \
OMNI_SOURCE_COMMIT="" \
IMAGE_REPOSITORY=60.171.108.62:6000/leslie2046/omniduplex \
IMAGE_TAG=0.34.0-native \
PUSH=1 \
sh scripts/unified.sh build
```

The base image must already be present locally; pull it first if necessary. Use the full build if its upstream version is uncertain.

### 3. Configure the deployment

Edit `.env.unified` on the GPU host. For a locally built image:

```dotenv
OMNI_IMAGE=omniduplex:0.34.0-native
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_INCREMENTAL_TTS=1
```

For the private-registry image, use `OMNI_IMAGE=60.171.108.62:6000/leslie2046/omniduplex:0.34.0-native` instead and run:

```sh
sh scripts/unified.sh pull
```

Keep your existing HF_CACHE, ports and GPU settings. The 9B BF16 profile is experimental and may require GPU budget adjustments or stopping other GPU services.

### 4. Start a pipeline

Stop the active profile before switching on the same GPU. Choose one profile:

| Profile | Architecture |
| --- | --- |
| `cascade` | Local ASR + Qwen3-1.7B + TTS |
| `cascade_judge` | Local ASR + Response Judge + Qwen3-1.7B + TTS |
| `cascade_judge_9b` | Local ASR + Response Judge + Qwen3.5-9B BF16 + TTS |
| `minicpmo` | Native MiniCPM-o 4.5 end-to-end comparison |

```sh
sh scripts/unified.sh stop
sh scripts/unified.sh start cascade_judge_9b
sh scripts/unified.sh logs
```

Use another profile name in the start command to switch models. The default API is `http://127.0.0.1:8090`; the default WebUI is `http://127.0.0.1:18081` (see your `.env.unified`). Use SSH forwarding or an authenticated HTTPS reverse proxy for remote microphone access.

```sh
sh scripts/unified.sh ps
curl http://127.0.0.1:8090/health
nvidia-smi
```

### 5. Incremental TTS (enabled by default)

Set `OMNI_INCREMENTAL_TTS=1` in `.env.unified` using the updated backend image, then restart the selected profile:

```sh
sh scripts/unified.sh stop
sh scripts/unified.sh start cascade_judge_9b
sh scripts/unified.sh logs
```

Set the flag back to `0` and restart to return to whole-text synthesis. The default is on. Qwen3 JSON and Qwen3.5 XML tool turns may stream natural-language prefixes before the tool envelope, and tool-result continuations use the same sentence queue. Unknown parser formats retain whole-text synthesis. The pinned Qwen3-TTS codec uses an upstream historically named terminal flag; no JoyAI or AURA plugin is imported. GPU validation remains pending.

### Tool parser configuration

The official parser is selected for Qwen3 JSON and Qwen3.5 XML. Set OMNI_TOOL_PARSER in .env.unified to an upstream registered name for an explicit override. Other model families require a compatible parser configuration. Completed calls are parsed at LLM completion; incremental tool arguments remain pending; sentence TTS is enabled for supported Qwen tool formats.

### 6. Update and roll back

After pushing and pulling the fixed tag, recreate the container and run `sh scripts/unified.sh verify` to check the installed Runtime in the running container. Cascade startup also checks listen-only compatibility. Images carry the Git revision label. The WebUI no longer exposes initial history or business context JSON fields; underlying protocol helpers remain.

Pull the latest repository code and rebuild using the same fixed `0.34.0-native` tag. For registry deployments, push from the build machine and pull on the GPU host before restarting. Keep `OMNI_IMAGE` unchanged.

```sh
git pull origin main
# Build/push as in step 2 using the same tag,
# and pull on the GPU host if using a registry.
sh scripts/unified.sh stop
sh scripts/unified.sh start cascade_judge_9b
sh scripts/unified.sh logs
```

Before overwriting the fixed tag, preserve the running image under a local backup tag such as omniduplex:rollback, or record its digest and retain it in the registry. For rollback, temporarily point OMNI_IMAGE to the backup and restore compatible deployment configuration. WebUI and deployment YAML are bind-mounted; changes to those files alone generally do not require rebuilding the backend image.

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

Production Compose deployments force `OMNI_STREAMING_ASR=0`, even if a stale environment requests 1. The standalone ASR experiment remains available; its Cascade adapter is frozen pending a better streaming model and integration validation.
