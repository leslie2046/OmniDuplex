/**
 * Explicit request provenance exposed by Native. A response can carry the
 * link when created, or on a later model event from its own request.
 */
import type {ResponseTrace} from './performance'
type NativeHint = {reason?:unknown;model_listen?:unknown;vllm_omni?:{
  omniduplex_input_item_id?:unknown;listen_source?:unknown;stage_metrics?:ResponseTrace['stages']
}}
export type RealtimeInputReference = NativeHint & {
  input_item_id?:unknown
  metadata?:NativeHint
  response?:{metadata?:NativeHint & {duplex_event?:NativeHint & {input_item_id?:unknown;realtime_item_id?:unknown}}}
}
export const realtimeId=(value:unknown):string|undefined=>
  typeof value==='string'&&value.length>0&&value.length<=256?value:undefined

export function responseInputReference(event:RealtimeInputReference):{inputId?:string;conflict?:boolean} {
  const response=event.response?.metadata,duplex=response?.duplex_event
  const hints=[event.input_item_id,duplex?.input_item_id,duplex?.realtime_item_id,
    ...[event,event.metadata,response,duplex].map(c=>c?.vllm_omni?.omniduplex_input_item_id)]
  const refs=new Set(hints.map(realtimeId).filter((id):id is string=>Boolean(id)))
  if(refs.size>1)return {conflict:true}
  return {inputId:refs.values().next().value}
}
