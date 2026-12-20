import {useQuery} from '@tanstack/react-query'
import {request} from './client'
import type {ApiResponse} from './api-contract'

export type LlmChoice=ApiResponse<'/api/me/apps/available-api-models'>[number]

export function useLlmCatalog(userId:number|string,enabled:boolean){
  const query=useQuery({queryKey:['available-api-models',userId],enabled,
    queryFn:async({signal})=>{
      const choices=await request<LlmChoice[]>('/api/me/apps/available-api-models',undefined,undefined,undefined,signal)
      if(!Array.isArray(choices)||choices.some(choice=>!choice||typeof choice.label!=='string'||!Array.isArray(choice.binding_ids)))
        throw Error('LLM 模型目录格式不兼容')
      return choices
    }})
  return {...query,choices:query.isSuccess?query.data:[]}
}

export function findLlmChoice(choices:LlmChoice[],binding:string|null,apiSpeech=false){
  if(binding===null&&apiSpeech)return choices.find(choice=>choice.default_for_api_speech)
  return choices.find(choice=>choice.binding_ids.includes(binding))
}

export function selectableLlmChoices(choices:LlmChoice[],apiSpeech:boolean){
  const managed=apiSpeech&&choices.find(choice=>choice.default_for_api_speech)
  return managed&&managed.binding_id!==null?choices.filter(choice=>choice.binding_id!==null):choices
}

export function llmPlaceholder(catalog:ReturnType<typeof useLlmCatalog>,binding?:string|null){
  if(catalog.isPending)return '正在读取模型目录…'
  if(catalog.isError)return '模型目录读取失败'
  if(binding)return '当前绑定不可用'
  return catalog.choices.length?'选择模型':'暂无可选模型'
}
