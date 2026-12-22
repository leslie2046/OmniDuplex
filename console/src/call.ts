import type { ApiBody } from './api-contract'
import captureUrl from './capture.js?url&no-inline'
import { request } from './client'
import type { RealtimeModel } from './app-modes'
import { BrowserPlayback, type BrowserPlaybackRecord } from './browser-playback'
import type { LiveTrace, RealtimeResponseLink } from './playground-turns'
import {realtimeId, responseInputReference, type RealtimeInputReference} from './realtime-input-reference'

export type Line = {id:string, speaker:string, text:string, channel:string, inputId?:string, responseId?:string, at?:string}
export type PlaygroundOverrides={temperature?:number;max_tokens?:number;tts_speaker?:string;tts_instruct?:string;tts_parameters?:Record<string,string|number|boolean>;overlap_policy?:'barge_in_on_speech'|'listen_only'}
export type ToolRecord = {call_id:string;name:string;request_id:string;status:string;elapsed_ms?:number;responseId?:string;inputId?:string;arguments?:string;output?:string}
export type InputTiming={startedAt?:number;endpointAt?:number;speechEndAt?:number}
export type PacketTiming={textAt?:number;audioAt?:number}
type Events = {
  performance?:(record:LiveTrace)=>void
  response?:(link:RealtimeResponseLink)=>void
  playback?:(record:BrowserPlaybackRecord)=>void
  tool?:(record:ToolRecord)=>void
  inputTiming?:(id:string,timing:InputTiming)=>void
  packetTiming?:(id:string,timing:PacketTiming)=>void
  level?:(rms:number)=>void
  waiting:(value:boolean)=>void
  interruptible?:(value:boolean)=>void
  speaking?:(value:boolean)=>void
  connected:()=>void
  ended:(error?:string)=>void
  transcript:(line:Line,append:boolean)=>void
  event?:(direction:'发送'|'接收',type:string,raw:string)=>void
}

const settings = {
  modalities:['text','audio'],
  input_audio_format:'pcm16', output_audio_format:'pcm16', sample_rate_hz:16000,
  audio:{input:{sample_rate_hz:16000},output:{sample_rate_hz:24000}},
  playback_commit_policy:'ack_only',
  extra_body:{auto_response:false}
}

export class Call {
  private abort = new AbortController()
  private context?:AudioContext
  private stream?:MediaStream
  private capture?:AudioWorkletNode
  private socket?:WebSocket
  private timeout?:number
  private heartbeat?:number
  private ready=false
  private playback=new Map<AudioBufferSourceNode,string>()
  private cursor=new Map<string,number>()
  private nextStart=0
  private inputMs=0
  private muted=false
  private currentResponse?:string
  private interrupted=new Set<string>()

  private replyTimeout?:number
  private pendingInput?:string
  private turn=0
  private lastSpeech?:number
  private speechFrames=0
  private speechEnd?:number
  private textResponses=new Map<string,string>()

  private timing:BrowserPlayback

  constructor(private events:Events,private textOnly:boolean) {
    this.timing=new BrowserPlayback(record=>this.events.playback?.(record),event=>this.send(event))
  }

