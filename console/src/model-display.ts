import {useQuery} from '@tanstack/react-query'
import {request} from './client'
import type {ApiResponse,Schema} from './api-contract'
import type {LlmChoice} from './llm-catalog'

type Role='asr'|'judge'|'llm'|'tts'|'codec'
export type LocalInventory=ApiResponse<'/api/me/apps/local-models'>
type BindingDraft=Pick<Schema['AppView'],'model'|'provider_model_id'|'asr_model_id'|'tts_model_id'>

export function useLocalModels(userId:string|number,enabled:boolean){
  return useQuery({queryKey:['local-models',userId],enabled,staleTime:15_000,retry:false,
    queryFn:({signal})=>request<LocalInventory>('/api/me/apps/local-models',undefined,undefined,undefined,signal)})
}

export function modelName(item:{provider_name:string;model_id:string}){
  const {provider_name:provider,model_id:id}=item
  return provider+' / '+(id.toLowerCase().startsWith(provider.toLowerCase()+'/')?id.slice(provider.length+1):id)
}
export function localName(id?:string|null){
  if(!id)return undefined
  const slash=id.indexOf('/')
  return slash<0?'本地推理 / '+id:id.slice(0,slash)+' / '+id.slice(slash+1)
}

export function localModel(inventory:LocalInventory|undefined,draft:BindingDraft|undefined,role:Role){
  if(!draft||draft.model!=='cascade'&&draft.model!=='aura')return undefined
  const managed=draft.model==='cascade'&&Boolean(draft.provider_model_id||draft.asr_model_id||draft.tts_model_id)
  return localName(inventory?.[draft.model]?.[managed?'managed':'local']?.[role])
}

export function llmChoiceName(choice:LlmChoice,inventory:LocalInventory|undefined){
  if(choice.model_id!=='local'||!(choice.binding_id===null||choice.binding_id==='local-llm'))return choice.label
  const id=inventory?.cascade?.[choice.binding_id===null?'local':'managed']?.llm
  const name=localName(id)
  return name?choice.label+' · '+name:choice.label
}
