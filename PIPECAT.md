# Pipecat Cascade (experimental)

Independent deployment; no Dockerfile, no changes to the vLLM-Omni fork. The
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
external ASR/TTS, set URLs and use gateway-only instead of start. Prepare installs
a persistent Python venv and caches weights. Offline start does not pip install.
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
