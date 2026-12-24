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
// Keep a complete nonmatching namespace; never silently turn an ambiguous
// repository ID into a different model. Redundant names like Qwen/Qwen3 collapse.
export function localName(id:string|null|undefined,role:Role){
  const prefix='本地'+(role==='judge'?'Judge':role.toUpperCase())+'/'
  if(!id)return prefix+'型号未上报'
  const [namespace,name]=id.split('/')
  return prefix+(name&&name.toLowerCase().startsWith(namespace.toLowerCase())?name:id)
}

export function localModelId(inventory:LocalInventory|undefined,draft:BindingDraft|undefined,role:Role){
  if(!draft||draft.model!=='cascade'&&draft.model!=='aura')return undefined
  const managed=draft.model==='cascade'&&Boolean(draft.provider_model_id||draft.asr_model_id||draft.tts_model_id)
  return inventory?.[draft.model]?.[managed?'managed':'local']?.[role]
}

export function localModel(inventory:LocalInventory|undefined,draft:BindingDraft|undefined,role:Role){
  if(!draft||draft.model!=='cascade'&&draft.model!=='aura')return undefined
  return localName(localModelId(inventory,draft,role),role)
}

export function llmChoiceId(choice:LlmChoice,inventory:LocalInventory|undefined){
  if(choice.model_id!=='local'||!(choice.binding_id===null||choice.binding_id==='local-llm'))return undefined
  return inventory?.cascade?.[choice.binding_id===null?'local':'managed']?.llm
}
export function llmChoiceName(choice:LlmChoice,inventory:LocalInventory|undefined){
  if(choice.model_id!=='local'||!(choice.binding_id===null||choice.binding_id==='local-llm'))return choice.label
  const name=localName(llmChoiceId(choice,inventory),'llm')
  const route=choice.label.split(' · ')[1]
  return route?name+' · '+route:name
}

// History is already stored as provider / model for API and local identities.
// Only an explicitly unbound role can be formatted as local. Never use current inventory.
export function historicalLocalId(label:string){
  const [provider,...rest]=label.split(' / ')
  if(!rest.length)return label
  return provider==='本地推理'?rest.join(' / '):provider+'/'+rest.join(' / ')
}
export function historyModel(label:string|null|undefined,binding:string|null|undefined,role:Role){
  if(binding&&!(role==='llm'&&binding==='local'))return label??binding
  if(!label)return '服务默认（型号未记录）'
  return localName(historicalLocalId(label),role)
}
