# OmniDuplex

[简体中文](README.md)

OmniDuplex is a self-hosted, full-duplex voice interaction project built on the native vLLM-Omni runtime and Realtime protocol. Its primary direction is a modular, fully cascaded ASR → Response Judge → LLM → TTS pipeline with native Smart Turn support. MiniCPM-o 4.5 is the native end-to-end pipeline in the same backend image; AURA 2 is an experimental native cascade with fused response judging.

## Architecture

### Current implementation

![Current OmniDuplex architecture: client, native runtime and five-stage cascade](docs/architecture-current.svg)

Smart Turn and overlap policies are runtime/session controls, not extra inference stages. Transcribed speech passes through Response Judge. Text-only output can bypass TTS. MiniCPM-o is a separate native end-to-end comparison backend. The diagram shows implemented code paths; not every path is GPU-validated.

### Target streaming architecture

![Target streaming architecture: incremental ASR and TTS](docs/architecture-target.svg)

Target logical flow, not an implemented stage topology. Partial ASR must not automatically trigger replies; native Smart Turn and Response Judge control turn commitment and response eligibility. Incremental TTS starts before LLM completion.

### Design principles

- **Native-first:** use vLLM-Omni's Duplex Runtime, Orchestrator, stage scheduling, model plugins, connectors and Realtime API. Extend through documented/native extension points rather than introducing a parallel runtime or a proprietary wire protocol.
- **Independent cascade:** no dependency on AURA-specific models, tokens, input buffers, parsers or plugins. The cascade must remain independently deployable.
- **Modular models:** ASR, Judge, LLM and TTS are independently configurable. Use model-native chat templates and tool parsers where applicable; avoid assuming one LLM family works with every checkpoint.
- **Unified deployment:** one backend image, separate deployment profiles, and one WebUI. Prefer upstream contributions when a missing generic capability requires upstream changes.

## Feature status (2026-12-12)

Use actual implementation and acceptance status, not estimated completion percentages.

| Status | Definition |
| --- | --- |
| Pending development | Development has not started. |
| In development | Implementation has started but the agreed feature scope is incomplete. |
| Pending validation | Implementation is complete; real-environment functional acceptance is pending. |
| Completed | Implementation and real-environment functional acceptance have both passed. |
| Frozen | Development paused pending upstream support or a revised approach. |

Commits, merged PRs, successful builds and unit tests alone do not establish completion. Mark a feature Completed only after actual functional acceptance. Unimplemented scope stays In development or becomes a separate task.

