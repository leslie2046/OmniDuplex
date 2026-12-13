import captureUrl from './capture.js?url&no-inline'
import { request } from './client'

export type Line = {id:string, speaker:string, text:string, channel:string}
type Events = {
  connected:()=>void
  ended:(error?:string)=>void
  transcript:(line:Line,append:boolean)=>void
}

const settings = {
  model:'cascade-local', modalities:['text','audio'],
  input_audio_format:'pcm16', output_audio_format:'pcm16', sample_rate_hz:16000,
  audio:{input:{sample_rate_hz:16000},output:{sample_rate_hz:24000}},
  overlap_policy:'barge_in_on_speech', playback_commit_policy:'ack_only',
  turn_detection:{type:'semantic_vad',eagerness:'auto',create_response:true,interrupt_response:true},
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

  constructor(private events:Events) {}

  async start(appId:string,csrf:string,instructions:string) {
    let error='无法使用麦克风，请检查浏览器权限、音频设备和 HTTPS 连接。'
    try {
      const ctx=this.context=new AudioContext()
      await ctx.resume()
      if(this.abort.signal.aborted) return
      const stream=await navigator.mediaDevices.getUserMedia({audio:{channelCount:1,echoCancellation:true}})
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
        this.inputMs+=20
        this.send({type:'input_audio_buffer.append',audio:btoa(String.fromCharCode(...new Uint8Array(data))),
          format:'pcm16',sample_rate_hz:16000,duration_ms:20,audio_end_ms:this.inputMs})
      }
      this.timeout=window.setTimeout(()=>this.stop('连接超时，请稍后重试。'),20000)
      error='无法获取通话票据，请检查应用权限后重试。'
      await request('/v1/realtime/tickets',csrf,{app_id:appId},'POST',this.abort.signal)
      if(this.abort.signal.aborted) return
      error='无法连接实时网关，请检查服务配置。'
      const url=new URL('/v1/realtime?model=cascade-local',location.origin)
      url.protocol=location.protocol==='https:'?'wss:':'ws:'
      const socket=this.socket=new WebSocket(url)
      socket.onopen=()=>this.send({type:'session.update',session:{...settings,instructions}})
      socket.onclose=()=>this.stop(this.ready?'连接已断开，请重新连接。':error)
      socket.onmessage=({data})=>{
        try { this.receive(JSON.parse(data)) }
        catch { this.stop('无法处理实时服务返回的数据。') }
      }
    } catch { this.stop(error) }
  }

  mute(value:boolean) {
    this.stream?.getAudioTracks().forEach(track=>{track.enabled=!value})
  }

  stop=(error?:string)=>{
    if(this.abort.signal.aborted) return
    this.abort.abort()
    this.ready=false
    clearTimeout(this.timeout)
    clearInterval(this.heartbeat)
    this.stream?.getTracks().forEach(track=>track.stop())
    this.capture?.port.close()
    if(this.socket) {
      this.socket.onmessage=this.socket.onopen=this.socket.onclose=null
      this.socket.close()
    }
    void this.context?.close()
    this.events.ended(error)
  }

  private send(event:object) {
    if(this.socket?.readyState===WebSocket.OPEN) this.socket.send(JSON.stringify(event))
  }

  private receive(e:{type:string,response_id?:string,response?:{id:string,status:string},item_id?:string,
    input_item_id?:string,delta?:string,text?:string,transcript?:string,audio?:string,sample_rate_hz?:number}) {
    const type=e.type
    const id=e.response_id||e.response?.id||''
    if(type==='error'||(type==='response.done'&&e.response?.status==='failed'))
      return this.stop('实时服务处理失败，请重试。')
    if((type==='session.created'||type==='session.updated')&&!this.ready) {
      this.ready=true
      clearTimeout(this.timeout)
      this.heartbeat=window.setInterval(()=>this.send({type:'session.heartbeat'}),30000)
      this.events.connected()
    } else if(type==='output_audio_buffer.cleared'||(type==='response.done'&&e.response?.status==='cancelled')) {
      for(const [source,response] of this.playback) {
        if(id&&response!==id) continue
        this.playback.delete(source)
        source.stop()
      }
      if(!this.playback.size) this.nextStart=0
    } else if(type==='response.output_audio.delta'||type==='response.audio.delta') {
      this.play(e.delta||e.audio||'',e.sample_rate_hz??24000,id,e.item_id)
    } else if(/input_audio_transcription|input_audio_transcript|asr\.transcript/.test(type)) {
      const text=e.transcript??e.text??e.delta
      if(text) this.events.transcript({speaker:'我',channel:'asr',id:'in-'+(e.item_id||e.input_item_id||''),text},
        type.endsWith('.delta')&&e.transcript===undefined&&e.text===undefined)
    } else if(/^response\.(output_)?(audio_transcript|text)\.(delta|done)$/.test(type)) {
      const text=e.transcript??e.text??e.delta
      if(text) this.events.transcript({speaker:'助手',channel:type.includes('audio')?'audio':'text',
        id:'out-'+(id||e.item_id||''),text},type.endsWith('.delta'))
    }
  }

  private play(data:string,rate:number,id:string,item?:string) {
    const ctx=this.context!
    const pcm=new Int16Array(Uint8Array.from(atob(data),c=>c.charCodeAt(0)).buffer)
    const buffer=ctx.createBuffer(1,pcm.length,rate)
    const channel=buffer.getChannelData(0)
    for(let i=0;i<pcm.length;i++) channel[i]=pcm[i]/32768
    const source=ctx.createBufferSource()
    source.buffer=buffer
    source.connect(ctx.destination)
    this.playback.set(source,id)
    const end=(this.cursor.get(id)??0)+buffer.duration*1000
    this.cursor.set(id,end)
    source.onended=()=>{
      if(!this.playback.delete(source)||!id||!this.ready) return
      this.send({type:'playback.ack',response_id:id,item_id:item,played_ms:Math.round(end),committed_ms:Math.round(end)})
    }
    this.nextStart=Math.max(ctx.currentTime,this.nextStart)
    source.start(this.nextStart)
    this.nextStart+=buffer.duration
  }
}
