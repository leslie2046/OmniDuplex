// WebUI only prepares declarations; all MCP network I/O belongs to Head.
export function serverMcpDeclarations(raw) {
 let cfg;
 try{cfg=JSON.parse(raw||"{}");}catch{throw Error("MCP Servers JSON 格式错误，请检查双引号及多余逗号");}
 if(!cfg||typeof cfg!=="object"||Array.isArray(cfg))throw Error("MCP 配置必须为 JSON 对象");
 const servers=cfg.mcpServers;
 if(!servers||typeof servers!=="object"||Array.isArray(servers))throw Error("mcpServers 必须为 JSON 对象");
 const result=[];
 for(const [label,v] of Object.entries(servers)){
   if(!v||typeof v!=="object"||Array.isArray(v))throw Error("MCP 服务配置必须为对象");
   if(v.enabled===false)continue;
   if(!/^[A-Za-z0-9_-]{1,64}$/.test(label))throw Error("无效 MCP 服务名称");
   const endpoint=v.endpoint||v.server_url||v.url;
   let parsed;try{parsed=new URL(endpoint);}catch{throw Error(label+": 请填写有效 MCP URL");}
   if(!["http:","https:"].includes(parsed.protocol)||parsed.username||parsed.password||parsed.hash)throw Error(label+": MCP URL 必须为 HTTP(S)");
   if(v.transport&&v.transport!=="streamable-http")throw Error(label+": 当前仅支持 Streamable HTTP");
   const allow=v.allowedTools??[],deny=v.disabledTools??[];
   if(![allow,deny].every(x=>Array.isArray(x)&&x.every(y=>typeof y==="string")))throw Error(label+": 工具过滤必须为字符串数组");
   const timeout=v.requestTimeoutMs??3000;
   if(!Number.isInteger(timeout)||timeout<1000||timeout>30000)throw Error(label+": 超时必须为 1000–30000 毫秒");
   if(v.headers!==undefined&&(!v.headers||typeof v.headers!=="object"||Array.isArray(v.headers)||Object.values(v.headers).some(x=>typeof x!=="string")))throw Error(label+": Headers 必须为字符串映射");
   const auth=v.authorization??v.token;
   if(auth!==undefined&&(typeof auth!=="string"||!auth.trim()||Object.keys(v.headers||{}).some(k=>k.toLowerCase()==="authorization")))throw Error(label+": 请仅填写一种 Authorization");
   result.push({type:"mcp",server_label:label,server_url:endpoint,transport:"streamable-http",allowed_tools:allow,disabled_tools:deny,timeout_ms:timeout,require_approval:"never",...(v.headers?{headers:v.headers}:{}),...(auth!==undefined?{authorization:auth}:{})});
 }
 if(result.length>4)throw Error("每个会话最多 4 个 MCP 服务");
 return result;
}
export function redactMcpDeclarations(tools){
 return tools.map(t=>t?.type==="mcp"?{type:"mcp",server_label:t.server_label,transport:t.transport,server_url:"[redacted]",headers:"[redacted]"}:t);
}
