# Dynamic MCP relay
The browser remains the MCP protocol client; gateway relays GET/POST/DELETE to trusted HTTPS origins. No per-server nginx edits. Disabled until a secret and an administrator allowlist are configured.
```ini
PIPECAT_MCP_PROXY_KEY=<random secret>
PIPECAT_MCP_ALLOWED_ORIGINS=https://mcp.juhe.cn,https://dify.njueai.cn:8443
```
Set in .env.pipecat, recreate gateway, reload/recreate WebUI nginx. In WebUI tools settings enable dynamic proxy and enter the relay key, or set `"proxy":"dynamic"` per server. Original URL and MCP headers remain in the browser configuration; they are transmitted to the relay for each request, not persisted there. Existing static aliases still work. Direct mode remains default. Do not allow origins you do not control/trust, including origins with access to private services or arbitrary redirects/proxies. Relay does not follow redirects; HTTPS certificate validation remains enabled. This design trusts administrator-approved origins and their DNS; it is not a general-purpose internet proxy. Protect the public WebUI with HTTPS/authentication.