| ID | Capability | Status | Implementation / acceptance notes |
| --- | --- | --- | --- |
| 0 | Native full-cascade architecture | In development | Native Cascade with Response Judge runs in unified and headless deployments; recovery and warm reconnect remain incomplete. |
| 1 | Standard Realtime protocol | Pending validation | Native WebSocket session, audio, response and tool events; independent-client acceptance pending. |
| 2 | Streaming TTS | Completed | Default-on incremental sentence forwarding and Talker queue updates; verified in actual deployment. |
| 3 | Streaming ASR | Frozen | Standalone incremental ASR tested; production Cascade integration frozen. |
| 4 | Interruption and response policy | Pending validation | Native Judge, overlap and cancellation implemented; behavioral acceptance pending. |
| 5 | Native Smart Turn | Pending validation | Semantic VAD and listen_only compatibility patch implemented; GPU acceptance pending. |
| 6 | TTS speaker and instructions | Pending validation | CustomVoice speaker, language, instructions and idle updates; real-model acceptance pending. |
| 7 | LLM system prompt | Pending validation | Session instructions, model-native template and context; live update acceptance pending. |
| 8 | Tools / MCP | Pending validation | Client functions and server-owned MCP execution implemented; timeout, cancellation and credential isolation acceptance pending. |
| 9 | Pluggable models and inference parameters | In development | Model and sampling settings present; generic model/template/parser resolution remains incomplete. |
| 10 | Multi-turn context | In development | Token budgets, history injection and resets present; playback-aware reconciliation and tool history remain incomplete. |
| 11 | Multimodal controls | Pending validation | Text/audio modality controls implemented; live updates and capability acceptance pending. |
| 14 | Streaming audio playback | Pending validation | Ordered audio queue, adaptive buffering and cancellation implemented; browser acceptance pending. |
| 15 | Function Calling / ReAct | Completed | Official Qwen JSON/XML parsers and multi-step continuation verified in actual deployment. |
| 16 | Independent stages | Pending validation | Headless stages deployed; targeted restart and re-registration acceptance pending. |
| 17 | Stage timing and waterfall | In development | Stage timing and waterfall implemented; queue, transport and playback attribution still incomplete. |
| 18 | Idle connection timeout | Pending validation | Configurable 60-second idle timeout implemented; resource cleanup and stability acceptance pending. |
| 19 | Concurrent sessions | In development | Four sessions configured, stage capacity remains one; GPU concurrency work remains. |
| 20 | OpenTelemetry collection and export | Pending validation | PR #3 merged: OTLP HTTP metrics/traces, stage spans, MCP durations/outcomes, histogram buckets and SDK regression tests; Docker/Collector acceptance pending. See [deployment guide](docs/OPENTELEMETRY.md). |
| 21 | MCP request trace correlation | Pending development | MCP spans are currently independent; request context propagation pending. |
| 22 | Client TTFT / TTFA | Pending development | Head-side proxy metrics exist; client receive-clock measurements pending. |
| 23 | Session and model telemetry | Pending development | Session lifecycle, concurrency, aggregated TPS/TPOT, GPU memory and stage health metrics pending. |
| 24 | Standalone Collector deployment | Pending development | Standalone monitoring Compose and Collector configuration pending. |
| 25 | Grafana dashboards | Pending development | Prebuilt monitoring dashboards pending. |
| 27 | Native end-to-end pipeline | Pending validation | Shared-image MiniCPM-o 4.5 deployment and native two-turn audio smoke test; GPU acceptance pending. |
| 28 | Native AURA 2 pipeline | Pending validation | Four upstream stages, fused Silent/Respond decision, unified image and WebUI; GPU acceptance pending. |
| 26 | LLM API backend | Pending validation | Stage 2 of the experimental [API pipeline](docs/API_LLM.md) calls the remote model from the CPU-only `llm-api` container. Head routes requests through the native StagePool. |

## Roadmap — pending development and validation

Only unfinished scope is listed. Stable IDs match the feature table; priority is independent of status.

| ID | Capability | Status | Remaining work / acceptance criteria | Priority |
| --- | --- | --- | --- | --- |
| 0 | Native full-cascade architecture | In development | Verify independent stages, recovery, re-registration and weight preservation across Master restart; no AURA-specific dependencies. | P0 |
| 1 | Standard Realtime protocol | Pending validation | Verify standard session, response, error and cancellation events with WebUI and independent clients. | P0 |
| 3 | Streaming ASR | Frozen | Native partial/final events before commit, revisions and exactly one final transcript per turn; no post-commit imitation. | — |
| 4 | Interruption and response policy | Pending validation | Verify interruption, unrelated speech, silence, rejected turns and stale-output isolation. | P1 |
| 5 | Native Smart Turn | Pending validation | Verify pauses, incomplete sentences, natural endings and Judge coordination. | P1 |
| 6 | TTS speaker and instructions | Pending validation | Validate supported speaker, language, instructions and session updates. | P2 |
| 7 | LLM system prompt | Pending validation | Verify updates persist and take effect in subsequent turns. | P2 |
| 8 | Tools / MCP | Pending validation | Verify MCP invocation, timeout, cancellation, CORS and credential isolation; FC/ReAct already completed. | P2 |
| 9 | Pluggable models and inference parameters | In development | Generalize model architecture, template and parser selection; verify switching, quantization, sampling and reasoning filtering. | P0 |
| 10 | Multi-turn context | In development | Verify history injection/reset, complete tool history and playback-aware reconciliation. | P1 |
| 11 | Multimodal controls | Pending validation | Verify capability negotiation, audio-only output and live updates; image/video require capable models. | P2 |
| 14 | Streaming audio playback | Pending validation | Verify ordered playback, buffering, underrun recovery, cancellation and AEC in browsers. | P1 |
| 16 | Independent stages | Pending validation | Verify targeted restarts, recovery and isolation of other stages. | P0 |
| 17 | Stage timing and waterfall | In development | Separate queue, inference, transport, first packet and actual playback timing. | P1 |
| 18 | Idle connection timeout | Pending validation | Verify cleanup and long-running stability. | P1 |
| 19 | Concurrent sessions | In development | Verify isolation, throughput, GPU memory and latency percentiles. | P0 |
| 20 | OpenTelemetry collection and export | Pending validation | Pass Docker regression tests and verify real Collector receives metrics/traces with correct timings, sampling and privacy. | P1 |
| 21 | MCP request trace correlation | Pending development | Correlate MCP calls and continuation with originating request trace; verify concurrent isolation. | P1 |
| 22 | Client TTFT / TTFA | Pending development | Separate client first text, first audio packet and audible playback. | P1 |
| 23 | Session and model telemetry | Pending development | Add lifecycle/concurrency, aggregated TPS/TPOT, GPU memory and stage health metrics. | P1 |
| 24 | Standalone Collector deployment | Pending development | Provide standalone Compose and OTLP receiver/export configuration. | P1 |
| 25 | Grafana dashboards | Pending development | Provide latency, throughput, errors, concurrency and trace-query dashboards. | P2 |
| 27 | Native end-to-end pipeline | Pending validation | Verify two audio turns, playback ACK, camera, cancellation, reference voice and latency. See [deployment](docs/END_TO_END.md). | P0 |
| 28 | Native AURA 2 pipeline | Pending validation | Verify four stages, real audio/video turns, response gating, interruption and tool continuation. See [deployment](docs/NATIVE_AURA.md). | P1 |
| 26 | LLM API backend | Pending validation | Experimental native StagePool adapter; Head owns credentials, ASR/Judge/TTS remain local. GPU, cancellation and tools acceptance pending; multi-pipeline selection not yet implemented. | P0 |

