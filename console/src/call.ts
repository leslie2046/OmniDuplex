import {callDisconnected,knownCallFailure,knownTurnFailure} from './playground-call-errors'
import type { ApiBody } from './api-contract'
import captureUrl from './capture.js?url&no-inline'
import { ApiError, request } from './client'
import type { RealtimeModel } from './app-modes'
import { BrowserPlayback, type BrowserPlaybackRecord } from './browser-playback'
import {recordResponseLink,type ResponseLinks,type LiveTrace,type RealtimeResponseLink} from './playground-turns'
import {realtimeId, responseInputReference, type RealtimeInputReference} from './realtime-input-reference'
import {PlaybackCursor} from './playback-cursor'
import {SemanticPlayback} from './semantic-playback'
import {PlaybackBuffer,defaultPlaybackPreset,type PlaybackDiagnostics,type PlaybackPreset} from './playback-buffer'
import {realtimeGatewayUrl,realtimeSessionFields} from './realtime-wire'
import {ReasoningSummaries,reasoningDelta,reasoningDone,type ReasoningSummary} from './reasoning-summary'

export type Line = {reasoning?:ReasoningSummary,ignored?:boolean,speech?:{status:string;active:boolean},id:string, speaker:string, text:string, channel:string, inputId?:string, responseId?:string, at?:string,provisional?:boolean}
export type TurnParameters={type:'server_vad';silence_duration_ms:number}|{type:'semantic_vad';candidate_silence_ms:number;max_silence_ms:number;completion_threshold:number}
export type TurnOverride={parameters:TurnParameters;preset?:'fast'|'balanced'|'patient'|'custom'}
export type PlaygroundOverrides={turn?:TurnOverride;temperature?:number;max_tokens?:number;tts_speaker?:string;tts_instruct?:string;tts_parameters?:Record<string,string|number|boolean>;overlap_policy?:'barge_in_on_speech'|'listen_only'|'semantic_interrupt';duck_volume?:number}
// Existing client-side active-frame threshold; used for visualization as well as timing.
export const PLAYGROUND_ACTIVE_INPUT_RMS=.008

export type ToolRecord = {call_id:string;name:string;request_id:string;status:string;startedAt?:number;endedAt?:number;elapsed_ms?:number;responseId?:string;inputId?:string;arguments?:string;output?:string}
export type InputTiming={startedAt?:number;endpointAt?:number;speechEndAt?:number;ignored?:LiveTrace['stages'];ignoredNative?:{sessionId:string;requestRef:string}}
export type PacketTiming={textAt?:number;audioAt?:number}
export type GatewayLatency={ttft_ms:number|null;ttfa_ms:number|null}
type OutputAck={request_id:string;audio:boolean;can_update:boolean}
export type OutputMode={audio:boolean;canUpdate:boolean;pending?:boolean;unknown?:boolean;message?:string}
type Events = {
  reasoning?:(record:ReasoningSummary)=>void
  speechCapability?:(available:boolean)=>void
  speechRejected?:(text:string)=>void
  performance?:(record:LiveTrace)=>void
  response?:(link:RealtimeResponseLink)=>void
  playback?:(record:BrowserPlaybackRecord)=>void
  playbackDiagnostics?:(metrics:PlaybackDiagnostics)=>void
  tool?:(record:ToolRecord)=>void
  inputTiming?:(id:string,timing:InputTiming)=>void
  packetTiming?:(id:string,timing:PacketTiming)=>void
  gatewayLatency?:(id:string,timing:GatewayLatency)=>void
  level?:(rms:number)=>void
  waiting:(value:boolean)=>void
  textIgnored?:(ids:Set<string>)=>void
  textNotice?:(message:string)=>void
  activity?:(message:string)=>void
  interruptible?:(value:boolean)=>void
  speaking?:(value:boolean)=>void
  output?:(mode:OutputMode)=>void
  outputChanged?:(message:string)=>void
  turnFailed?:(message:string)=>void
  audioBlocked?:(blocked:boolean)=>void
  connected:()=>void
  ended:(error?:string)=>void
  transcript:(line:Line,append:boolean)=>void
  discardTranscript?:(id:string)=>void
  event?:(direction:'发送'|'接收',type:string,payload:unknown,characters:number,binaryBytes?:number)=>void
}

const textDecisions=new Map([
  ['text_judging','正在判断是否打断，可继续发送。'],
  ['text_queued','已收到，播完后一起回复。可继续发送。'],
  ['text_fallback','暂时无法判断，当前回复播完后继续。'],
  ['text_interrupt','已打断，正在回复…'],
  ['text_listen','继续播放，可继续发送。'],
  ['text_cancelled','消息已取消。'],
  ['text_released','正在回复…'],
])

const defaultExtraBody={auto_response:false}

export class Call {
  private abort = new AbortController()
  private reasoning:ReasoningSummaries
  private partials=new Map<string,number>()
  private retiredInputs=new Set<string>()
  private retireInput(id:string,discard:boolean){
    if(this.partials.has(id)&&discard)this.events.discardTranscript?.("in-"+id)
    this.partials.delete(id);this.retiredInputs.add(id)
    if(this.retiredInputs.size>4096)this.retiredInputs.delete(this.retiredInputs.values().next().value!)
  }
  private discardPartials(){for(const id of this.partials.keys())this.retireInput(id,true)}
  private context?:AudioContext
  private stream?:MediaStream
  private capture?:AudioWorkletNode
  private socket?:WebSocket
  private timeout?:number
  private heartbeat?:number
  private ready=false
  private initialOutputId?:string
  private requestedTurn?:TurnParameters
  private outputState?:OutputMode
  private outputChange?:{id:string;target:boolean;timer:number}
  private playback=new Map<AudioBufferSourceNode,string>()
  private duck?:SemanticPlayback
  private duckSources=new Map<AudioBufferSourceNode,{gain:GainNode;start:number;end:number}>()
  private cursor=new Map<string,PlaybackCursor>()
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
  private responseLinks:ResponseLinks={}
  private managedResponse?:string
  private textInFlight?:string
  private aura=false
  private e2e=false
  private finishedResponses=new Set<string>()

