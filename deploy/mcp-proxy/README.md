# MCP same-origin relay

Browser still owns discovery, sessions and tool execution. Optional `proxy` is an administrator-defined Nginx route alias, not an arbitrary URL relay.

1. Copy `deploy/mcp-proxy/example.conf.example` to `deploy/mcp-proxy/myserver.conf`.
2. Change the location alias, proxy_pass upstream, and Host to the trusted MCP origin. For plain HTTP remove the TLS directives. Restrict upstream paths further if the origin hosts other services. Use HTTPS for secrets.
3. Recreate only WebUI to mount the new directory; reconnect it to the shared network with `sh scripts/pipecat.sh webui-connect`.
4. In MCP JSON use the actual upstream URL and matching alias:
```json
{"mcpServers":{"myserver":{"url":"https://mcp.example.com/mcp","proxy":"myserver","transport":"streamable-http","headers":{"Authorization":"Bearer YOUR_KEY"},"allowedTools":[]}}}
```
For legacy SSE set transport to sse and URL to the upstream SSE endpoint. Relative message endpoints are resolved against the original upstream URL; cross-origin endpoints are rejected. The proxy forwards GET/POST/DELETE, streaming bodies and session headers. No CORS headers are required because browser requests are same-origin.

Protect WebUI with authentication and HTTPS before exposing it. Proxy aliases are static and administrator-managed; never allow user-supplied upstream hosts. Nginx forwards Authorization to the configured origin; avoid using browser-facing Basic Auth as upstream credentials, and configure the outer proxy to separate its authentication from MCP Authorization. No inference server changes.
