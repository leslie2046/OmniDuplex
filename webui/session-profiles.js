// Named profiles contain settings, never API keys or MCP credentials.
export function scrubToolConfig(value){
 const data=JSON.parse(value);
 function walk(x){
   if(Array.isArray(x))return x.map(walk);
   if(x&&typeof x==="object"){
     const out={};
     for(const [k,v] of Object.entries(x)){
       if(["__proto__","constructor","prototype"].includes(k)||/^(headers|authorization|api[_-]?key|token|secret|password|credential|proxy[_-]?key)$/i.test(k))continue;
       if(["url","endpoint","server_url"].includes(k)&&typeof v==="string"){
         const u=new URL(v);u.username="";u.password="";u.search="";u.hash="";
         // Endpoint paths can be bearer capabilities too. Require re-entry for all remote tools.
         out[k]=u.origin+"/";continue;
       }
       out[k]=walk(v);
     }
     return out;
   }
   return x;
 }
 return JSON.stringify(walk(data),null,2);
}
export function makeProfile(name,values){
 if(typeof name!=="string"||!name.trim()||name.length>80)throw Error("配置名称必须为 1–80 字");
 return {version:1,name:name.trim(),values};
}
export function validateProfile(p,allowed){
 if(!p||p.version!==1||typeof p.name!=="string"||!p.name.trim()||p.name.length>80||!p.values||typeof p.values!=="object"||Array.isArray(p.values))throw Error("不支持的配置格式");
 const values={};
 for(const [k,v] of Object.entries(p.values)){
   if(!allowed.has(k))continue;
   if(typeof v!=="string"&&typeof v!=="boolean")throw Error("无效配置字段："+k);
   if(typeof v==="string"&&v.length>120000)throw Error("配置字段过长");
   values[k]=["functionConfig","mcpConfig"].includes(k)?scrubToolConfig(v):v;
 }
 return makeProfile(p.name,values);
}