P0 = architecture and protocol foundation; P1 = real-time interaction; P2 = client configuration and extensibility.

## Inference operations and high availability (pending deployment validation)

Console supports explicit instance attribution, independent drain, optional Cascade/AURA route pools, least-leased admission, combined HTTP and Native readiness checks, failure ejection/recovery, synthetic generation probes, and durable automatic rolling restart of a single Stage across instances. Database migration 0031 adds encrypted MCP connections and private scopes (0029 adds rolling jobs). See the [operations guide](docs/CONSOLE.md). Real multi-GPU deployment remains to be validated.

For a coordinated release upgrade, first pause and drain an instance, block direct clients, and pin a trusted image digest in its persisted .env.unified. On the host run `OMNI_CONFIRM_DRAINED=1 sh scripts/stages.sh aura upgrade` (or cascade_judge_9b). It pulls before stopping, recreates Head and native stages together without deleting volumes, checks actual image IDs and new Head readiness, and leaves admission paused. Run a text-and-audio generation probe and manually resume before proceeding to the next instance. Optional Console-controlled rolling releases use the same durable job runner: pre-pull a deployment-approved digest on every host, explicitly enable each Agent's fixed release executor, and configure OD_ROLLING_RELEASES. Failed or stopped releases leave the affected instance paused; rollback is manual. See the [deployment and safety guide](docs/CONSOLE.md).

## Platform Roadmap — Admin Console and Control Plane (planned)

> **Status: planned, not implemented.** This roadmap does not imply that `main` currently has OIDC login, API Key authentication, an MCP Registry, or a persistent platform database. It runs alongside the existing native Realtime/Cascade roadmap without replacing the vLLM-Omni engine.

### Architecture and ownership

