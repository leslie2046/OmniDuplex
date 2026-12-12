# Experimental API LLM pipeline

Run only the native split-stage deployment. Configure `.env.unified` on the server:
```dotenv
OMNI_EXPERIMENTAL_CASCADE=1
OMNI_LLM_API_BASE_URL=http://127.0.0.1:8099/v1
OMNI_LLM_API_KEY=
OMNI_LLM_API_MODEL=qwen3.5-9b
```
Use the exact model ID advertised by the remote router. The root must include
`/v1` if the provider uses that prefix. Do not enter credentials in WebUI.

Build an image that includes `llm-api` and set `OMNI_IMAGE` to that image in
`.env.unified`. Before switching profiles or upgrading the former in-Head API
deployment, stop the profile currently running on the host.

```sh
PUSH=0 sh scripts/unified.sh build
sh scripts/stages.sh cascade_judge_api stop    # For an existing API deployment
sh scripts/stages.sh cascade_judge_api start
sh scripts/stages.sh cascade_judge_api ps
sh scripts/stages.sh cascade_judge_api verify
```

The startup script reports elapsed time for each stage. Head waits for the GPU
workers to attach before serving Realtime requests. Container startup checks
the installed compatibility patches. The build and `verify` run the full
runtime checks.

Stage 2 runs in the CPU-only `llm-api` container, which owns the provider
credentials and streams results to Head over a private Unix socket. Head
routes requests through the native StagePool, forwards sentences to TTS and
handles the tool ledger. It reuses the Judge model configuration as ingress
metadata. The remaining model stages use their normal headless containers.
API requests use standard messages and tools with SSE. Tool follow-up replays
the provider's original tool IDs and available continuation metadata. The
metadata stays in the server-side tool exchange and out of transcripts and TTS.

```sh
sh scripts/stages.sh cascade_judge_api logs llm-api
sh scripts/stages.sh cascade_judge_api restart llm-api
```

Restarting `llm-api` interrupts in-flight API requests. The next request
connects to the restarted worker. Startup and `verify` check the local socket.
Send a text message to verify the provider, then test voice and tool follow-up.
For HTTP 400, the worker logs the status, number of tools and the last message
role. The error can also identify recognized fields such as
`reasoning_content` or `tool_call_id`. A last role of `tool` identifies a
rejected tool follow-up.

Top-k, min-p, repetition penalty and thinking controls are not forwarded in
this portable mode. Usage is provider-reported; token-by-token TPS/TPOT
is unavailable. The input context guard is a byte-based approximation;
the remote service enforces its actual token limit.

Deployment testing confirmed text and voice replies, incremental TTS, and
interruption. Live tool follow-up, multiturn, failure handling, and local-profile
regression still need verification. The current WebUI targets one running
server profile.
