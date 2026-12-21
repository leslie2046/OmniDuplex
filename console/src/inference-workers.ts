import type {Schema} from './api-contract'

export const apiWorkers=[
  {service:'asr-api',field:'api_asr_worker',name:'ASR'},
  {service:'llm-api',field:'api_llm_worker',name:'LLM'},
  {service:'tts-api',field:'api_tts_worker',name:'TTS'},
] as const

export function apiWorkerLabel(service:string){
  const worker=apiWorkers.find(entry=>entry.service===service)
  return worker?`API ${worker.name} Worker`:undefined
}

export function sampledWorkers(snapshot:Schema['Snapshot']|null){
  return apiWorkers.flatMap(({service,field})=>{
    const replicas=snapshot?.[field]
    return replicas?.length?[{service,replicas}]:[]
  })
}