- **Admin Console frontend:** a standalone React + TypeScript + Vite + Ant Design application ([design in Chinese](docs/CONSOLE.md)) for overview dashboards, users/roles, API Keys, MCP Servers, model/session health, Metrics/Traces visualization and audit logs.
- **Admin API backend:** a separate FastAPI service providing OIDC SSO, local identities/RBAC, API Key lifecycle, MCP registration/sharing, policy, audit history and observability queries.
- **API Gateway:** the **only required endpoint for Realtime WebUI, Kwano/robots and SDK clients** (HTTPS/WSS). Authenticates API Keys or short-lived session tokens, checks quota/scope/policies, applies rate limits, and proxies the existing standard Realtime WebSocket protocol. Clients do not connect directly to Admin API, PostgreSQL or MCP Servers.
- **Data Plane:** keep the native vLLM-Omni Head and independent ASR/Judge/LLM/Talker/Code2Wav stages. An isolated MCP Executor handles authorized server-side tools. Admin/Gateway deployment must not force GPU model restarts.
- **Persistence and monitoring:** PostgreSQL is authoritative for users, Keys, MCPs, grants and audits; Redis is optional for cache/rate limiting. OpenTelemetry exports OTLP **Metrics and Traces** to Collector/Prometheus/Tempo/Jaeger/Grafana, with native Console visualizations for the common dashboards and trace waterfalls.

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
- **Access:** single instance with two local roles, `admin` and `user`. OIDC authenticates identities. Administrators approve new users and manage access. Personal resources belong to individual users.
- **API Keys:** create keys inside an [app](docs/APPS.md), inherit its grants, rotate, revoke, expire and inspect usage. Reveal secret once, then store only a prefix and a secure hash. A Key is a restricted calling principal, not inherited administrator access. Browser clients use short-lived Gateway-issued credentials.
- **MCP Registry:** trusted admins register Streamable HTTP servers, set global or user-private visibility, inspect schemas and explicitly test tools; encrypted server-side credentials, tool allowlists and application grants. Application keys inherit their application grants.
- **Defense in depth:** a call requires an active app, a valid credential and explicit MCP server and tool grants. Enforce the **App → Server → Tool** ACL at MCP Executor execution time, including when the model emits a tool name not exposed in discovery. Registration does not grant every Key automatic access. Restrict MCP outbound network access to prevent SSRF; avoid forwarding arbitrary client-supplied MCP URLs directly to Head.
- **Client simplicity:** Realtime clients only need Gateway URL, credentials and the standard Realtime protocol. Authorized server-side MCP discovery and execution remain transparent; separately authorized client-side Function tools may coexist.

### Planned milestones (none completed yet)

| Phase | Status | Priority | Deliverables | Acceptance criteria |
| --- | --- | --- | --- | --- |
| Platform P0 · Foundation | Pending development | P0 | Standalone Admin Web/API, PostgreSQL/Alembic, generic OIDC config, sessions, RBAC, user management, audit events | Works with interchangeable compliant OIDC IdPs; unauthorized logins denied; no model restart for Admin changes |
| Platform P1 · API Gateway | Pending development | P0 | Apps and app key issuance/revocation/rotation, scoped WSS proxy, cached authorization, quotas and rate limits, short-lived browser credentials | Realtime clients use only Gateway; invalid/unauthorized Keys rejected; regression-test active audio sessions |
| Platform P2 · MCP Registry | Pending validation | P0 | Server CRUD, discovery/tests, credential encryption, Private/Global policy, App→Server→Tool grants, isolated Executor | Cross-user and cross-Key isolation; unauthorized generated tool calls refused; revocation effective |
| Platform P3 · Observability | Pending development | P1 | OTLP Metrics/Traces, per-session/Key usage, latency percentiles, trace waterfalls, MCP call/error monitoring | Trace/metrics correlation; server-observed versus browser TTFT/TTFA clearly distinguished; no sensitive telemetry |
| Platform P4 · Operations | Pending development | P2 | Model/stage health, quotas, alerts, audit search, backup/restore, policy cache invalidation, releases/rollback | Admin-only deployment does not restart GPU models; revocation, failure and rollback integration tests |

**Proposed directories (not yet created):** `admin-web/`, `services/admin-api/`, `services/api-gateway/`, `services/mcp-executor/`, `migrations/`, `deploy/platform/`, and `docker-compose.platform.yml`. Keep `webui/` as the Realtime client and `docker-compose.stages.yml` for inference. Admin frontend/backend and Gateway must build and roll back independently.

### Automated checks

Run `sh scripts/test-native.sh --frontend-only` for syntax/frontend checks and `OMNI_TEST_IMAGE=testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native sh scripts/test-native.sh` for image-backed Python tests. With the GPU server running, `python3 scripts/native-smoke.py` checks text turns and session updates; use `--wav sample-16k.wav --require-streaming-asr` for the strict pre-commit transcript test (requires websockets). The pinned turn-commit Cascade has no verified live incremental ASR path, so this strict criterion remains pending.

### Current baseline and verification

