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

Stop the existing profile before switching; Head warm restart is not supported.
```sh
PUSH=1 sh scripts/unified.sh build
sh scripts/stages.sh cascade_judge_9b stop
sh scripts/stages.sh cascade_judge_api start
sh scripts/stages.sh cascade_judge_api ps
sh scripts/stages.sh cascade_judge_api logs head
```

The LLM logical stage runs inside Head without a GPU engine. Qwen3-1.7B model
configuration is reused as ingress metadata only (already cached for Judge).
Other stages use their normal headless containers. Native pipeline routing,
sentence forwarding, cancellation and tool ledger remain in use. API requests
use standard messages/tools and SSE; provider reasoning fields are ignored.
Top-k, min-p, repetition penalty and thinking controls are not forwarded in
this portable mode. Usage is provider-reported; token-by-token TPS/TPOT
is unavailable. The input context guard is a byte-based approximation;
the remote service enforces its actual token limit.

This is a test candidate, not a production-validated feature. Verify text,
voice, multi-turn, tool follow-up, cancellation, errors, and local profile
regression. Multiple simultaneously deployed selectable pipelines remain
future work; the current WebUI still targets the one running server profile.
