// Browser-owned registry. URLs and credentials never go through the inference server.
const validName=n=>typeof n==="string"&&/^[A-Za-z0-9_-]{1,64}$/.test(n);
function endpoint(value){const u=new URL(value);if(!["https:","http:"].includes(u.protocol)||u.username||u.password)throw Error("Invalid HTTP endpoint");return u.href;}
function headers(value){if(value===undefined)return {};if(!value||typeof value!=="object"||Array.isArray(value)||Object.values(value).some(v=>typeof v!=="string"))throw Error("headers must be string values");return value;}
async function readRpc(r,id){
 if(!r.ok)throw Error("MCP HTTP "+r.status);
 if(r.status===202||r.status===204)return null;
 if((r.headers.get("content-type")||"").includes("text/event-stream")){
   const reader=r.body.getReader(),decoder=new TextDecoder();let buffer="";
   try{while(true){const chunk=await reader.read();buffer+=decoder.decode(chunk.value||new Uint8Array(),{stream:!chunk.done});if(buffer.length>1000000)throw Error("MCP response too large");buffer=buffer.replace(/\r\n/g,"\n");let i;while((i=buffer.indexOf("\n\n"))>=0){const block=buffer.slice(0,i);buffer=buffer.slice(i+2);const data=block.split("\n").filter(x=>x.startsWith("data:")).map(x=>x.slice(5).trimStart()).join("\n");if(data){const msg=JSON.parse(data);if(msg.id===id)return msg;}}if(chunk.done)break;}}finally{await reader.cancel().catch(()=>{});}
   throw Error("MCP stream ended without response");
 }
 return await r.json();
}
export class McpClient {
 constructor(config){this.url=endpoint(config.url??config.endpoint);this.headers=headers(config.headers);this.id=0;this.protocol="2025-03-26";this.session=null;}
 async rpc(method,params={},signal,notification=false){
   const id=++this.id;const body={jsonrpc:"2.0",method,params,...(notification?{}:{id})};
   const h={...this.headers,"Content-Type":"application/json","Accept":"application/json, text/event-stream","MCP-Protocol-Version":this.protocol};
   if(this.session)h["Mcp-Session-Id"]=this.session;
   const r=await fetch(this.url,{method:"POST",headers:h,body:JSON.stringify(body),signal,redirect:"error",credentials:"omit"});
   this.session=r.headers.get("Mcp-Session-Id")||this.session;
   const msg=await readRpc(r,id);if(notification)return;
   if(!msg||msg.id!==id||msg.error)throw Error(msg?.error?.message||"Invalid MCP response");return msg.result;
 }
 async init(signal){const result=await this.rpc("initialize",{protocolVersion:this.protocol,capabilities:{},clientInfo:{name:"OmniDuplex-Web",version:"1.0"}},signal);if(!result?.protocolVersion)throw Error("MCP initialize failed");this.protocol=result.protocolVersion;await this.rpc("notifications/initialized",{},signal,true);}
 async tools(signal){let cursor,all=[];for(let i=0;i<10;i++){const r=await this.rpc("tools/list",cursor?{cursor}:{},signal);all.push(...(r.tools||[]));cursor=r.nextCursor;if(!cursor)return all;}throw Error("MCP pagination limit");}
 async close(){if(!this.session)return;try{await fetch(this.url,{method:"DELETE",headers:{...this.headers,"Mcp-Session-Id":this.session,"MCP-Protocol-Version":this.protocol},credentials:"omit",redirect:"error",signal:AbortSignal.timeout(3000)});}catch{}this.session=null;}
}
export function currentDatetime(args={}, now=new Date()){
 if(!args||typeof args!=="object"||Array.isArray(args)||Object.keys(args).some(k=>k!=="timezone"))throw Error("Invalid time arguments");
 const timezone=args.timezone??Intl.DateTimeFormat().resolvedOptions().timeZone;
 if(typeof timezone!=="string"||timezone.length>100)throw Error("Invalid timezone");
 const format=new Intl.DateTimeFormat("zh-CN",{timeZone:timezone,year:"numeric",month:"2-digit",day:"2-digit",weekday:"long",hour:"2-digit",minute:"2-digit",second:"2-digit",hourCycle:"h23"});
 return JSON.stringify({ok:true,datetime:format.format(now),timezone:format.resolvedOptions().timeZone,utc:now.toISOString(),source:"client_clock"});
}
export class ClientRegistry {
 constructor(){this.routes=new Map();this.clients=[];}
 async close(){const clients=this.clients;this.clients=[];this.routes.clear();await Promise.allSettled(clients.map(c=>c.close()));}
 add(spec,run,source="function"){if(!validName(spec.name)||this.routes.has(spec.name)||spec.parameters?.type!=="object")throw Error("Invalid/duplicate tool: "+spec.name);if(this.routes.size>=32)throw Error("32 tool limit");this.routes.set(spec.name,{spec,run,source});}
 async configure(functions,servers,manual,signal){
   await this.close();const errors=[];
   for(const entry of functions){try{const spec=entry.function||entry;const tool={type:"function",name:spec.name,description:spec.description||"",parameters:spec.parameters};const cfg=entry.execution||{type:"manual"};if(cfg.type==="manual")this.add(tool,(args,s)=>manual(tool.name,args,s));else if(cfg.type==="local"&&cfg.handler==="current_datetime"){this.add(tool,(args)=>currentDatetime(args));}else if(cfg.type==="http"){const url=endpoint(cfg.url),h=headers(cfg.headers);this.add(tool,async(args,s)=>{const r=await fetch(url,{method:"POST",headers:{...h,"Content-Type":"application/json"},body:JSON.stringify(args),signal:s,credentials:"omit",redirect:"error"});if(!r.ok)throw Error("HTTP "+r.status);return (await r.text()).slice(0,12000);});}else throw Error("execution must be manual, http, or a supported local handler");}catch(e){errors.push(e.message);}}
   for(const [name,cfg] of Object.entries(servers)){let client;try{if(cfg.transport&&cfg.transport!=="streamable-http")throw Error("Browser supports Streamable HTTP only");if(cfg.enabled===false)continue;const allow=cfg.allowedTools??cfg.allowTools;const deny=cfg.disabledTools??[];if(!Array.isArray(allow)||!Array.isArray(deny)||[...allow,...deny].some(x=>typeof x!=="string"))throw Error("Set allowedTools (or allowTools) explicitly; [] allows all");client=new McpClient(cfg);this.clients.push(client);await client.init(signal);const tools=await client.tools(signal);for(const t of tools.filter(t=>(!allow.length||allow.includes(t.name))&&!deny.includes(t.name))){const alias=((cfg.toolNamePrefix??("mcp_"+name+"_"))+t.name).replace(/[^A-Za-z0-9_-]/g,"_").slice(0,64);this.add({type:"function",name:alias,description:t.description||t.name,parameters:t.inputSchema},async(args,s)=>{const result=await client.rpc("tools/call",{name:t.name,arguments:args},s);return JSON.stringify({ok:!result.isError,text:(result.content||[]).filter(x=>x.type==="text").map(x=>x.text).join("\n"),structured:result.structuredContent}).slice(0,12000);},"mcp");}}catch(e){errors.push(name+": "+(e instanceof TypeError?"Network request failed (check CORS, TLS, DNS or connectivity)":e.message));}}
   return {tools:[...this.routes.values()].map(x=>x.spec),errors};
 }
 async run(name,args,signal){const route=this.routes.get(name);if(!route)throw Error("Tool not registered");return await route.run(args,signal);}
}