  private timing:BrowserPlayback
  private buffer:PlaybackBuffer<{buffer:AudioBuffer;id:string;received:number;item?:string}>

  constructor(private events:Events,private textOnly:boolean,preset:PlaybackPreset=defaultPlaybackPreset,reasoningExpected=false) {
    this.reasoning=new ReasoningSummaries(record=>this.events.reasoning?.(record),reasoningExpected)
    this.timing=new BrowserPlayback(record=>this.events.playback?.(record),event=>this.send(event))
    // Capture mode does not own the playback path. Text sessions may request
    // speech initially, or turn it on after a confirmed output switch.
    this.buffer=new PlaybackBuffer(preset,{
      schedule:chunk=>this.scheduleAudio(chunk.buffer,chunk.id,chunk.received,chunk.item),
      clock:()=>this.context!.currentTime,
      wall:()=>performance.now(),
      setTimer:(callback,delay)=>window.setTimeout(callback,delay),
      clearTimer:timer=>window.clearTimeout(timer),
      report:metrics=>this.events.playbackDiagnostics?.(metrics),
      failed:()=>this.stop('无法播放实时音频，请重试。'),
    })
  }

  private openPlayback() {
    const ctx=this.context=new AudioContext()
    ctx.onstatechange=()=>{
      if(ctx.state!=='running')this.timing.cancel()
      this.events.audioBlocked?.(ctx.state==='suspended'&&this.playback.size>0)
    }
    return ctx
  }

  enablePlayback() {
    const ctx=this.context
    if(ctx&&ctx.state!=='closed')
      return ctx.resume().catch(()=>this.events.audioBlocked?.(true))
  }

