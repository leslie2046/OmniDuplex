# Pipecat Cascade (experimental)

Independent deployment. The CPU gateway image is built on the separate pipecat branch of leslie2046/vllm-omni; no changes to the inference runtime or AURA/E2E branches. See https://github.com/leslie2046/vllm-omni/blob/pipecat/PIPECAT_BUILD.md. The
gateway uses Pipecat 1.18.0's Silero VAD and local Smart Turn v3 analyzer APIs
with a custom JSON WebSocket orchestration layer (not Pipecat's stock Pipeline).
ASR is turn-based; LLM and TTS stream, TTS segments by punctuation or length.
No visual input. Tool execution reuses the existing WebUI Function/MCP registry.

```sh
cp .env.pipecat.example .env.pipecat
# edit cache, image, GPU and ROUTER URL as needed
sh scripts/pipecat.sh prepare
# manually stop AURA/MiniCPM if sharing GPU
sh scripts/pipecat.sh start
sh scripts/pipecat.sh smoke
docker compose -p omniduplex-v2 -f docker-compose.v2.yml up -d --no-deps --force-recreate --pull never webui
sh scripts/pipecat.sh webui-connect
```

Choose Pipecat under WebUI Settings / Voice. Router must be reachable from the
container (host gateway address, not loopback-only); use an internal reachable
URL or configure host binding/firewall. It must list both configured model IDs
and support streaming OpenAI tool_calls with the correct model parser. If using
external ASR/TTS, set URLs and run prepare-gateway then gateway-only instead of prepare/start. Prepare pulls published images and caches model weights; no dependency installation or source bind mount at runtime. Existing .env.pipecat files must update PIPECAT_IMAGE to 60.171.108.62:6000/leslie2046/pipecat-gateway:pipecat-v1.18.0-1. The gateway source under gateway/pipecat is retained as the development reference; sync changes to the packaging branch and publish a new image tag before deployment.
Default LLM qwen3.5-9b; judge qwen3.5-4b. The configurable three-priority judge
prompt is a new implementation, not a byte-for-byte copy of the benchmark v2
prompt. NO or judge errors suppress replies by default. Semantic interruption
waits for completed Smart Turn + ASR + YES; instant stops at confirmed VAD onset.
Disabled suppresses input replies while active. Playback ACK estimates queued
audio completion; cancelled partial spoken text is not committed as history.
Logs include cascade.metric for ASR, Smart Turn, Judge, LLM first token and TTS.
Existing chat TTFT/TTFA use ASR completion as baseline; current gateway sends
transcription after judge decision, so browser figures exclude judge time.
No GPU qualification yet; L20 budgets are starting points, start with one
session. No guarantee of adequate VRAM alongside existing router services.

## Dynamic MCP relay

The Pipecat gateway relays MCP GET, POST and DELETE requests to administrator-approved HTTPS origins. To enable it, configure `.env.pipecat` and recreate the gateway.

```ini
PIPECAT_MCP_PROXY_KEY=<random secret>
PIPECAT_MCP_ALLOWED_ORIGINS=https://mcp.juhe.cn
```

The shared WebUI Nginx forwards `/mcp-relay` to the gateway. Compatible browser clients send `"proxy":"dynamic"` in the server configuration and supply the relay key. The client sends the target URL and MCP headers with each request. The gateway validates HTTPS certificates and rejects redirects.
