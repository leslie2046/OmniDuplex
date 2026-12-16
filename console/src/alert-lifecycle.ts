import type {ApiResponse} from './api-contract'
type History=ApiResponse<'/api/admin/inference/alerts'>
export type AlertEvent=History['events'][number]
export type AlertState=History['active'][number]
export type ResolvedAlert={trigger?:AlertEvent; recovery:AlertEvent}

// The server returns a bounded event window, newest first. Only correlate by
// the persisted identity, not the display subject (GPU indices can be reused).
export function alertLifecycles(events:AlertEvent[]){
  const open=new Map<string,AlertEvent>()
  const resolved:ResolvedAlert[]=[]
  for(const event of [...events].sort((a,b)=>a.id-b.id)){
    if(event.transition==='firing'){
      if(event.alert_key)open.set(event.alert_key,event)
    }else{
      const trigger=event.alert_key?open.get(event.alert_key):undefined
      resolved.push({trigger,recovery:event})
      if(event.alert_key)open.delete(event.alert_key)
    }
  }
  return {open,resolved:resolved.reverse()}
}
export function alertDuration(trigger:AlertEvent|undefined,recovery:AlertEvent){
  if(!trigger)return '—'
  const seconds=Math.floor((Date.parse(recovery.created_at)-Date.parse(trigger.created_at))/1000)
  if(!Number.isFinite(seconds)||seconds<0)return '—'
  return seconds>=3600?Math.floor(seconds/3600)+' 小时 '+Math.floor(seconds%3600/60)+' 分':seconds>=60?Math.floor(seconds/60)+' 分 '+seconds%60+' 秒':seconds+' 秒'
}