- The Qwen3.5-9B BF16 profile previously ran on a single NVIDIA L20 with the 1.7B Judge and local GPU budget adjustments.
- Startup and import checks do not establish end-to-end feature correctness. Full streaming ASR, native turn control and cross-model compatibility still require explicit integration tests. Incremental TTS and FC/ReAct have passed the current deployment scope; retain regression tests.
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
PUSH=0 \
sh scripts/unified.sh build
```

The build script also runs the native compatibility/import checks. These checks do not replace GPU integration tests.

**Alternative: build and push to a private registry** (replace the registry address with your own if necessary):

```sh
IMAGE_REPOSITORY=testdify.njueai.cn:6000/leslie2046/omniduplex \
IMAGE_TAG=0.34.0-native \
PUSH=1 \
sh scripts/unified.sh build
```

The private registry uses HTTPS. If authentication is required, run `docker login testdify.njueai.cn:6000` first.

**Faster rebuild from an existing compatible native image:** if the local 0.34.0-native image already contains the pinned upstream vLLM-Omni commit, reuse it without reinstalling the upstream package:

```sh
docker tag testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native omniduplex-base:native

OMNI_BASE_IMAGE=omniduplex-base:native \
OMNI_SOURCE_COMMIT="" \
IMAGE_REPOSITORY=testdify.njueai.cn:6000/leslie2046/omniduplex \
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

For the private-registry image, use the default `OMNI_IMAGE=testdify.njueai.cn:6000/leslie2046/omniduplex:0.34.0-native` and run:

```sh
sh scripts/unified.sh pull
```

Keep your existing HF_CACHE, ports and GPU settings. The 9B BF16 profile is experimental and may require GPU budget adjustments or stopping other GPU services.

### 4. Start a pipeline

Stop the active profile before switching on the same GPU. Choose one profile:

| Profile | Architecture |
| --- | --- |
| `cascade_judge_9b` | Local ASR + Qwen3.5-4B Response Judge + Qwen3.5-9B BF16 + TTS |

Use `cascade_judge_9b` for the local LLM or `cascade_judge_api` in the distributed deployment for a remote LLM. Both profiles use `Qwen/Qwen3.5-4B` for single-token `YES` or `NO` decisions. Restart the full pipeline when upgrading the Judge so the head and judge load the new configuration together. If the model is missing from the shared Hugging Face cache, prefix the first start command with `HF_HUB_OFFLINE=0` to allow downloads.

To migrate a running headless deployment that uses `cascade` or `cascade_judge`, stop the old profile with the previous script before upgrading and starting `cascade_judge_9b`.
| `minicpmo` | Native MiniCPM-o 4.5 end-to-end |
| `aura` | Native AURA 2 fused-response cascade with independently restartable model stages |

Unified launcher: `sh scripts/pipeline.sh <cascade_judge_9b|cascade_judge_api|e2e|aura> start`. AURA uses headless stages only. AURA and Cascade share in-session TTS parameter updates. Disconnect active sessions before `sh scripts/pipeline.sh aura restart aura` (or `asr`, `talker`, `code2wav`). Head restart still requires coordinated stop/start; GPU validation pending. See [end-to-end deployment](docs/END_TO_END.md) and [AURA deployment](docs/NATIVE_AURA.md).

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

Set the flag back to `0` and restart to return to whole-text synthesis. The default is on. Qwen3 JSON and Qwen3.5 XML tool turns may stream natural-language prefixes before the tool envelope, and tool-result continuations use the same sentence queue. Unknown parser formats retain whole-text synthesis. The pinned Qwen3-TTS codec uses an upstream historically named terminal flag; no JoyAI or AURA plugin is imported. Incremental TTS has been verified in the current deployment; retain GPU regression tests for changes and new profiles.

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

Production Compose deployments force `OMNI_STREAMING_ASR=0`, even if a stale environment requests 1. The standalone ASR experiment remains available; its Cascade adapter is frozen pending a better streaming model and integration validation.

## Console Docker deployment (pending validation)

