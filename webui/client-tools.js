// Browser-owned registry. Optional same-origin MCP relay bypasses browser CORS.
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
 constructor(config){this.url=endpoint(config.url??config.endpoint);this.headers=headers(config.headers);this.id=0;this.protocol="2025-03-26";this.session=null;this.proxy=config.proxy??null;this.relayKey=config.relayKey??"";this.authenticatedRelay=Boolean(config.authenticatedRelay);this.timeout=Math.max(1000,Math.min(120000,Number(config.requestTimeoutMs)||30000));if(this.proxy!==null&&!/^[A-Za-z0-9_-]{1,64}$/.test(this.proxy))throw Error("Invalid MCP proxy alias");}
 requestUrl(value){const target=new URL(value,this.url);if(target.origin!==new URL(this.url).origin||target.username||target.password)throw Error("Unsafe MCP endpoint");return this.proxy&&this.proxy!=="dynamic"?"/mcp-proxy/"+this.proxy+target.pathname+target.search:target.href;}
 request(value,options={}){const target=this.requestUrl(value);if(this.proxy!=="dynamic"&&!(this.authenticatedRelay&&this.proxy))return fetch(target,options);if(!this.relayKey)throw Error("请填写 MCP 动态代理访问密钥");return fetch("/mcp-relay",{...options,headers:{"X-Omni-Mcp-Key":this.relayKey,"X-Omni-Mcp-Url":new URL(value,this.url).href,"X-Omni-Mcp-Headers":JSON.stringify(options.headers||{}),...(this.proxy!=="dynamic"?{"X-Omni-Mcp-Alias":this.proxy}:{})}});}
 async rpc(method,params={},signal,notification=false){
   const id=++this.id;const body={jsonrpc:"2.0",method,params,...(notification?{}:{id})};
   const h={...this.headers,"Content-Type":"application/json","Accept":"application/json, text/event-stream","MCP-Protocol-Version":this.protocol};
   if(this.session)h["Mcp-Session-Id"]=this.session;
   const deadline=AbortSignal.timeout(this.timeout);const combined=signal?AbortSignal.any([signal,deadline]):deadline;
   const r=await this.request(this.url,{method:"POST",headers:h,body:JSON.stringify(body),signal:combined,redirect:"error",credentials:"omit"});
   this.session=r.headers.get("Mcp-Session-Id")||this.session;
   const msg=await readRpc(r,id);if(notification)return;
   if(!msg||msg.id!==id||msg.error)throw Error(msg?.error?.message||"Invalid MCP response");return msg.result;
 }
 async init(signal){const result=await this.rpc("initialize",{protocolVersion:this.protocol,capabilities:{},clientInfo:{name:"OmniDuplex-Web",version:"1.0"}},signal);if(!result?.protocolVersion)throw Error("MCP initialize failed");this.protocol=result.protocolVersion;await this.rpc("notifications/initialized",{},signal,true);}
 async tools(signal){let cursor,all=[];for(let i=0;i<10;i++){const r=await this.rpc("tools/list",cursor?{cursor}:{},signal);all.push(...(r.tools||[]));cursor=r.nextCursor;if(!cursor)return all;}throw Error("MCP pagination limit");}
 async close(){if(!this.session)return;try{await this.request(this.url,{method:"DELETE",headers:{...this.headers,"Mcp-Session-Id":this.session,"MCP-Protocol-Version":this.protocol},credentials:"omit",redirect:"error",signal:AbortSignal.timeout(3000)});}catch{}this.session=null;}
}
// Legacy MCP HTTP+SSE: a persistent GET stream carries JSON-RPC replies.
export class SseMcpClient extends McpClient {
 constructor(config){super(config);this.protocol="2024-11-05";this.pending=new Map();this.controller=null;this.messageUrl=null;this.timeout=Number(config.requestTimeoutMs)||15000;this.timeout=Math.max(1000,Math.min(60000,this.timeout));}
 async init(signal){
   this.controller=new AbortController();
   const abort=()=>this.controller?.abort();
   signal?.addEventListener("abort",abort,{once:true});
   if(signal?.aborted)abort();
   try{
     const opened=new Promise((resolve,reject)=>{this.openResolve=resolve;this.openReject=reject;});
     const stream=this.readStream().catch(err=>this.fail(err));
     this.stream=stream;
     await opened;
     await super.init(signal);
   }catch(err){await this.close();throw err;}
   finally{signal?.removeEventListener("abort",abort);}
 }
 async readStream(){
   const r=await this.request(this.url,{headers:{...this.headers,Accept:"text/event-stream"},signal:this.controller.signal,credentials:"omit",redirect:"error",cache:"no-store"});
   if(!r.ok)throw Error("SSE GET HTTP "+r.status);
   if(!(r.headers.get("content-type")||"").includes("text/event-stream"))throw Error("Expected SSE response");
   const reader=r.body.getReader(),decoder=new TextDecoder();let buffer="";
   try{
     while(true){
       const chunk=await reader.read();
       buffer+=decoder.decode(chunk.value||new Uint8Array(),{stream:!chunk.done});
       if(buffer.length>1000000)throw Error("SSE event too large");
       let match;
       while((match=/\r?\n\r?\n/.exec(buffer))){
         const block=buffer.slice(0,match.index);buffer=buffer.slice(match.index+match[0].length);
         const lines=block.split(/\r?\n/);
         const kind=lines.find(x=>x.startsWith("event:"))?.slice(6).trim()||"message";
         const data=lines.filter(x=>x.startsWith("data:")).map(x=>x.slice(5).trimStart()).join("\n");
         if(!data)continue;
         if(kind==="endpoint"){
           const target=new URL(data,this.url);
           if(target.origin!==new URL(this.url).origin||target.username||target.password)throw Error("Unsafe SSE message endpoint");
           this.messageUrl=target.href;this.openResolve?.();this.openResolve=null;this.openReject=null;
         }else if(kind==="message"){
           const msg=JSON.parse(data);const p=this.pending.get(msg.id);if(p)p.finish(msg.error?Error(msg.error.message||"MCP error"):null,msg.result);
         }
       }
       if(chunk.done)throw Error("MCP SSE stream closed");
     }
   }finally{await reader.cancel().catch(()=>{});}
 }
 fail(err){
   this.openReject?.(err);this.openReject=null;this.openResolve=null;this.messageUrl=null;
   for(const p of this.pending.values())p.finish(err);
 }
 async rpc(method,params={},signal,notification=false){
   if(!this.messageUrl)throw Error("SSE endpoint unavailable");
   const id=++this.id,body={jsonrpc:"2.0",method,params,...(notification?{}:{id})};
   const timeout=AbortSignal.timeout(this.timeout);
   const combined=AbortSignal.any([timeout,this.controller.signal,...(signal?[signal]:[])]);
   if(combined.aborted)throw Error("MCP request cancelled");
   let reply;
   if(!notification){
     reply=new Promise((resolve,reject)=>{
       const cancel=()=>finish(Error("MCP request timeout or cancelled"));
       const finish=(err,value)=>{this.pending.delete(id);combined.removeEventListener("abort",cancel);err?reject(err):resolve(value);};
       this.pending.set(id,{finish});combined.addEventListener("abort",cancel,{once:true});
     });
     // A stream reply can arrive before POST completes.
     reply.catch(()=>{});
   }
   try{
     const r=await this.request(this.messageUrl,{method:"POST",headers:{...this.headers,"Content-Type":"application/json"},body:JSON.stringify(body),signal:combined,credentials:"omit",redirect:"error"});
     if(!r.ok)throw Error("SSE POST HTTP "+r.status);
     if(notification)return;
     return await reply;
   }catch(err){this.pending.get(id)?.finish(err);throw err;}
 }
 async close(){this.controller?.abort();this.fail(Error("MCP SSE session closed"));this.controller=null;}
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
   for(const [name,cfg] of Object.entries(servers)){let client;try{if(!validName(name))throw Error("Invalid MCP server ID");if(!cfg||typeof cfg!=="object"||Array.isArray(cfg))throw Error("MCP server config must be an object");if(cfg.enabled===false)continue;if(cfg.transport&&!["streamable-http","sse"].includes(cfg.transport))throw Error("Unsupported MCP transport");const allow=cfg.allowedTools??cfg.allowTools;const deny=cfg.disabledTools??[];if(!Array.isArray(allow)||!Array.isArray(deny)||[...allow,...deny].some(x=>typeof x!=="string"))throw Error("Set allowedTools (or allowTools) explicitly; [] allows all");client=cfg.transport==="sse"?new SseMcpClient(cfg):new McpClient(cfg);this.clients.push(client);await client.init(signal);const tools=await client.tools(signal);for(const t of tools.filter(t=>(!allow.length||allow.includes(t.name))&&!deny.includes(t.name))){const alias=((cfg.toolNamePrefix??("mcp_"+name+"_"))+t.name).replace(/[^A-Za-z0-9_-]/g,"_").slice(0,64);this.add({type:"function",name:alias,description:t.description||t.name,parameters:t.inputSchema},async(args,s)=>{const result=await client.rpc("tools/call",{name:t.name,arguments:args},s);return JSON.stringify({ok:!result.isError,text:(result.content||[]).filter(x=>x.type==="text").map(x=>x.text).join("\n"),structured:result.structuredContent}).slice(0,12000);},"mcp");}}catch(e){if(client){await client.close();this.clients=this.clients.filter(c=>c!==client);}errors.push(name+": "+(e instanceof TypeError?"Network request failed (check CORS, TLS, DNS, proxy alias or connectivity)":e.message));}}
   return {tools:[...this.routes.values()].map(x=>x.spec),errors};
 }
 async run(name,args,signal){const route=this.routes.get(name);if(!route)throw Error("Tool not registered");return await route.run(args,signal);}
}
