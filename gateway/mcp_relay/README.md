# Native MCP relay
Browser still owns MCP protocol and tools. Optional authenticated CPU relay supports Streamable HTTP and legacy SSE. No vLLM changes.
Set in .env.unified:
```dotenv
OMNI_MCP_PROXY_KEY=<random secret>
OMNI_MCP_ALLOWED_ORIGINS=https://mcp.juhe.cn
OMNI_MCP_PROXY_ALIASES='{"juhe":"https://mcp.juhe.cn"}'
```
Use trusted HTTPS origins only; the administrator trusts their DNS and service endpoints. No redirects, cookies or ambient proxies. Protect WebUI with HTTPS. Alias requests use the same authenticated relay and must also match the origin allowlist. Browser credentials are not stored by relay. Do not commit secrets.
For existing stage deployment: git pull, then scripts/stages.sh cascade_judge_9b restart mcp-relay and restart webui (via sh). No model restart. Initial CPU image build needs network access to Python image and pip packages. Direct MCP remains available without the relay.

### Package download timeout
The relay build defaults to Tencent's PyPI mirror. Override `MCP_PIP_INDEX_URL`, `MCP_PIP_TIMEOUT` (seconds), and `MCP_PIP_RETRIES` in `.env.unified` if needed. To use upstream PyPI, set `MCP_PIP_INDEX_URL=https://pypi.org/simple`. Rebuild only the relay with `sh scripts/stages.sh cascade_judge_9b restart mcp-relay`.

### Default Juhe MCP configuration
Native Cascade WebUI preloads the enabled Juhe MCP entry (alias `juhe`, 3000 ms, all tools). Configure the alias and trusted origin above, set `OMNI_MCP_JUHE_TOKEN` in the private .env.unified and enter the relay access key in the UI. The relay inserts the token only for the authenticated Juhe alias and exact HTTPS /mcp endpoint when no token was supplied. No token is embedded in frontend assets. Until configured, discovery of the default enabled entry may fail; disable the entry when not using Juhe. Restart mcp-relay after changing environment. Existing explicit token URLs remain supported.
