// Presentation-only presets: no credential, model or outbound request is created
// until an administrator explicitly saves a provider using the existing API.
import type { ApiResponse } from './api-contract'

type Catalog=ApiResponse<'/api/admin/providers'>
type Provider=Catalog['providers'][number]
type Connection=Catalog['connections'][number]
type Preset={id:string;name:string;baseUrl:string;aliases:readonly string[];logo:string;local:boolean}

export const providerPresets:readonly Preset[]=[
  {id:'siliconflow',name:'硅基流动',baseUrl:'https://api.siliconflow.cn/v1',aliases:['siliconflow','siliconcloud','硅基流动'],logo:new URL('../../docs/design/console/ui/provider-logos/siliconflow.ico',import.meta.url).href,local:false},
  {id:'deepseek',name:'DeepSeek',baseUrl:'https://api.deepseek.com',aliases:['deepseek'],logo:new URL('../../docs/design/console/ui/provider-logos/deepseek.ico',import.meta.url).href,local:false},
  {id:'xinference',name:'Xinference',baseUrl:'http://127.0.0.1:9997/v1',aliases:['xinference'],logo:new URL('../../docs/design/console/ui/provider-logos/xinference.png',import.meta.url).href,local:true},
  {id:'vllm',name:'vLLM',baseUrl:'http://127.0.0.1:8000/v1',aliases:['vllm'],logo:new URL('../../docs/design/console/ui/provider-logos/vllm.ico',import.meta.url).href,local:true},
  {id:'qwen',name:'千问',baseUrl:'https://dashscope.aliyuncs.com/compatible-mode/v1',aliases:['qwen','千问','通义千问','dashscope','阿里云百炼'],logo:new URL('../../docs/design/console/ui/provider-logos/qianwen.svg',import.meta.url).href,local:false},
  {id:'minimax',name:'MiniMax',baseUrl:'https://api.minimaxi.com/v1',aliases:['minimax'],logo:new URL('../../docs/design/console/ui/provider-logos/minimax.svg',import.meta.url).href,local:false},
]

const normalize=(s:string)=>s.trim().toLowerCase()
export function presetFor(name:string){
  return providerPresets.find(p=>p.aliases.includes(normalize(name)))
}

// Keep real provider records authoritative. Missing presets are placeholders,
// never database IDs, and cannot be used by model or inference operations.
export function withProviderPresets(providers:Provider[]):Provider[]{
  const missing=providerPresets.filter(p=>!providers.some(row=>presetFor(row.name)?.id===p.id))
  return [...providers,...missing.map(p=>({
    id:'preset:'+p.id,name:p.name,base_url:p.baseUrl,connection_ref:null,
    enabled:false,configured:false,version:0,models:[]
  }))]
}

export function pendingPreset(provider?:Provider){
  return providerPresets.find(p=>provider?.id==='preset:'+p.id)
}

// The selected slot is only a suggested form value. Never infer a credential
// from a provider name or auto-bind when several slots share an address.
export function suggestedConnection(p:Preset,connections:Connection[]){
  const named=connections.find(c=>normalize(c.ref)===p.id)
  if(named)return named
  const matches=connections.filter(c=>c.base_url.replace(/\/+$/,'')===p.baseUrl)
  return matches.length===1?matches[0]:undefined
}