  private async openMicrophone() {
    const ctx=this.context=new AudioContext()
    ctx.onstatechange=()=>{if(ctx.state!=='running')this.timing.cancel()}
    await ctx.resume()
    if(this.abort.signal.aborted) return
    const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true,noiseSuppression:true,autoGainControl:true}})
    if(this.abort.signal.aborted) {
      stream.getTracks().forEach(track=>track.stop())
      return
    }
    this.stream=stream
    stream.getAudioTracks()[0].onended=()=>this.stop('麦克风已断开。')
    await ctx.audioWorklet.addModule(captureUrl)
    if(this.abort.signal.aborted) return
    const capture=this.capture=new AudioWorkletNode(ctx,'capture',{numberOfOutputs:0})
    ctx.createMediaStreamSource(stream).connect(capture)
    capture.port.onmessage=({data})=>{
      if(!this.ready) return
      if((this.socket?.bufferedAmount??0)>128000) return this.stop('网络拥堵，请重新连接。')
      const samples=new Int16Array(data)
      const rms=this.muted||!samples.length?0:Math.sqrt(samples.reduce((sum,sample)=>sum+(sample/32768)**2,0)/samples.length)
      this.events.level?.(rms)
      const now=performance.now()
      // Match WebUI's estimate from at least five active frames in one speech run.
      if(rms>=.008) {
        if(this.lastSpeech===undefined||now-this.lastSpeech>=300){this.speechFrames=0;this.speechEnd=undefined}
        this.lastSpeech=now
        if(++this.speechFrames>=5)this.speechEnd=now
      }
      this.inputMs+=20
      this.send({type:'input_audio_buffer.append',audio:btoa(String.fromCharCode(...new Uint8Array(data))),
        format:'pcm16',sample_rate_hz:16000,duration_ms:20,audio_end_ms:this.inputMs})
    }
  }

  async start(appId:string,model:RealtimeModel,csrf:string,instructions:string,inheritOutput=false,override:PlaygroundOverrides={}) {
    let error='无法使用麦克风，请检查浏览器权限、音频设备和 HTTPS 连接。'
    try {
      if(!this.textOnly) await this.openMicrophone()
      if(this.abort.signal.aborted) return
      this.timeout=window.setTimeout(()=>this.stop('连接超时，请稍后重试。'),20000)
      error='无法获取通话票据，请检查应用权限后重试。'
      try {
        await request('/v1/realtime/tickets',csrf,{app_id:appId} satisfies ApiBody<'/v1/realtime/tickets','post'>,'POST',this.abort.signal)
      } catch (cause) {
        if (model==='aura'&&cause instanceof Error) error=cause.message
        throw cause
      }
      if(this.abort.signal.aborted) return
      error='无法连接实时网关，请检查服务配置。'
      const url=new URL('/v1/realtime',location.origin)
      url.searchParams.set('model',model)
      url.protocol=location.protocol==='https:'?'wss:':'ws:'
      const socket=this.socket=new WebSocket(url)
      const extra_body=model==='aura'?
        {...settings.extra_body,presence_penalty:0,repetition_penalty:1}:{...settings.extra_body}
      const sampling={
        ...(override.temperature!=null?{temperature:override.temperature}:{}),
        ...(override.max_tokens!=null?{[model==='aura'?'max_response_output_tokens':'max_tokens']:override.max_tokens}:{})
      }
      const extras={...extra_body,...(!this.textOnly&&override.tts_speaker?{tts_speaker:override.tts_speaker}:{}),
        ...(!this.textOnly&&override.tts_instruct?{tts_instruct:override.tts_instruct}:{}),
        ...(override.tts_parameters&&Object.keys(override.tts_parameters).length?{tts_parameters:override.tts_parameters}:{})}
      const prompt=instructions.trim()?{instructions}:{}
      const session=this.textOnly?
        {model,modalities:['text'],turn_detection:null,extra_body:extras,...sampling,...prompt}:
        {...settings,model,extra_body:extras,...sampling,...prompt,
          ...(override.overlap_policy?{overlap_policy:override.overlap_policy}:{}),
          ...(inheritOutput?{modalities:undefined}:{})}
      socket.onopen=()=>this.send({type:'session.update',session})
      socket.onclose=event=>this.stop(event.code===1013&&event.reason==='capacity_exhausted'?'平台并发已满，请稍后重新连接。':this.ready?'连接已断开，请重新连接。':error)
      socket.onmessage=({data})=>{
        const received=performance.now()
        let payload
        try { payload=JSON.parse(data) }
        catch {
          this.events.event?.('接收','无效 JSON',String(data))
          this.stop('无法处理实时服务返回的数据。')
          return
        }
        this.events.event?.('接收',typeof payload?.type==='string'?payload.type:'unknown',data)
        try { this.receive(payload,received) }
        catch { this.stop('无法处理实时服务返回的数据。') }
      }
    } catch { this.stop(error) }
  }

  sendText(value:string) {
    const text=value.trim()
    if(!text||!this.ready||this.pendingInput||this.currentResponse||
      this.socket?.readyState!==WebSocket.OPEN) return false
    const id='item_'+(++this.turn)
    this.pendingInput=id
    this.events.inputTiming?.(id,{startedAt:performance.now()})
    this.send({type:'conversation.item.create',item:{
      id,type:'message',role:'user',content:[{type:'input_text',text}]
    }})
    this.send({type:'response.create'})
    this.events.transcript({id,speaker:'我',text,channel:'text',inputId:id},false)
    this.events.waiting(true)
    this.replyTimeout=window.setTimeout(()=>this.stop('等待回复超时，请重新连接。'),60000)
    return true
  }

  mute(value:boolean) {
    this.muted=value
    if(value){this.events.speaking?.(false);this.events.level?.(0)}
    this.stream?.getAudioTracks().forEach(track=>{track.enabled=!value})
  }

  private interruptTarget() {
    if(!this.ready||this.textOnly)return
    if(this.currentResponse)return this.currentResponse
    const ids=new Set([...this.playback.values()].filter(Boolean))
    if(ids.size===1)return ids.values().next().value
  }

  private syncInterrupt() { this.events.interruptible?.(Boolean(this.interruptTarget())) }

  private clearOutput(id?:string) {
    this.timing.cancel(id)
    for(const [source,response] of this.playback) {
      if(id&&response!==id)continue
      this.playback.delete(source)
      source.stop()
    }
    if(!this.playback.size)this.nextStart=0
  }

  interrupt() {
    const id=this.interruptTarget()
    if(!id||this.socket?.readyState!==WebSocket.OPEN)return
    this.interrupted.add(id)
    if(this.interrupted.size>128)this.interrupted.delete(this.interrupted.values().next().value!)
    if(this.currentResponse===id)this.currentResponse=undefined
    this.clearOutput(id)
    this.syncInterrupt()
    this.send({type:'output_audio_buffer.clear',response_id:id})
  }

  stop=(error?:string)=>{
    if(this.abort.signal.aborted) return
    this.abort.abort()
    this.ready=false
    this.events.speaking?.(false)
    this.syncInterrupt()
    clearTimeout(this.timeout)
    clearInterval(this.heartbeat)
    clearTimeout(this.replyTimeout)
    this.timing.cancel()
    this.stream?.getTracks().forEach(track=>track.stop())
    this.capture?.port.close()
    if(this.socket) {
      this.socket.onmessage=this.socket.onopen=this.socket.onclose=null
      this.socket.close()
    }
    void this.context?.close()
    this.events.ended(error)
  }

  private send(event:{type:string;[key:string]:unknown}) {
    if(this.socket?.readyState===WebSocket.OPEN) {
      const raw=JSON.stringify(event)
      this.socket.send(raw)
      this.events.event?.('发送',event.type,raw)
    }
  }

  private receive(e:RealtimeInputReference & {type:string,response_id?:string,response?:{id:string,status:string},item_id?:string,
    input_item_id?:string,console_mcp_pending?:boolean,trace?:LiveTrace,playback_response_id?:string,error?:{code?:string},call_id?:string,name?:string,request_id?:string,status?:string,elapsed_ms?:number,delta?:string,text?:string,transcript?:string,audio?:string,sample_rate_hz?:number,arguments?:string,output?:string,item?:{id?:string},is_final?:boolean},received:number) {
    const type=e.type
    if(!this.textOnly){
      this.timing.observe(e,received)
      if(type==='input_audio_buffer.speech_stopped'){
        const inputId=realtimeId(e.item_id)||realtimeId(e.input_item_id)||realtimeId(e.item?.id)
        const speechEndAt=this.speechEnd!==undefined&&received>=this.speechEnd&&received-this.speechEnd<=15000?this.speechEnd:undefined
        if(inputId)this.events.inputTiming?.(inputId,{endpointAt:received,speechEndAt})
        this.lastSpeech=this.speechEnd=undefined
        this.speechFrames=0
      }
      if(type==='input_audio_buffer.speech_started'&&this.ready&&!this.muted)this.events.speaking?.(true)
      else if(type==='input_audio_buffer.speech_stopped'||type==='input_audio_buffer.committed'||type==='input_audio_buffer.cleared')this.events.speaking?.(false)
    }
    const id=realtimeId(e.response_id)||realtimeId(e.response?.id)||''
    if(!this.textOnly&&type==='response.created'&&id&&!this.interrupted.has(id)){
      this.currentResponse=id
      this.syncInterrupt()
    }else if(!this.textOnly&&type==='response.done'&&this.currentResponse===id){
      this.currentResponse=undefined
      this.syncInterrupt()
    }
    const reference=responseInputReference(e)
    const link=this.textOnly&&this.pendingInput&&!reference.inputId&&!reference.conflict?{inputId:this.pendingInput}:reference
    if(id&&link.inputId&&(link.inputId===this.pendingInput||this.textResponses.has(id))){
      if(this.textResponses.size>=128&&!this.textResponses.has(id))this.textResponses.delete(this.textResponses.keys().next().value!)
      this.textResponses.set(id,link.inputId)
    }
    if(id&&(link.inputId||link.conflict||type==='response.done'))this.events.response?.({id,...link,status:type==='response.done'?e.response?.status:undefined})
    if(type==='error'&&e.error?.code==='capacity_exhausted') return this.stop('平台并发已满，请稍后重新连接。')
    if(type==='error'||(type==='response.done'&&e.response?.status==='failed'))
      return this.stop('实时服务处理失败，请重试。')
    if(type==='console.performance.response') {
      if(e.trace&&typeof e.trace.id==='string'&&e.trace.stages&&typeof e.trace.stages==='object') {
        this.events.performance?.({...e.trace,responseId:realtimeId(e.playback_response_id)})
        if(!this.textOnly)this.timing.offer(e.playback_response_id,e.trace.id)
      }
      return
    }
    if(type==='console.mcp.started'||type==='console.mcp.completed') {
      if(realtimeId(e.call_id)&&typeof e.call_id==='string'&&typeof e.name==='string'&&typeof e.request_id==='string'&&typeof e.status==='string')
        this.events.tool?.({call_id:e.call_id,name:e.name,request_id:e.request_id,status:e.status,
          elapsed_ms:Number.isFinite(e.elapsed_ms)?e.elapsed_ms:undefined,responseId:id||undefined,inputId:link.inputId,
          arguments:typeof e.arguments==='string'?e.arguments:undefined,output:typeof e.output==='string'?e.output:undefined})
      return
    }
    if(this.pendingInput&&type==='response.done'&&e.console_mcp_pending!==true&&
      (this.textOnly||link.inputId===this.pendingInput||this.textResponses.get(id)===this.pendingInput)) {
      clearTimeout(this.replyTimeout)
      this.replyTimeout=undefined
      this.pendingInput=undefined
      this.events.waiting(false)
    }
    if((type==='session.created'||type==='session.updated')&&!this.ready) {
      this.ready=true
      clearTimeout(this.timeout)
      this.heartbeat=window.setInterval(()=>this.send({type:'session.heartbeat'}),30000)
      this.events.connected()
    } else if(type==='output_audio_buffer.cleared'||(type==='response.done'&&e.response?.status==='cancelled')) {
      if(!id||this.currentResponse===id)this.currentResponse=undefined
      this.clearOutput(id||undefined)
      this.syncInterrupt()
    } else if(type==='response.output_audio.delta'||type==='response.audio.delta') {
      const data=e.delta||e.audio
      if(id&&data&&!this.interrupted.has(id))this.events.packetTiming?.(id,{audioAt:received})
      if(!this.textOnly&&data&&!this.interrupted.has(id))this.play(data,e.sample_rate_hz??24000,id,received,e.item_id)
    } else if(/input_audio_transcription|input_audio_transcript|asr\.transcript/.test(type)) {
      const text=e.transcript??e.text??e.delta
      const asrId=realtimeId(e.item_id)||realtimeId(e.input_item_id)
      if(asrId&&text&&(/completed|done|final/.test(type)||e.is_final===true||type==='asr.transcript'))
        this.events.inputTiming?.(asrId,{startedAt:received})
      if(text) this.events.transcript({speaker:'我',channel:'asr',id:'in-'+(asrId||''),text,inputId:asrId},
        type.endsWith('.delta')&&e.transcript===undefined&&e.text===undefined)
    } else if(/^response\.(output_)?(audio_transcript|text)\.(delta|done)$/.test(type)) {
      const text=e.transcript??e.text??e.delta
      if(id&&text?.trim()&&!this.interrupted.has(id))this.events.packetTiming?.(id,{textAt:received})
      if(text) this.events.transcript({speaker:'助手',channel:type.includes('audio')?'audio':'text',
        id:'out-'+(this.textOnly?(this.textResponses.get(id)??this.pendingInput??id):id||e.item_id||''),
        text,responseId:id||undefined},type.endsWith('.delta'))
    }
  }

  private play(data:string,rate:number,id:string,received:number,item?:string) {
    const ctx=this.context!
    const pcm=new Int16Array(Uint8Array.from(atob(data),c=>c.charCodeAt(0)).buffer)
    const buffer=ctx.createBuffer(1,pcm.length,rate)
    const channel=buffer.getChannelData(0)
    for(let i=0;i<pcm.length;i++) channel[i]=pcm[i]/32768
    const source=ctx.createBufferSource()
    source.buffer=buffer
    source.connect(ctx.destination)
    this.playback.set(source,id)
    this.syncInterrupt()
    const end=(this.cursor.get(id)??0)+buffer.duration*1000
    this.cursor.set(id,end)
    source.onended=()=>{
      if(!this.playback.delete(source))return
      this.syncInterrupt()
      if(!id||!this.ready)return
      this.send({type:'playback.ack',response_id:id,item_id:item,played_ms:Math.round(end),committed_ms:Math.round(end)})
    }
    this.nextStart=Math.max(ctx.currentTime,this.nextStart)
    source.start(this.nextStart)
    this.timing.track(ctx,id,this.nextStart,received)
    this.nextStart+=buffer.duration
  }
}
