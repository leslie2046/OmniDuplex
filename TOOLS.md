# Function Call and MCP (AURA 2.0)

The browser declares tools through session.update.tools, handles response.output_item.done function calls, calls the same-origin CPU gateway, returns conversation.item.create/function_call_output, and issues response.create after the original response is terminal and playback is drained. A new user utterance abandons pending browser continuation; remote tool execution may already have happened. Limit 5 tool rounds plus one error follow-up. Vision ticks pause during tool execution. No arbitrary HTTP tool, shell, or automatic robot action is enabled.

Deploy from the existing project:
```sh
git pull --ff-only
cp -n deploy/mcp.example.json deploy/mcp.json
# For initial built-ins only, use an empty mcpServers object instead of the example.
printf '%s\n' '{"mcpServers":{}}' > deploy/mcp.json
docker compose -p omniduplex-v2 -f docker-compose.v2.yml build tools
WEB_BIND=0.0.0.0 docker compose -p omniduplex-v2 -f docker-compose.v2.yml up -d --no-deps tools webui
docker compose -p omniduplex-v2 -f docker-compose.v2.yml exec webui nginx -t
docker compose -p omniduplex-v2 -f docker-compose.v2.yml exec webui nginx -s reload
```
Do not overwrite an existing MCP config. Refresh and reconnect. Built-ins: calculator and current_datetime. Test "请调用计算器计算 12345 乘以 6789" and "现在几点？". Tool panel lists names and protocol log has tool.start/tool.finish.

MCP: edit deploy/mcp.json from example, set TOOL_GATEWAY_TOKEN in .env to a random secret (required before MCP is advertised or executed), optionally set MCP_BEARER_TOKEN to the full Authorization header value (e.g. Bearer xyz), recreate tools only. Enter gateway token in WebUI (kept in memory, not localStorage). Upstream credentials never enter the browser. Streamable HTTP and legacy SSE supported, no stdio/OAuth discovery. Only explicit allowTools names are enabled. Use trusted read-only tools; annotations are not security guarantees. Do not expose state-changing robot controls to an unauthenticated or proactive model. Gateway token protects tool API, not existing Realtime endpoint. Use HTTPS and restrict access to WebUI. For multiple independent upstream secrets extend Compose environment. Config and .env must not be committed.

The current integration is experimental; browser, actual AURA tool call and MCP endpoint need end-to-end validation. It does not solve incremental TTS or semantic barge-in.
