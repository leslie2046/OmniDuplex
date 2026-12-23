export type PlaybackPreset='none'|'balanced'|'stable'
export const defaultPlaybackPreset:PlaybackPreset='balanced'
export const playbackPresetKey='omniduplex.playground.playback-preset'
export function loadPlaybackPreset():PlaybackPreset {
  try {
    const saved=localStorage.getItem(playbackPresetKey)
    if(saved==='none'||saved==='current')return 'none'
    if(saved==='stable'||saved==='balanced')return saved
  }catch { /* Storage may be disabled; use the page default. */ }
  return defaultPlaybackPreset
}
export function savePlaybackPreset(preset:PlaybackPreset) {
  try { localStorage.setItem(playbackPresetKey,preset) }catch { /* Keep the in-page choice. */ }
}

export type PlaybackDiagnostics={
  estimatedStartMs:number|null; initialHoldMs:number|null; underruns:number; underrunMs:number; measuresUnderruns:boolean
}
type Schedule={start:number;end:number}
type Chunk<T>={value:T;ms:number;received:number}
type Pending<T>={
  chunks:Chunk<T>[]; queuedMs:number; scheduledEnd?:number; gapStart?:number; timer?:number; token?:object
}
type IO<T>={
  schedule:(value:T)=>Schedule
  clock:()=>number // Web Audio seconds
  wall:()=>number // monotonic packet arrival milliseconds
  setTimer:(callback:()=>void,delay:number)=>number
  clearTimer:(timer:number)=>void
  report:(metrics:PlaybackDiagnostics)=>void
  failed:()=>void
}
export const playbackPresets={
  balanced:{initial:240,refill:240,wait:400},
  stable:{initial:320,refill:400,wait:600}
}
const maxResponses=32
const maxChunks=256
const drainTolerance=.005

// One per call. Never uses audio samples as metadata; buffers only until the
// amount of audio or wall-clock limit is reached.
export class PlaybackBuffer<T> {
  private rows=new Map<string,Pending<T>>()
  // Realtime IDs are response-unique. Prevent terminal audio replay, even when
  // a legacy sender did not first emit response.created.
  private closed=new Set<string>()
  private requireCreated=false
  private boost=0
  private healthy=0
  private metrics:PlaybackDiagnostics

  constructor(private preset:PlaybackPreset,private io:IO<T>){
    this.metrics={estimatedStartMs:null,initialHoldMs:null,underruns:0,underrunMs:0,measuresUnderruns:preset!=='none'}
  }

  isOpen(id:string){return this.rows.has(id)}
  pendingTarget(){
    const pending=[...this.rows].filter(([,row])=>row.chunks.length)
    return pending.length===1?pending[0][0]:undefined
  }
  isClosed(id:string){return Boolean(id)&&this.closed.has(id)}
  open(id:string){
    if(!id||this.closed.has(id)||this.rows.has(id))return
    if(this.rows.size>=maxResponses)this.discard(this.rows.keys().next().value!)
    this.rows.set(id,{chunks:[],queuedMs:0})
  }

  append(id:string,value:T,ms:number,received:number){
    if(this.isClosed(id)||!Number.isFinite(ms)||ms<=0)return
    if(id&&!this.rows.has(id)&&this.requireCreated)return
    if(!id||this.preset==='none'){
      if(id)this.open(id)
      this.play({value,ms,received},this.io.wall())
      return
    }
    // Accept deltas from legacy servers that omit response.created.
    this.open(id)
    const row=this.rows.get(id)
    if(!row)return
    const config=playbackPresets[this.preset]
    const audioNow=this.io.clock()
    if(row.scheduledEnd!==undefined&&row.gapStart===undefined){
      if(audioNow>row.scheduledEnd+drainTolerance){
        row.gapStart=row.scheduledEnd
        this.boost=Math.min(config.wait-config.refill,this.boost+40)
        this.healthy=0
      }else if(++this.healthy>=12){
        this.healthy=0
        this.boost=Math.max(0,this.boost-20)
      }
    }
    row.chunks.push({value,ms,received})
    row.queuedMs+=ms
    const buffering=row.scheduledEnd===undefined||row.gapStart!==undefined
    const target=Math.min(config.wait,(row.scheduledEnd===undefined?config.initial:config.refill)+this.boost)
    const remaining=config.wait-(this.io.wall()-row.chunks[0].received)
    if(!buffering||row.queuedMs>=target||remaining<=0||row.chunks.length>=maxChunks){
      this.flush(row)
    }else if(row.timer===undefined){
      const token=row.token={}
      row.timer=this.io.setTimer(()=>{
        if(this.rows.get(id)!==row||row.token!==token)return
        try { this.flush(row) }catch { this.io.failed() }
      },remaining)
    }
  }

  done(id:string){
    const row=this.rows.get(id)
    if(row)this.flush(row)
    this.discard(id)
  }

  discard(id?:string){
    if(id===undefined){
      for(const response of this.rows.keys())this.discard(response)
      return
    }
    const row=this.rows.get(id)
    if(row)this.clearTimer(row)
    this.rows.delete(id)
    this.closed.add(id)
    // Bound the tombstone set without dropping live ids.
    if(this.closed.size>8192){
      this.closed.delete(this.closed.values().next().value!)
      this.requireCreated=true
    }
  }

  private clearTimer(row:Pending<T>){
    if(row.timer!==undefined)this.io.clearTimer(row.timer)
    row.timer=undefined
    row.token=undefined
  }

  private play(chunk:Chunk<T>,at:number){
    const actual=this.io.schedule(chunk.value)
    if(this.metrics.estimatedStartMs===null){
      this.metrics.initialHoldMs=this.preset==='none'?0:Math.round(Math.max(0,at-chunk.received))
      this.metrics.estimatedStartMs=Math.round(Math.max(0,at-chunk.received+(actual.start-this.io.clock())*1000))
      this.io.report({...this.metrics})
    }
    return actual
  }

  private flush(row:Pending<T>){
    this.clearTimer(row)
    const chunks=row.chunks
    row.chunks=[]
    row.queuedMs=0
    const at=this.io.wall()
    for(const chunk of chunks){
      const {start,end}=this.play(chunk,at)
      if(row.gapStart!==undefined){
        this.metrics.underruns++
        this.metrics.underrunMs+=Math.round(Math.max(0,(start-row.gapStart)*1000))
        this.io.report({...this.metrics})
        row.gapStart=undefined
      }
      row.scheduledEnd=end
    }
  }
}
