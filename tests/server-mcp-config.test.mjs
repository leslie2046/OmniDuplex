import test from "node:test";
import assert from "node:assert/strict";
import {serverMcpDeclarations,redactMcpDeclarations} from "../webui/server-mcp-config.js";
test("legacy proxy flags never route browser MCP and credentials remain in declaration",()=>{
 const result=serverMcpDeclarations(JSON.stringify({mcpServers:{juhe:{enabled:true,execution:"client",proxy:"dynamic",url:"https://example.com/mcp?token=secret",headers:{Authorization:"Bearer abc"}}}}));
 assert.equal(result.length,1);assert.equal(result[0].server_url,"https://example.com/mcp?token=secret");
 assert.equal(result[0].headers.Authorization,"Bearer abc");assert.equal(result[0].proxy,undefined);
 assert.ok(!JSON.stringify(redactMcpDeclarations(result)).includes("secret"));
});
test("disabled servers ignored and unsupported transports rejected",()=>{
 assert.deepEqual(serverMcpDeclarations('{"mcpServers":{"off":{"enabled":false}}}'),[]);
 assert.throws(()=>serverMcpDeclarations('{"mcpServers":{"bad":{"endpoint":"https://example.com/sse","transport":"sse"}}}'),/Streamable HTTP/);
 assert.throws(()=>serverMcpDeclarations('{bad}'),/JSON/);
});
