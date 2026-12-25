import type {Schema} from './api-contract'

type Trace=Schema['ResponseTrace']
type Message=Schema['HistoryMessage']
type Call=Schema['McpCallTrace']
type Part={trace:Trace;reply?:Message;calls:Call[]}
export type HistoryTurn={
  id:string;input?:string;message?:Message;parts:Part[];at:string;number?:number
  interrupted?:boolean;firstText:number|null;firstAudio:number|null;end:number|null;ignored?:Message['ignored_judge']
}
export const knownOffset=(v:number|null|undefined):v is number=>v!=null&&Number.isFinite(v)
export const valid=(v:number|null|undefined):v is number=>knownOffset(v)&&v>=0
// Signed positions are real observations. Intersect with the chart's ASR/text zero, without rebasing durations.
export function visibleInterval(start:number|null,length:number|null):[number,number]|null{
  if(!knownOffset(start)||!valid(length)||!Number.isFinite(start+length)||start+length<0)return null
  return [Math.max(0,start),start+length]
}
export function offset(trace:Trace,field:'response_created_ms'|'response_end_ms'){
  const g=trace.trace_detail?.gateway
  return g&&valid(g.input_ms)&&valid(g[field])?g[field]-g.input_ms:null
}
// Wall clocks are only used to estimate a tool's position relative to its own response.
export function toolStart(trace:Trace,call:Call){
  const start=offset(trace,'response_created_ms')
  const delta=Date.parse(call.started_at)-Date.parse(trace.started_at)
  return start!=null&&valid(delta)?start+delta:null
}
function first(values:(number|null)[]){
  const known=values.filter(valid)
  return known.length?Math.min(...known):null
}

// Start with input identity. Timestamps only order already identified groups.
export function historyTurns(responses:Map<string,Trace>,messages:Map<string,Message>,tools:Map<string,Call>){
  const calls=new Map<string,Call[]>(),unlinked:Call[]=[]
  for(const call of tools.values()){
    const key=call.response_ref
    if(!key||!responses.has(key)){unlinked.push(call);continue}
    if(!calls.has(key))calls.set(key,[])
    calls.get(key)!.push(call)
  }
  const groups=new Map<string,HistoryTurn>()
  function ensure(id:string,at:string,input?:string,message?:Message){
    if(!groups.has(id))groups.set(id,{id,at,input,message,parts:[],firstText:null,firstAudio:null,end:null})
    return groups.get(id)!
  }
  for(const m of messages.values()){
    if(m.role==='user')ensure('input:'+m.id,m.observed_at,m.id,m)
    else if(!responses.has(m.id))ensure('message:'+m.id,m.observed_at,undefined,m)
  }
  const traces=Array.from(responses.values()).sort((a,b)=>Date.parse(a.started_at)-Date.parse(b.started_at))
  for(const trace of traces){
    const input=trace.input_ref||undefined
    const turn=ensure(input?'input:'+input:'response:'+trace.id,trace.started_at,input)
    const reply=messages.get(trace.id)
    turn.parts.push({trace,reply:reply?.role==='assistant'?reply:undefined,
      calls:(calls.get(trace.id)??[]).sort((a,b)=>Date.parse(a.started_at)-Date.parse(b.started_at))})
  }
  const entries=Array.from(groups.values()).sort((a,b)=>Date.parse(a.at)-Date.parse(b.at))
  let number=0
  for(const turn of entries){
    if(!turn.input)continue
    turn.number=++number
    if(!turn.parts.length){turn.ignored=turn.message?.ignored_judge;continue}
    turn.firstText=first(turn.parts.map(p=>p.trace.ttft_ms))
    turn.firstAudio=first(turn.parts.map(p=>p.trace.ttfa_ms))
    const ends=turn.parts.map(p=>offset(p.trace,'response_end_ms'))
    const last=turn.parts.at(-1)!
    const cancelled=last.calls.filter(c=>c.status==='cancelled')
    if(cancelled.length&&last.trace.status==='completed'){
      turn.interrupted=true
      for(const call of cancelled){
        const start=toolStart(last.trace,call)
        ends.push(knownOffset(start)&&valid(call.total_ms)?start+call.total_ms:null)
      }
    }
    if(ends.every(valid))turn.end=Math.max(...ends)
  }
  return {entries,unlinked,turns:entries.filter(t=>t.parts.length||t.ignored)}
}
