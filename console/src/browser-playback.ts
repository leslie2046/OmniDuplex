import {responseInputReference,type RealtimeInputReference} from './realtime-input-reference'
/**
 * Local, best-effort observation of the Web Audio output-device timeline.
 * A timestamp crossing a scheduled source start is not a microphone/loopback
 * measurement and must not be presented as proof that a person heard sound.
 */
export type BrowserPlaybackMetrics={
  browser_packet_to_playback_ms:number
  browser_asr_to_playback_ms:number|null
  browser_endpoint_to_playback_ms:number|null
}
export type BrowserPlaybackRecord=BrowserPlaybackMetrics&{response_id:string;response_ref?:string}
type Event=RealtimeInputReference & {type:string;response_id?:string;item_id?:string;input_item_id?:string;transcript?:string;text?:string;response?:{id:string}}
type Anchor={asr?:number;endpoint?:number}
type Pending={start:number;received:number;input?:string}
const MAX_MS=120000
const ASR_EVENTS=new Set(['conversation.item.input_audio_transcription.completed',
  'conversation.item.input_audio_transcription.done','input_audio_transcript.done','asr.transcript'])
const validId=(v:unknown):v is string=>typeof v==='string'&&v.length>0&&v.length<=256
function put<K,V>(map:Map<K,V>,key:K,value:V,limit:number){
  map.delete(key);map.set(key,value)
  while(map.size>limit)map.delete(map.keys().next().value!)
}
const elapsed=(from:number|undefined,to:number):number|null=>
  from!==undefined&&Number.isFinite(to-from)&&to>=from&&to-from<=MAX_MS?Math.round(to-from):null

export class BrowserPlayback {
  private inputs=new Map<string,Anchor>()
  private links=new Map<string,string>()
  private ambiguous=new Map<string,true>()
  private seen=new Map<string,true>()
  private pending=new Map<string,Pending>()
  private records=new Map<string,BrowserPlaybackRecord>()
  private offers=new Map<string,string>()
  private timer?:number
  private context?:AudioContext

  constructor(private emit:(row:BrowserPlaybackRecord)=>void,
    private report:(event:{type:string;response_ref:string}&BrowserPlaybackMetrics)=>void){}

  observe(e:Event,at:number){
    const key=validId(e.item_id)?e.item_id:e.input_item_id
    if(validId(key)){
      const anchor=this.inputs.get(key)||{}
      if(e.type==='input_audio_buffer.speech_stopped'&&anchor.endpoint===undefined){
        anchor.endpoint=at;put(this.inputs,key,anchor,128)
      }else if(ASR_EVENTS.has(e.type)&&typeof (e.transcript??e.text)==='string'&&(e.transcript??e.text)!.trim()&&anchor.asr===undefined){
        anchor.asr=at;put(this.inputs,key,anchor,128)
      }
    }
    const rid=e.response_id||e.response?.id
    const {inputId,conflict}=responseInputReference(e)
    if(validId(rid)&&!this.ambiguous.has(rid)){
      const previous=this.links.get(rid), pending=this.pending.get(rid)
      if(conflict||(previous&&inputId&&previous!==inputId)){
        this.links.delete(rid)
        put(this.ambiguous,rid,true,512)
        if(pending) pending.input=undefined
      }else if(inputId){
        put(this.links,rid,inputId,512)
        if(pending) pending.input=inputId
      }
    }
  }

  track(ctx:AudioContext,id:string,start:number,received:number){
    if(!validId(id)||this.seen.has(id))return
    put(this.seen,id,true,4096)
    if(ctx.state!=='running'||typeof ctx.getOutputTimestamp!=='function')return
    this.context=ctx
    put(this.pending,id,{start,received,input:this.links.get(id)},64)
    if(this.timer===undefined)this.timer=window.setInterval(()=>this.sample(),20)
    this.sample()
  }

  private idle(){
    if(!this.pending.size&&this.timer!==undefined){
      clearInterval(this.timer);this.timer=undefined
    }
  }

  private sample(){
    const ctx=this.context
    if(!ctx||ctx.state!=='running'){this.cancel();return}
    const now=performance.now()
    let stamp:AudioTimestamp
    try{stamp=ctx.getOutputTimestamp()}catch{this.cancel();return}
    for(const [id,p] of this.pending){
      if(now-p.received>MAX_MS){this.pending.delete(id);continue}
      const ct=stamp.contextTime,pt=stamp.performanceTime
      if(typeof ct!=='number'||typeof pt!=='number'||!Number.isFinite(ct)||!Number.isFinite(pt)||
        ct<p.start||pt<=0||pt>now+5||now-pt>1000)continue
      this.pending.delete(id)
      // Interpolate across the observed clock crossing. A late/stale sample or
      // a discontinuity in the clocks is not evidence of a reliable onset.
      if(ct-p.start>1)continue
      const onset=pt-(ct-p.start)*1000
      const packet=elapsed(p.received,onset)
      if(packet===null)continue
      const anchor=p.input?this.inputs.get(p.input):undefined
      const asr=anchor?.asr!==undefined&&anchor.asr<=p.received?elapsed(anchor.asr,onset):null
      const endpoint=anchor?.endpoint!==undefined&&anchor.endpoint<=p.received?elapsed(anchor.endpoint,onset):null
      const row={response_id:id,browser_packet_to_playback_ms:packet,
        browser_asr_to_playback_ms:asr,browser_endpoint_to_playback_ms:endpoint}
      put(this.records,id,row,128)
      this.publish(id)
    }
    this.idle()
  }

  offer(id:unknown,ref:unknown){
    if(!validId(id)||typeof ref!=='string'||!/^[a-f0-9]{64}$/.test(ref))return
    if(this.records.get(id)?.response_ref)return
    put(this.offers,id,ref,128)
    if(this.records.has(id))this.publish(id)
  }

  private publish(id:string){
    const row=this.records.get(id)
    if(!row)return
    const ref=this.offers.get(id)
    if(ref&&!row.response_ref){
      const linked={...row,response_ref:ref}
      this.records.set(id,linked)
      this.offers.delete(id)
      this.emit(linked)
      const {response_id,response_ref,...metrics}=linked
      this.report({type:'console.performance.playback',response_ref,...metrics})
    }else this.emit(row)
  }

  cancel(id?:string){
    if(id)this.pending.delete(id)
    else this.pending.clear()
    this.idle()
  }
}