See the [full deployment guide](README.md#console-docker) for OIDC settings, first administrator, inference networking and HTTPS. The console is independent of GPU services.

```sh
sh scripts/console.sh init
# Edit .env.console before deployment.
sh scripts/console.sh build --tag v1
sh scripts/console.sh start --tag v1 --skip-build
sh scripts/console.sh ps --tag v1
sh scripts/console.sh logs --tag v1
sh scripts/console.sh stop --tag v1
```

The console images default to `testdify.njueai.cn:6000/leslie2046`. Use `PUSH=1` with build to publish and run `sh scripts/console.sh pull --tag v1` before starting on the deployment host. Set `CONSOLE_REGISTRY` to override the registry prefix or set it to an empty value to use local image names. Keep the same tag, registry and optional network for subsequent operations. The PostgreSQL volume is retained.

### Console MCP lifecycle (pending deployment validation)

Migration 0031 stores the complete Endpoint and Authorization as encrypted database values using the existing issuer key volume. Admins register servers, inspect schemas, explicitly test tools, choose global or user-private scope, and review app references. Application API keys inherit app grants. Legacy environment slots are disabled and grants cleared, requiring re-registration. Back up issuer private keys separately from PostgreSQL; update Console API/Web without restarting Native models. See [implementation notes](docs/CONSOLE_IMPLEMENTATION.md).

### Provider per-model credentials and app references (pending validation)

Backend migration 0032 adds encrypted per-model API key overrides, provider-key inheritance, model-scoped route invalidation, application reference counts and deletion protection for referenced models. Existing issuer key volume is shared with MCP. Native API LLM Stage remains responsible for official API calls. New UI requires prototype approval; actual model inference probes and production acceptance remain pending. See [implementation notes](docs/CONSOLE_IMPLEMENTATION.md).

### Provider model generation probes (pending validation)

Migration 0033 persists text and structured function-call probe results through the existing Native API LLM Stage and official provider adapters. The API cascade must be paused and drained; no external tools are executed. Route/credential version changes mark prior observations stale. UI changes require prototype approval; real-provider deployment validation remains pending. See [implementation notes](docs/CONSOLE_IMPLEMENTATION.md).

### Provider tool continuation and thinking evidence (pending validation)

Migration 0034 adds a nullable model-owned thinking override. The `tool_loop` and `thinking` probes verify a bounded synthetic tool-result continuation and actual request-scoped reasoning evidence, respectively. No diagnostic reasoning content is stored. Deploy matching Native Head/API LLM Worker versions; real-provider acceptance and approved UI implementation remain pending. See [implementation notes](docs/CONSOLE_IMPLEMENTATION.md).

### Provider observed usage and account balance (pending validation)

Migration 0035 adds request-level observed token usage, pinned historical model attribution, deduplication, missing-usage counts, date/app/key/model filters, and the official read-only DeepSeek balance API. Other presets explicitly return unsupported until an appropriate verified account API is available. Observed usage is not a complete billing statement. Upgrade Console DB and Native Head; UI requires prototype approval. See [implementation notes](docs/CONSOLE_IMPLEMENTATION.md).

### Managed API ASR (pending validation)

Migration 0036 adds optional per-app ASR bindings for managed API cascades and an independent CPU `asr-api` worker for SiliconFlow, vLLM and Xinference official committed-audio transcription APIs. Gateway requires an acknowledged native route before forwarding input, with encrypted DB credentials and no silent local fallback. This is not streaming ASR; local ASR stays loaded. Deploy matched versions, opt in explicitly, and validate on real audio/providers. UI requires prototype approval. See [implementation notes](docs/CONSOLE_IMPLEMENTATION.md).

### API ASR timing and worker operations (pending validation)

Remote ASR seeds the same request-local timing origin as subsequent Native stages, and its committed transcription round-trip is retained in Console traces. Monitor reports the auxiliary CPU worker separately; Stage Control supports drained independent restarts verified through the Head-side Unix socket and bounded log preview. No new DB migration or UI changes. Actual ASR model probes and real speech acceptance remain pending.

### Independent API ASR probes and recognition observations (pending validation)

Migration 0037 adds signed ASR-only probes through the production Worker with a short test recording and known reference text, and a separate recognition-attempt ledger for successes, empty results, failures, cancellations and unknown outcomes independent of assistant responses. Historical attribution, per-provider filters and per-session traces are retained without storing audio or transcripts. UI requires prototype approval; real-provider speech and streaming ASR validation remain pending. See [implementation notes](docs/CONSOLE_IMPLEMENTATION.md).

### Approved Provider UI v1.8 (pending validation)

Implement the approved compact provider catalog, inline supported-account balance refresh, model switches, batch add and clickable referenced-app popovers. Existing owner permissions remain intact; other referenced apps expose only read-only binding metadata to issuer admins. Add independent ASR/LLM configuration, ASR attempt records and auxiliary CPU worker operations. No new migration. Hidden backend capabilities remain available. See [implementation notes](docs/CONSOLE_IMPLEMENTATION.md).
