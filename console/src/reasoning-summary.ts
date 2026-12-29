import {realtimeId} from './realtime-input-reference'
export const reasoningDelta='response.reasoning_summary_text.delta'
export const reasoningDone='response.reasoning_summary_text.done'
type ReasoningStatus='in_progress'|'completed'|'cancelled'|'failed'
export type ReasoningSummary={id:string;responseId:string;segmentId:string;text:string;status:ReasoningStatus;duration_ms?:number}
type Wire={type:string;response_id?:unknown;segment_id?:unknown;delta?:unknown;status?:unknown;duration_ms?:unknown}
const MAX_SEGMENTS=16
const MAX_CHARACTERS=16000

// Only an actual live non-speech response can create cards. Content does not
// enter normal output callbacks, packet timing, the debug log or persistence.
export class ReasoningSummaries{
  private live?:string
  private records=new Map<string,ReasoningSummary>()
  private counter=0
  constructor(private publish:(record:ReasoningSummary)=>void,private expected=false){}
  open(responseId:string){
    if(this.live===responseId)return
    this.finish(this.live,'cancelled')
    this.live=responseId
    this.records.clear()
  }
  accept(event:Wire){
    const responseId=realtimeId(event.response_id),segmentId=realtimeId(event.segment_id)
    if(!responseId||!segmentId||responseId!==this.live)return
    const previous=this.records.get(segmentId)
    if(previous&&previous.status!=='in_progress')return
    if(!previous&&this.records.size>=MAX_SEGMENTS)return
    const old=previous??{id:'reasoning:'+this.counter++,responseId,segmentId,text:'',status:'in_progress' as const}
    let next:ReasoningSummary
    if(event.type===reasoningDelta){
      if(typeof event.delta!=='string'||!event.delta||(!previous&&!event.delta.trim()))return
      const text=old.text+event.delta.slice(0,MAX_CHARACTERS-old.text.length)
      if(text===old.text)return
      next={...old,text}
    }else if(event.type===reasoningDone){
      const status=event.status
      if(status!=='completed'&&status!=='cancelled'&&status!=='failed')return
      const duration=event.duration_ms
      next={...old,status,...(typeof duration==='number'&&Number.isFinite(duration)&&duration>=0?{duration_ms:duration}:{})}
    }else return
    this.records.set(segmentId,next)
    this.publish(next)
  }
  finish(id:string|undefined,status:Exclude<ReasoningStatus,'in_progress'>,allowAbsent=true){
    if(!id||id!==this.live)return
    if(this.expected&&allowAbsent&&status==='completed'&&!this.records.size)this.publish({id:'reasoning:'+this.counter++,responseId:id,segmentId:'',text:'',status})
    for(const record of this.records.values())if(record.status==='in_progress')this.publish({...record,status})
    this.records.clear()
    this.live=undefined
  }
  stop(failed=false){this.finish(this.live,failed?'failed':'cancelled')}
}