  private async openMicrophone(ctx:AudioContext) {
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
      if(!this.ready||this.outputState?.unknown) return
      if((this.socket?.bufferedAmount??0)>128000) return this.stop('网络拥堵，请重新连接。')
      const samples=new Int16Array(data)
      const rms=this.muted||!samples.length?0:Math.sqrt(samples.reduce((sum,sample)=>sum+(sample/32768)**2,0)/samples.length)
      this.events.level?.(rms)
      const now=performance.now()
      // Match WebUI's estimate from at least five active frames in one speech run.
      if(rms>=PLAYGROUND_ACTIVE_INPUT_RMS) {
        if(this.lastSpeech===undefined||now-this.lastSpeech>=300){this.speechFrames=0;this.speechEnd=undefined}
        this.lastSpeech=now
        if(++this.speechFrames>=5)this.speechEnd=now
      }
      this.inputMs+=20
      this.send({type:'input_audio_buffer.append',audio:btoa(String.fromCharCode(...new Uint8Array(data))),
        format:'pcm16',sample_rate_hz:16000,duration_ms:20,audio_end_ms:this.inputMs})
    }
  }

  async start(appId:string,model:RealtimeModel,csrf:string,instructions:string,outputAudio:boolean,override:PlaygroundOverrides={},
      vadMode:'semantic_vad'|'server_vad'='semantic_vad', appSemantic=false) {
    let error=this.textOnly?'无法初始化浏览器音频。':'无法使用麦克风，请检查浏览器权限、音频设备和 HTTPS 连接。'
    try {
      // Reserve/resume playback in the Start gesture, also for text input.
      // Capturing a microphone and enabling playback are separate permissions.
      const context=typeof AudioContext==='undefined'?undefined:this.openPlayback()
      if(context)void this.enablePlayback()
      else if(!this.textOnly||outputAudio)return this.stop('当前浏览器无法使用音频，请选择仅文本输入和文本输出。')
      if(!this.textOnly&&context) await this.openMicrophone(context)
      if(this.abort.signal.aborted) return
      this.timeout=window.setTimeout(()=>this.stop('连接超时，请稍后重试。'),20000)
      error='无法获取通话票据，请检查应用权限后重试。'
      try {
        await request('/v1/realtime/tickets',csrf,{app_id:appId} satisfies ApiBody<'/v1/realtime/tickets','post'>,'POST',this.abort.signal)
      } catch (cause) {
        if(cause instanceof ApiError&&cause.status===403)error='无法获取通话票据：当前账号没有此应用的通话权限。请确认权限后重试。'
        if(model==='aura'&&cause instanceof ApiError&&cause.message==='AURA 2 上游尚未配置，请联系管理员。')
          error='AURA 2 推理服务尚未配置，请联系管理员。'
        if(model==='minicpm-o'&&cause instanceof ApiError&&cause.status===503)error=cause.message
        throw cause
      }
      if(this.abort.signal.aborted) return
      error='无法连接实时网关，请检查服务配置。'
      const url=realtimeGatewayUrl(location.origin,model,model==='minicpm-o'?['performance']:['performance','mcp','reasoning'])
      this.aura=model==='aura'
      this.e2e=model==='minicpm-o'
      const socket=this.socket=new WebSocket(url)
      const outputId=this.initialOutputId=this.modeId()
      const semanticOverride=!this.textOnly&&model==='cascade'&&override.overlap_policy==='semantic_interrupt'
      const semantic=semanticOverride||(!this.textOnly&&model==='cascade'&&appSemantic)
      if(semantic) this.duck=new SemanticPlayback((override.duck_volume??30)/100,
        {schedule:(callback,delay)=>window.setTimeout(callback,delay),clear:id=>window.clearTimeout(Number(id))},
        (id,fraction)=>{
          const time=this.context?.currentTime
          if(time===undefined)return
          for(const [source,{gain}] of this.duckSources)if(this.playback.get(source)===id)
            gain.gain.setTargetAtTime(fraction,time,0.02)
        },5000)
      const extra_body=model==='aura'?
        {...defaultExtraBody,presence_penalty:0,repetition_penalty:1}:{...defaultExtraBody}
      const sampling={
        ...(override.temperature!=null?{temperature:override.temperature}:{})
      }
      // Cascade can enable speech later in a text-input session. Keep its session TTS settings even when it starts with text output.
      const supportsTtsOverrides=!this.textOnly||model==='cascade'
      const extras={...extra_body,...(supportsTtsOverrides&&override.tts_speaker?{tts_speaker:override.tts_speaker}:{}),
        ...(supportsTtsOverrides&&override.tts_instruct?{tts_instruct:override.tts_instruct}:{}),
        ...(override.tts_parameters&&Object.keys(override.tts_parameters).length?{tts_parameters:override.tts_parameters}:{}),
        ...(semanticOverride?{omniduplex_semantic_interrupt:true}:{}),
        console_playground_mode:{id:outputId,input:this.textOnly?'text':'voice',audio:outputAudio}}
      this.requestedTurn=!this.textOnly&&model==='cascade'?override.turn?.parameters:undefined
      if(this.requestedTurn)Object.assign(extras.console_playground_mode,{turn:this.requestedTurn})
      const prompt=instructions.trim()?{instructions}:{}
      const wire=realtimeSessionFields(model,this.textOnly,outputAudio,override.max_tokens)
      const session=this.e2e?{model,modalities:['audio','text'],input_audio_format:'pcm16',output_audio_format:'pcm16',turn_detection:null,overlap_policy:'listen_only',playback_commit_policy:'ack_only',extra_body:{auto_response:true,force_listen_count:0},...prompt}:this.textOnly?
        {...wire,...(model==='cascade'?{playback_commit_policy:'ack_only',overlap_policy:override.overlap_policy}:{}),extra_body:extras,...sampling,...prompt}:
        {...wire,extra_body:extras,...sampling,...prompt,
          ...(semanticOverride?{overlap_policy:'listen_only',turn_detection:{type:vadMode,interrupt_response:false,create_response:true}}:
            override.overlap_policy&&override.overlap_policy!=='semantic_interrupt'?{overlap_policy:override.overlap_policy}:{})}
      socket.onopen=()=>this.send({type:'session.update',session})
      socket.onclose=event=>this.stop(callDisconnected(event.reason,navigator.onLine===false,this.ready))
      socket.onmessage=({data})=>{
        const received=performance.now()
        let payload
        const characters=typeof data==='string'?data.length:0
        try { payload=JSON.parse(data) }
        catch {
          this.events.event?.('接收','无效 JSON',undefined,characters,
            data instanceof Blob?data.size:data instanceof ArrayBuffer?data.byteLength:undefined)
          this.stop('无法处理实时服务返回的数据。')
          return
        }
        this.events.event?.('接收',typeof payload?.type==='string'?payload.type:'unknown',payload,characters)
        try { this.receive(payload,received) }
        catch { this.stop('无法处理实时服务返回的数据。') }
      }
    } catch { this.stop(error) }
  }

  private speechEnabled=false
  private speech?:{key:string;text:string;rid?:string;item?:string;ms:number;receivedCursor:PlaybackCursor;acked:number;done:boolean;committed?:boolean;cancelling?:boolean}
  private speechIds=new Set<string>()

  private speechStatus(status:string,active=true){
    const task=this.speech
    if(!task)return
    this.events.transcript({id:'speech-'+task.key,speaker:'助手',channel:'speech',text:task.text,
      responseId:task.rid,speech:{status,active}},false)
    if(!active)this.speech=undefined
  }

  speak(value:string){
    if(this.speech||!this.ready||!this.speechEnabled||!this.outputState?.audio||this.outputChange||
      this.outputState.unknown||!value.trim()||value.length>500||this.socket?.readyState!==WebSocket.OPEN)return false
    const key=this.modeId()
    this.speech={key,text:value,ms:0,receivedCursor:new PlaybackCursor(),acked:0,done:false}
    this.speechStatus('提交中')
    this.send({type:'speech_text_buffer.append',request_id:key,text:value,seq:0,busy:'reject'})
    return true
  }

  cancelSpeech(){
    const task=this.speech
    if(!task||task.cancelling)return
    task.cancelling=true
    if(task.rid){
      this.markInterrupted(task.rid)
      this.clearOutput(task.rid)
      this.syncInterrupt()
      this.send({type:'output_audio_buffer.clear',response_id:task.rid})
    }else this.send({type:'speech_text_buffer.clear',request_id:task.key})
    this.speechStatus('取消中')
  }

  sendText(value:string) {
    const text=value.trim()
    if(!text||!this.ready||this.outputChange||this.outputState?.unknown||
      (this.aura&&((this.pendingInput&&!this.textInFlight)||this.managedResponse))||
      this.socket?.readyState!==WebSocket.OPEN) return false
    const id='item_'+(++this.turn)
    this.events.textNotice?.('')
    // Cascade accepts a fresh create while a previous group is awaiting a verdict.
    // Only decisions for this newest input may change the composer notice.
    this.pendingInput=id
    this.textInFlight=undefined
    this.events.inputTiming?.(id,{startedAt:performance.now()})
    this.send({type:'conversation.item.create',item:{
      id,type:'message',role:'user',content:[{type:'input_text',text}]
    }})
    this.send({type:'response.create'})
    this.events.transcript({id,speaker:'我',text,channel:'text',inputId:id},false)
    this.events.waiting(true)
    this.armTextTimeout()
    return true
  }

  private armTextTimeout(){
    clearTimeout(this.replyTimeout)
    this.replyTimeout=window.setTimeout(()=>this.stop('等待回复超时，请重新连接。'),60000)
  }

  mute(value:boolean) {
    this.muted=value
    if(value){this.events.speaking?.(false);this.events.level?.(0)}
    this.stream?.getAudioTracks().forEach(track=>{track.enabled=!value})
  }

  private interruptTarget() {
    if(!this.ready||this.textOnly)return
    if(this.currentResponse)return this.currentResponse
    if(this.managedResponse)return this.managedResponse
    const ids=new Set([...this.playback.values()].filter(Boolean))
    if(ids.size===1)return ids.values().next().value
    if(!ids.size)return this.buffer.pendingTarget()
  }

  private syncInterrupt() {
    this.events.interruptible?.(Boolean(this.interruptTarget()))
    const playing=this.playback.size||this.buffer.pendingTarget()
    this.events.activity?.(!this.ready?'':playing?(this.e2e?'正在播放模型音频。':'正在播放，可发送文字。'):
      this.currentResponse?(this.e2e?'正在生成回复。':'正在生成回复，可发送文字。'):'')
  }

  private modeId() {
    const h=Array.from(crypto.getRandomValues(new Uint8Array(16)),b=>b.toString(16).padStart(2,'0')).join('')
    return 'pg-'+[h.slice(0,8),h.slice(8,12),h.slice(12,16),h.slice(16,20),h.slice(20)].join('-')
  }

  private publishOutput(state:OutputMode) {
    this.outputState=state
    this.events.output?.(state)
  }

  changeOutput() {
    const old=this.outputState
    if(!old?.canUpdate||!this.ready||this.outputChange||old.unknown||this.socket?.readyState!==WebSocket.OPEN)return
    const id=this.modeId(), target=!old.audio
    void this.enablePlayback()
    const timer=window.setTimeout(()=>{
      if(this.outputChange?.id!==id)return
      this.outputChange=undefined
      this.publishOutput({...old,canUpdate:false,unknown:true,message:'未收到确认，输出设置可能未同步。请结束通话后重新连接。'})
    },5000)
    this.outputChange={id,target,timer}
    this.publishOutput({...old,pending:true,message:'正在切换输出，等待服务端确认。'})
    this.send({type:'console.output.update',request_id:id,audio:target})
  }

  private outputReply(ack?:OutputAck,errorId?:string) {
    const change=this.outputChange, old=this.outputState
    if(!change||!old||((ack?.request_id??errorId)!==change.id))return
    if(ack&&(typeof ack.can_update!=='boolean'||ack.audio!==change.target))return
    clearTimeout(change.timer)
    this.outputChange=undefined
    if(!ack){this.publishOutput({...old,pending:false,message:'切换失败，继续使用原输出模式。'});return}
    this.publishOutput({audio:ack.audio,canUpdate:ack.can_update&&Boolean(this.context)})
    this.events.outputChanged?.((ack.audio?'已切换至语音＋文本输出':'已切换至文本输出模式')+'，从下一条新回复生效。')
    if(ack.audio&&this.context?.state!=='running')this.events.audioBlocked?.(true)
  }

  private playingResponse() {
    const now=this.context?.currentTime
    if(now===undefined||this.context?.state!=='running')return
    const ids=new Set<string>()
    for(const [source,{start,end}] of this.duckSources) {
      const id=this.playback.get(source)
      if(id&&start<=now&&now<end)ids.add(id)
    }
    if(ids.size===1)return ids.values().next().value
    if(!ids.size)return this.buffer.pendingTarget()
  }

  private clearOutput(id?:string) {
    this.buffer.discard(id)
    if(id)this.cursor.delete(id)
    else this.cursor.clear()
    this.timing.cancel(id)
    if(id)this.duck?.finished(id)
    else this.duck?.reset(false)
    for(const [source,response] of this.playback) {
      if(id&&response!==id)continue
      this.playback.delete(source)
      this.duckSources.get(source)?.gain.disconnect()
      this.duckSources.delete(source)
      source.stop()
    }
    if(!this.playback.size)this.nextStart=0
  }

  private releaseText(){
    clearTimeout(this.replyTimeout)
    this.replyTimeout=undefined
    this.pendingInput=undefined
    this.textInFlight=undefined
    this.events.waiting(false)
  }

  private markInterrupted(id:string){
    if(this.interrupted.has(id))return
    this.reasoning.finish(id,'cancelled')
    this.interrupted.add(id)
    if(this.interrupted.size>128)this.interrupted.delete(this.interrupted.values().next().value!)
    if(this.managedResponse===id)this.managedResponse=undefined
    this.events.response?.({id,status:'cancelled'})
    const link=this.responseLinks[id]
    if(this.pendingInput&&(link?.inputId===this.pendingInput||
      (id===this.textInFlight&&!link?.inputId&&!link?.conflict)))this.releaseText()
  }

  interrupt() {
    const id=this.interruptTarget()
    if(!id||this.socket?.readyState!==WebSocket.OPEN)return
    const generating=this.currentResponse===id||this.managedResponse===id
    this.markInterrupted(id)
    if(this.currentResponse===id)this.currentResponse=undefined
    this.clearOutput(id)
    this.syncInterrupt()
    if(this.e2e&&generating)this.send({type:'response.cancel',response_id:id})
    this.send({type:'output_audio_buffer.clear',response_id:id})
  }

  stop=(error?:string)=>{
    if(this.abort.signal.aborted) return
    this.reasoning.stop(Boolean(error))
    this.speechStatus('已中止',false)
    this.abort.abort()
    this.ready=false
    this.duck?.setConfirmed(false)
    this.clearOutput()
    this.events.speaking?.(false)
    this.syncInterrupt()
    clearTimeout(this.timeout)
    clearInterval(this.heartbeat)
    clearTimeout(this.replyTimeout)
    clearTimeout(this.outputChange?.timer)
    const changedUnconfirmed=Boolean(this.outputChange||this.outputState?.unknown)
    this.outputChange=undefined
    if(changedUnconfirmed&&this.outputState)
      this.publishOutput({...this.outputState,canUpdate:false,pending:false,message:'连接已断开，保留上次确认的输出设置。'})
    this.events.audioBlocked?.(false)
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
      this.events.event?.('发送',event.type,event,raw.length)
    }
  }

  private receive(e:RealtimeInputReference & {type:string,response_id?:string,state?:string,next_seq?:number,committed?:boolean,response?:{id:string,status:string,metadata?:{source?:string;request_id?:string},status_details?:{reason?:unknown}},item_id?:string,
    console_playground_output?:OutputAck,console_playground_turn?:{request_id:string;parameters:TurnParameters},
    session?:{omniduplex_speech?:string,omniduplex_semantic_interrupt?:boolean,model?:string,modalities?:string[],input_audio_format?:string,output_audio_format?:string,turn_detection?:unknown,overlap_policy?:string,playback_commit_policy?:string},reason?:string,metadata?:{input_item_id?:string,response_id?:string,ignored_input_item_ids?:unknown},
    segment_id?:string,duration_ms?:number,input_item_id?:string,session_id?:string,native_request?:{request_ref?:unknown;stages?:LiveTrace["stages"]},console_mcp_pending?:boolean,console_response_id?:string,event?:{item_id?:string;committed_ms?:number;semantic_interrupt_pending?:boolean},trace?:LiveTrace,ttft_ms?:unknown,ttfa_ms?:unknown,playback_response_id?:string,error?:{code?:string;request_id?:string},call_id?:string,name?:string,request_id?:string,status?:string,elapsed_ms?:number,delta?:string,text?:string,transcript?:string,partial_transcript?:string,revision?:number,discarded?:boolean,audio?:string,sample_rate_hz?:number,arguments?:string,output?:string,item?:{id?:string},is_final?:boolean},received:number) {
    const type=e.type
    const task=this.speech
    if(type===reasoningDelta||type===reasoningDone){
      if(this.ready&&!this.abort.signal.aborted)this.reasoning.accept(e)
      return
    }
    if(type==='session.updated'){
      this.speechEnabled=['buffered','incremental'].includes(e.session?.omniduplex_speech??'')
      this.events.speechCapability?.(this.speechEnabled)
    }
    if(type==='speech_text_buffer.updated'){
      if(task&&task.key===e.request_id){
        if(e.state==='cleared')this.speechStatus('已取消',false)
        else if(!task.cancelling){
          if(e.next_seq===1&&e.committed===false&&!task.committed){
            task.committed=true
            this.send({type:'speech_text_buffer.commit',request_id:task.key,seq:1})
          }
          if(e.response_id)task.rid=e.response_id
          if(!task.ms)this.speechStatus(e.state==='queued'?'排队中':e.state==='synthesizing'?'合成中':'已接收')
        }
      }
      return
    }
    if(type==='error'&&e.error?.code?.startsWith('speech_')){
      if(task&&e.error.request_id===task.key){
        const message=e.error.code==='speech_busy'?'当前正在对话，请稍后播报。':
          e.error.code==='speech_timeout'?'播报超时，已停止。':'播报失败，请检查文字内容与会话能力。'
        if(!task.rid&&!task.cancelling)this.events.speechRejected?.(task.text)
        this.speechStatus(message,false)
      }
      return
    }
    if(type==='playback.acknowledged'&&task?.item&&e.event?.item_id===task.item){
      task.acked=Math.max(task.acked,e.event.committed_ms??0)
      if(!task.cancelling&&task.done&&task.ms>0&&task.acked>=task.ms)this.speechStatus('已播完',false)
    }
    this.timing.observe(e,received)
    // A verdict may arrive after the next submission. Annotate its original
    // bubbles independently of the latest draft and reply timeout.
    if(type==='overlap.decision'&&e.reason==='text_listen'){
      const id=realtimeId(e.metadata?.input_item_id)
      const group=e.metadata?.ignored_input_item_ids
      if(id){
        const ids=new Set([id])
        if(Array.isArray(group)&&group.at(-1)===id){
          for(const key of group)if(realtimeId(key))ids.add(key)
        }
        this.events.textIgnored?.(ids)
      }
    }
    if(type==='overlap.decision'&&this.pendingInput&&e.metadata?.input_item_id===this.pendingInput){
      const reason=e.reason??''
      const notice=textDecisions.get(reason)
      if(notice){
        // The old response can keep generating or playing indefinitely. A queued
        // message only owns a reply timeout after the server releases it.
        clearTimeout(this.replyTimeout)
        if(['text_listen','text_cancelled'].includes(reason))this.releaseText()
        if(reason==='text_released')this.armTextTimeout()
        // A final RJ also runs without an old reply in semantic mode.
        const idleNotice=!realtimeId(e.metadata?.response_id)&&({
          text_judging:'正在判断是否回复，可继续发送。',
          text_listen:'本次无需回复，可继续发送。',
          text_fallback:'暂时无法判断，稍后继续。',
        } as Record<string,string>)[reason]
        this.events.textNotice?.(idleNotice||notice)
        return
      }
    }
    if(type==='console.output.error'){
      this.outputReply(undefined,e.request_id)
      return
    }
    if(type==='session.updated'&&this.ready){
      this.outputReply(e.console_playground_output)
      return
    }
    if(!this.textOnly){
      const speechId=realtimeId(e.item_id)||realtimeId(e.input_item_id)||realtimeId(e.item?.id)
      if(type==='input_audio_buffer.speech_started'&&this.ready&&!this.muted)
        this.duck?.speechStarted(speechId,this.playingResponse())
      if(type==='input_audio_buffer.speech_stopped')this.duck?.speechStopped(speechId)
      if(type==='input_audio_buffer.cleared'){this.duck?.reset();this.discardPartials()}
      if(type==='overlap.decision'&&e.reason==='semantic_interrupt_restore')
        this.duck?.restoreDecision(e.metadata?.input_item_id,e.metadata?.response_id)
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
    if(type==='response.created'&&id&&task&&e.response?.metadata?.source==='speech'&&e.response.metadata.request_id===task.key){
      task.rid=id
      this.speechIds.add(id)
      if(!task.cancelling)this.speechStatus('合成中')
    }
    const direct=this.speechIds.has(id)
    if(task&&id&&task.rid===id){
      if(type==='response.done'&&e.response?.status==='completed'){
        task.done=true
        if(task.cancelling)this.speechStatus('已取消',false)
        else if(task.ms>0&&task.acked>=task.ms)this.speechStatus('已播完',false)
        else this.speechStatus('等待播放确认')
      }else if(type==='response.done'||type==='output_audio_buffer.cleared'){
        this.speechStatus(e.response?.status==='failed'?'合成失败':'已取消',false)
      }
    }
    const wasActive=Boolean(id&&id===this.currentResponse)
    const recoverableFailed=type==='response.done'&&e.response?.status==='failed'&&this.ready&&
      (direct||Boolean(knownTurnFailure(e.response.status_details?.reason)))
    if(this.managedResponse&&type==='input_audio_buffer.committed'&&!e.event?.semantic_interrupt_pending){
      this.markInterrupted(this.managedResponse)
      this.syncInterrupt()
    }
    // A late terminal or delta must never acquire the next text input's ownership.
    const terminal=id&&this.finishedResponses.has(id)
    if(terminal&&type.startsWith('response.'))return
    const reference=responseInputReference(e)
    const known=id&&Object.hasOwn(this.responseLinks,id)?this.responseLinks[id]:undefined
    // Serialized text input permits a bounded ownership hint when provenance is absent.
    // Never apply that fallback to tool reports, a tracked response or a cancelled ID.
    const serialTextHint=!direct&&(!recoverableFailed||wasActive)&&this.textOnly&&this.pendingInput&&!known&&!reference.inputId&&!reference.conflict&&
      !this.interrupted.has(id)&&((this.aura&&type==='response.created')||
        (!this.textInFlight&&/^response\.(done|output_(audio_transcript|text)\.delta)$/.test(type)))
    const hint=serialTextHint?{inputId:this.pendingInput}:reference
    const status=type==='response.done'?e.response?.status:type==='response.created'?'in_progress':undefined
    if(id&&(hint.inputId||hint.conflict||status)){
      const next=recordResponseLink(this.responseLinks,{id,...hint,status:this.interrupted.has(id)?'cancelled':status})
      if(next!==this.responseLinks)this.events.response?.({id,...next[id]})
      this.responseLinks=next
    }
    const link=id&&Object.hasOwn(this.responseLinks,id)?this.responseLinks[id]:hint
    const metadata=e.response?.metadata
    if(type==='response.listen'&&link.inputId&&!link.conflict&&!this.interrupted.has(id)&&
      (metadata?.vllm_omni?.listen_source==='response_judge'||metadata?.reason==='response_judge')){
      this.events.inputTiming?.(link.inputId,{ignored:metadata.vllm_omni?.stage_metrics??{}})
      if(link.inputId===this.pendingInput)this.releaseText()
    }
    if(type==='response.created'&&id&&!this.interrupted.has(id)&&!this.buffer.isClosed(id)){
      // Only for releasing the composer on early cancellation before any
      // model event. This lifecycle handle never assigns a message or trace.
      if(!direct&&this.pendingInput&&!link.conflict&&(!link.inputId||link.inputId===this.pendingInput)){
        this.textInFlight=id
        this.events.textNotice?.('')
        this.events.waiting(false)
      }
      this.managedResponse=undefined
      this.buffer.open(id)
      this.currentResponse=id
      if(!direct&&metadata?.source!=='speech')this.reasoning.open(id)
      else this.reasoning.stop()
      this.syncInterrupt()
    }else if(type==='response.done'&&id){
      this.reasoning.finish(id,e.response?.status==='completed'?'completed':e.response?.status==='cancelled'?'cancelled':'failed',e.console_mcp_pending!==true&&!direct)
      this.finishedResponses.add(id)
      if(this.finishedResponses.size>4096)this.finishedResponses.delete(this.finishedResponses.values().next().value!)
      if(this.textInFlight===id&&e.console_mcp_pending){
        this.textInFlight=undefined
        this.events.waiting(true)
      }
      if(e.console_mcp_pending&&e.response?.status==='completed'&&!this.interrupted.has(id))this.managedResponse=id
      if(e.response?.status==='completed'&&!this.interrupted.has(id)){
        this.buffer.done(id)
        if(![...this.playback.values()].includes(id))this.cursor.delete(id)
      }
      else if(recoverableFailed){
        this.interrupted.add(id)
        if(this.interrupted.size>128)this.interrupted.delete(this.interrupted.values().next().value!)
        this.clearOutput(id)
      }else if(e.response?.status!=='failed'&&e.response?.status!=='cancelled')this.buffer.discard(id)
      if(this.currentResponse===id)this.currentResponse=undefined
      if(![...this.playback.values()].includes(id))this.duck?.finished(id)
      this.syncInterrupt()
    }
    if(type==='session.closed'||type==='session.expired')
      return this.stop(callDisconnected(e.reason,navigator.onLine===false,this.ready))
    if(type==='error'){
      if(this.ready&&this.pendingInput&&e.error?.code==='response_already_active'){
        this.releaseText()
        this.events.textNotice?.('上一轮尚未结束，本次未生成回复。通话仍保持连接。')
        return
      }
      const turnMessage=this.ready?knownTurnFailure(e.error?.code):undefined
      if(turnMessage){this.discardPartials();this.events.turnFailed?.(turnMessage);return}
      return this.stop(knownCallFailure(e.error?.code)??
        '实时服务处理失败，未返回可识别的原因。请点「开始通话」重试；持续出现时请联系管理员。')
    }
    if(type==='response.done'&&e.response?.status==='failed'&&!recoverableFailed)
      return this.stop('推理服务未能完成这一条回复。请重新开始通话后重试。')
    if(type==='console.performance.ignored') {
      const ref=e.native_request?.request_ref,input=realtimeId(e.input_item_id)
      if(input&&typeof e.session_id==='string'&&typeof ref==='string'&&/^[a-f0-9]{64}$/.test(ref)&&e.native_request?.stages&&typeof e.native_request.stages==='object')
        this.events.inputTiming?.(input,{ignored:e.native_request.stages,ignoredNative:{sessionId:e.session_id,requestRef:ref}})
      return
    }
    if(type==='console.performance.first_packet') {
      const measured=(value:unknown):value is number|null=>value===null||(typeof value==='number'&&Number.isInteger(value)&&value>=0&&value<=86400000)
      if(id&&measured(e.ttft_ms)&&measured(e.ttfa_ms))this.events.gatewayLatency?.(id,{ttft_ms:e.ttft_ms,ttfa_ms:e.ttfa_ms})
      return
    }
    if(type==='console.performance.response') {
      if(e.trace&&typeof e.trace.id==='string'&&e.trace.stages&&typeof e.trace.stages==='object') {
        const responseId=realtimeId(e.console_response_id)??realtimeId(e.playback_response_id)
        this.events.performance?.({...e.trace,responseId})
        // Old Gateways may report only on response.done; never use client timings as fallback.
        if(responseId&&e.trace.ttft_ms!==undefined&&e.trace.ttfa_ms!==undefined)this.events.gatewayLatency?.(responseId,{ttft_ms:e.trace.ttft_ms,ttfa_ms:e.trace.ttfa_ms})
        this.timing.offer(e.playback_response_id,e.trace.id)
      }
      return
    }
    if(type==='console.mcp.started'||type==='console.mcp.completed') {
      if(this.interrupted.has(id))return
      if(realtimeId(e.call_id)&&typeof e.call_id==='string'&&typeof e.name==='string'&&typeof e.request_id==='string'&&typeof e.status==='string')
        this.events.tool?.({call_id:e.call_id,name:e.name,request_id:e.request_id,status:e.status,
          startedAt:type==='console.mcp.started'?received:undefined,endedAt:type==='console.mcp.completed'?received:undefined,
          elapsed_ms:Number.isFinite(e.elapsed_ms)?e.elapsed_ms:undefined,responseId:id||undefined,inputId:link.inputId,
          arguments:typeof e.arguments==='string'?e.arguments:undefined,output:typeof e.output==='string'?e.output:undefined})
      return
    }
    if(this.pendingInput&&type==='response.done'&&e.console_mcp_pending!==true&&
      ((!id&&!recoverableFailed&&this.textOnly&&!this.textInFlight)||link.inputId===this.pendingInput||
        (this.textInFlight===id&&!link.inputId&&!link.conflict)))this.releaseText()
    if(type==='session.updated'&&!this.ready) {
      const ack=this.e2e?(e.session?.model==='minicpm-o'&&e.session.modalities?.includes('audio')&&e.session.modalities?.includes('text')&&e.session.turn_detection===null&&e.session.input_audio_format==='pcm16'&&e.session.output_audio_format==='pcm16'&&e.session.overlap_policy==='listen_only'&&e.session.playback_commit_policy==='ack_only'?{request_id:this.initialOutputId,audio:true,can_update:false}:undefined):e.console_playground_output
      if(!ack||ack.request_id!==this.initialOutputId||typeof ack.audio!=='boolean'||typeof ack.can_update!=='boolean')return
      if(this.requestedTurn){
        const turn=e.console_playground_turn
        if(!turn||turn.request_id!==this.initialOutputId||!turn.parameters||
          Object.keys(this.requestedTurn).length!==Object.keys(turn.parameters).length||
          Object.entries(this.requestedTurn).some(([key,value])=>(turn.parameters as unknown as Record<string,unknown>)[key]!==value))
          return this.stop('推理服务未确认临时轮次参数，请恢复应用配置或更新推理服务后重连。')
      }
      if(this.duck){
        if(e.session?.omniduplex_semantic_interrupt!==true)
          return this.stop('当前推理服务不支持语义打断。请改选其他策略后重新连接。')
        this.duck.setConfirmed(true)
      }
      this.publishOutput({audio:ack.audio,canUpdate:ack.can_update&&Boolean(this.context)})
      if((ack.audio||!this.textOnly)&&this.context?.state!=='running')this.events.audioBlocked?.(true)
      this.ready=true
      clearTimeout(this.timeout)
      this.heartbeat=window.setInterval(()=>this.send({type:'session.heartbeat'}),30000)
      this.events.connected()
    } else if(type==='output_audio_buffer.cleared'||(type==='response.done'&&e.response?.status==='cancelled')) {
      const cleared=id||this.currentResponse||this.managedResponse
      if(cleared)this.markInterrupted(cleared)
      if(!id||this.currentResponse===id)this.currentResponse=undefined
      if(!id&&cleared)this.buffer.discard(cleared)
      this.clearOutput(id||undefined)
      this.syncInterrupt()
    } else if(type==='response.output_audio.delta') {
      const data=e.delta
      if(data&&!this.interrupted.has(id)&&!this.buffer.isClosed(id)){
        if(id)this.events.packetTiming?.(id,{audioAt:received})
        if(task&&task.rid===id){
          task.item=e.item_id
        }
        if(this.ready)this.play(data,e.sample_rate_hz??24000,id,received,e.item_id)
      }
    } else if(type==='conversation.item.input_audio_transcription.partial') {
      const asrId=realtimeId(e.item_id),rev=e.revision,text=e.partial_transcript
      if(!asrId||this.retiredInputs.has(asrId)||typeof rev!=='number'||!Number.isSafeInteger(rev)||rev<1||rev<=(this.partials.get(asrId)??0)||typeof text!=='string'||text.length>65536)return
      if(this.partials.size>=64&&!this.partials.has(asrId))return
      if(e.discarded===true){this.retireInput(asrId,true);return}
      this.partials.set(asrId,rev)
      this.events.transcript({speaker:'我',channel:'asr',id:'in-'+asrId,text,inputId:asrId,provisional:true},false)
    } else if(type==='conversation.item.input_audio_transcription.failed') {
      const input=realtimeId(e.item_id);if(input)this.retireInput(input,true)
    } else if(type==='conversation.item.input_audio_transcription.completed') {
      const text=e.transcript
      const asrId=realtimeId(e.item_id)||realtimeId(e.input_item_id)
      if(asrId){
        if(this.retiredInputs.has(asrId))return
        this.retireInput(asrId,!text?.trim())
        if(text?.trim())this.events.inputTiming?.(asrId,{startedAt:received})
      }
      if(text) this.events.transcript({speaker:'我',channel:'asr',id:'in-'+(asrId||''),text,inputId:asrId,provisional:false},
        false)
    } else if(/^response\.output_(audio_transcript|text)\.(delta|done)$/.test(type)) {
      if(direct||this.interrupted.has(id))return
      const text=type.endsWith('.delta')?e.delta:type.includes('audio_transcript')?e.transcript:e.text
      if(id&&text?.trim())this.events.packetTiming?.(id,{textAt:received})
      if(text) this.events.transcript({speaker:'助手',channel:type.includes('audio')?'audio':'text',
        id:'out-'+(id||e.item_id||this.pendingInput||''),
        text,responseId:id||undefined},type.endsWith('.delta'))
    }
  }

  private play(data:string,rate:number,id:string,received:number,item?:string) {
    const ctx=this.context
    if(!ctx)return this.stop('当前浏览器无法播放语音，请重新连接。')
    if(ctx.state!=='running'){
      this.events.audioBlocked?.(true)
      if(this.playback.size>=64)return this.stop('浏览器未启用声音，请重新连接。')
    }
    const pcm=new Int16Array(Uint8Array.from(atob(data),c=>c.charCodeAt(0)).buffer)
    const buffer=ctx.createBuffer(1,pcm.length,rate)
    const channel=buffer.getChannelData(0)
    for(let i=0;i<pcm.length;i++) channel[i]=pcm[i]/32768
    if(this.speech?.rid===id)this.speech.ms=this.speech.receivedCursor.append(buffer.length,buffer.sampleRate)
    this.buffer.append(id,{buffer,id,received,item},buffer.duration*1000,received)
    this.syncInterrupt()
  }

  private scheduleAudio(buffer:AudioBuffer,id:string,received:number,item?:string) {
    const ctx=this.context!
    const source=ctx.createBufferSource()
    source.buffer=buffer
    this.nextStart=Math.max(ctx.currentTime,this.nextStart)
    if(this.duck&&id){
      const gain=ctx.createGain()
      gain.gain.value=this.duck.volumeFor(id)
      source.connect(gain).connect(ctx.destination)
      this.duckSources.set(source,{gain,start:this.nextStart,end:this.nextStart+buffer.duration})
    }else source.connect(ctx.destination)
    this.playback.set(source,id)
    this.syncInterrupt()
    const cursor=this.cursor.get(id)??new PlaybackCursor()
    const end=cursor.append(buffer.length,buffer.sampleRate)
    this.cursor.set(id,cursor)
    source.onended=()=>{
      this.duckSources.get(source)?.gain.disconnect()
      this.duckSources.delete(source)
      if(!this.playback.delete(source))return
      if(id&&!this.buffer.isOpen(id)&&![...this.playback.values()].includes(id)){
        this.duck?.finished(id)
        if(this.finishedResponses.has(id))this.cursor.delete(id)
      }
      this.syncInterrupt()
      if(!id||!this.ready||!cursor.advanceAck(end))return
      this.send({type:'playback.ack',response_id:id,item_id:item,played_ms:end,committed_ms:end})
    }
    source.start(this.nextStart)
    if(this.speech?.rid===id&&!this.speech.done&&!this.speech.cancelling)this.speechStatus('播放中')
    this.timing.track(ctx,id,this.nextStart,received)
    const start=this.nextStart
    this.nextStart+=buffer.duration
    return {start,end:this.nextStart}
  }
}
