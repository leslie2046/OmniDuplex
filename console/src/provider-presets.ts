// Fixed catalog mirrored by the backend allowlist; missing rows are unsaved presets.
import type { ApiResponse } from './api-contract'

type Catalog=ApiResponse<'/api/admin/providers'>
type Provider=Catalog['providers'][number]
type Preset={id:string;name:string;baseUrl:string;aliases:readonly string[];logo:string;local:boolean}

export const providerPresets:readonly Preset[]=[
  {id:'vllm',name:'vLLM',baseUrl:'http://127.0.0.1:8000/v1',aliases:['vllm'],logo:new URL('../../docs/design/console/ui/provider-logos/vllm.ico',import.meta.url).href,local:true},
  {id:'qwen',name:'千问',baseUrl:'https://dashscope.aliyuncs.com/compatible-mode/v1',aliases:['qwen','千问','通义千问','dashscope','阿里云百炼'],logo:new URL('../../docs/design/console/ui/provider-logos/qianwen.svg',import.meta.url).href,local:false},
  {id:'deepseek',name:'DeepSeek',baseUrl:'https://api.deepseek.com',aliases:['deepseek'],logo:new URL('../../docs/design/console/ui/provider-logos/deepseek.ico',import.meta.url).href,local:false},
  {id:'siliconflow',name:'硅基流动',baseUrl:'https://api.siliconflow.cn/v1',aliases:['siliconflow','siliconcloud','硅基流动'],logo:new URL('../../docs/design/console/ui/provider-logos/siliconflow.ico',import.meta.url).href,local:false},
  {id:'minimax',name:'MiniMax',baseUrl:'https://api.minimaxi.com/v1',aliases:['minimax'],logo:new URL('../../docs/design/console/ui/provider-logos/minimax.svg',import.meta.url).href,local:false},
  {id:'xinference',name:'Xinference',baseUrl:'http://127.0.0.1:9997/v1',aliases:['xinference'],logo:new URL('../../docs/design/console/ui/provider-logos/xinference.png',import.meta.url).href,local:true},
  {id:'openai',name:'OpenAI',baseUrl:'https://api.openai.com/v1',aliases:['openai'],logo:'',local:false},
  {id:'volcengine',name:'火山引擎',baseUrl:'https://openspeech.bytedance.com',aliases:['volcengine','火山引擎'],logo:new URL('../../docs/design/console/ui/provider-logos/volcengine.svg',import.meta.url).href,local:false},
  {id:'xfyun',name:'讯飞开放平台',baseUrl:'https://cn-huabei-1.xf-yun.com',aliases:['xfyun','讯飞开放平台'],logo:new URL('../../docs/design/console/ui/provider-logos/xunfei.ico',import.meta.url).href,local:false},
]

const normalize=(s:string)=>s.trim().toLowerCase()
export function presetFor(name:string){
  return providerPresets.find(p=>p.aliases.includes(normalize(name)))
}

// Keep real provider records authoritative. Missing presets are placeholders,
// never database IDs, and cannot be used by model or inference operations.
export function withProviderPresets(catalog:Catalog|undefined):Provider[]{
  return providerPresets.filter(p=>p.id!=='openai'||catalog?.providers.some(row=>presetFor(row.name)?.id===p.id)).map(p=>{
    const saved=catalog?.providers.find(row=>presetFor(row.name)?.id===p.id)
    const models=saved?.models??[]
    const known=new Set(models.filter(model=>model.kind==='tts').map(model=>model.model_id))
    const previews=Object.entries(catalog?.tts_presets?.[p.id]??{}).filter(([id])=>!known.has(id))
      .map(([id,tts_inventory]):Provider['models'][number]=>({id:'preset:'+p.id+':'+id,model_id:id,alias:id,
        kind:'tts',enabled:false,version:0,app_count:0,tts_inventory}))
    const asrs=(catalog?.asr_presets?.[p.id]??[]).filter(id=>!models.some(m=>m.kind==="asr"&&m.model_id===id)).map((id):Provider["models"][number]=>({id:"preset:"+p.id+":"+id,model_id:id,alias:id,kind:"asr",enabled:false,version:0,app_count:0,asr_streaming:true}))
    return {...(saved??{id:'preset:'+p.id,name:p.name,base_url:p.baseUrl,connection_ref:null,
      enabled:false,configured:false,has_api_key:false,version:0}),models:[...models,...previews,...asrs]}
  })
}

export function pendingPreset(provider?:Provider){
  return providerPresets.find(p=>provider?.id==='preset:'+p.id)
}


// Keep in sync with backend provider_discovery.supports_discovery.
export function supportsDiscovery(provider:Provider){
  const id=presetFor(provider.name)?.id
  return !['openai','volcengine','xfyun'].includes(id||'')&&(id!=='minimax'||!provider.base_url.endsWith('/anthropic'))
}

export function supportsCustomTTSModels(provider:Provider){
  return presetFor(provider.name)?.id==='vllm'
}
