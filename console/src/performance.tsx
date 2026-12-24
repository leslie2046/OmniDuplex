import {offset,toolStart,type HistoryTurn} from './history-turns'
import {formatWaterfallTime} from './waterfall-viewport'
import { Button, CopyButton, Icon, Notice } from './ui'
import { formatTime } from './client'
import type { BrowserPlaybackMetrics } from './browser-playback'
import type { ApiResponse } from './api-contract'
import './performance.css'

type TracePage=ApiResponse<'/api/me/sessions/{session_id}/responses'>
type PersistedTrace=TracePage['items'][number]
type Stage=PersistedTrace['stages'][string]
// Live socket and older servers may lack newly added observation fields.
type LateFields=keyof BrowserPlaybackMetrics|'trace_detail'
export type ResponseTrace=Omit<PersistedTrace,LateFields>&Partial<Pick<PersistedTrace,LateFields>>
type TraceDetail=NonNullable<PersistedTrace['trace_detail']>
const status:Record<string,string>={completed:'已完成',cancelled:'已取消',failed:'失败',incomplete:'未完整记录'}
export const ms=(n:number|null|undefined)=>n==null?'—':Math.round(n)+' ms'
const valid=(v:unknown):v is number=>typeof v==='number'&&Number.isFinite(v)&&v>=0
// Native Cascade topology: local/API LLM share 2 even when token usage is absent.
const cascadeStageLabels=new Map([['1','响应判定（Judge）'],['2','LLM'],['5','API 语音合成']])


export function responseStages(stages:Record<string,Stage>,model?:string|null){
  return Object.entries(stages).sort(([a],[b])=>Number(a)-Number(b)).map(([id,s])=>{
    // Keep the existing observation-field selection independent of display names.
    const timingRole=model==='aura'?(['ASR','AURA · LLM','Talker','Code2Wav'][Number(id)]||'Stage '+id):
      id==='0'?(s.omni_api_asr_completed===true?'API ASR':'ASR'):valid(s.omni_codec_recv_ms)?'Code2Wav':valid(s.omni_codec_first_ms)?'Talker':
      valid(s.omni_llm_output_tokens)?'LLM':'Stage '+id
    // These IDs describe the registered Cascade topology only, not AURA or unknown history.
    // See plugins/omniduplex_native/topology.py and api_tts_profile.py.
    const label=(model==='cascade'?cascadeStageLabels.get(id):undefined)??timingRole
    const codec=timingRole==='Code2Wav',talker=timingRole==='Talker'
    const submit=codec?s.omni_codec_recv_ms:s.omni_observed_submit_ms
    const first=talker?s.omni_codec_first_ms:s.omni_observed_first_ms
    const last=talker?s.omni_codec_last_ms:s.omni_observed_last_ms
    const finish=s.omni_observed_finish_ms
    const start=valid(submit)?submit:null
    const f=start!==null&&valid(first)&&first>=start?first:null
    const complete=start!==null&&valid(finish)&&finish>=start&&(f===null||finish>=f)
    const end=complete?finish as number:f!==null&&valid(last)&&last>=f?last:null
    return {id,label,stageId:id,asr:timingRole==='ASR'||timingRole==='API ASR',start,first:f,end,complete}
  })
}

function Waterfall({stages,model,requestScoped=false}:{stages:Record<string,Stage>;model?:string|null;requestScoped?:boolean}){
  const rows=responseStages(stages,model)
  if(!rows.length)return <small className="sessionStageMissing">本响应未上报 Stage 观测</small>
  const scale=Math.max(1,...rows.flatMap(r=>[r.start??0,r.first??0,r.end??0]))
  const x=(v:number)=>v/scale*360
  return <div className="perfStages">
    <figure className="perfWaterfall"><figcaption>{requestScoped?'Stage 瀑布图 · 原生请求零点（ms）':'Stage 瀑布图 · 兼容响应汇总（ms）'}</figcaption>
      <svg viewBox={'0 0 360 '+(24+rows.length*34)} role="img" aria-label="各阶段提交、首输出、完成时间">
        {[0,1,2,3,4].map(i=><g key={i}><path d={'M'+(i*90)+' 20 V'+(24+rows.length*34)} className="perfGridLine"/><text x={i*90} y="13" textAnchor={i===0?'start':i===4?'end':'middle'}>{Math.round(scale*i/4)}</text></g>)}
        {rows.map((r,i)=><g key={r.id}>
          {r.start!==null&&r.end!==null&&<rect x={x(r.start)} y={28+i*34} width={Math.max(0,x(r.end)-x(r.start))} height="20" rx="3" className={r.complete?'perfComplete':'perfPartial'}/>}
          {r.start!==null&&r.first!==null&&<rect x={x(r.start)} y={28+i*34} width={Math.max(0,x(r.first)-x(r.start))} height="20" rx="3" className="perfWait"/>}
          {r.first!==null&&<path d={'M'+x(r.first)+' '+(25+i*34)+' v26'} className="perfFirst"/>}
        </g>)}
      </svg>
      <div className="perfLegend">{rows.map(r=><div key={r.id} data-stage-id={r.stageId}><b title={'Stage '+r.stageId}>{r.label}</b><small>提交 {ms(r.start)} · 首输出 {ms(r.first)} · {r.complete?'完成':'末次观测'} {ms(r.end)} · 耗时 {r.start!==null&&r.end!==null?(r.complete?'':'≥ ')+ms(r.end-r.start):'—'}</small></div>)}</div>
    </figure>
    <Notice>条形为已观测区间，竖线为首输出。未完成或无可靠边界不补齐。{requestScoped?'该请求的原生时钟与网关独立。':'旧版响应汇总可能包含多个原生请求，不保证共用请求零点。'}</Notice>
  </div>
}

function TraceId({label,value}:{label:string;value:string}){
  return <div className="traceId"><b>{label}</b><div className="traceIdValue"><code>{value||'—'}</code>
    {value&&<CopyButton key={value} label={'复制'+label} value={value} iconOnly/>}</div></div>
}

function NativeRequests({detail,model}:{detail:TraceDetail;model?:string|null}){
  return <section className="perfSection" aria-label="原生请求 Trace"><h3>原生请求 Trace</h3>
    <small>已关联 {detail.native_requests.length} 个独立原生请求。每个请求使用自己的时间轴。</small>
    {detail.native_requests.map((r,i)=><section className="perfResponse" key={r.request_ref}>
      <b>原生请求 {i+1}</b>
      <Waterfall stages={r.stages} model={model} requestScoped/>
    </section>)}
    {detail.native_requests_truncated&&<Notice>该响应超过 8 个原生请求，仅保留前 8 个已关联请求的观测。</Notice>}
  </section>
}

type Segment={name:string;start:number|null;length:number|null;kind:string}
function TurnChart({turn}:{turn:HistoryTurn}){
  const sections:{name:string;segments:Segment[]}[]=[]
  let batch=0
  if(turn.ignored)sections.push({name:'响应判定',segments:[
    {name:'Judge',start:0,length:turn.ignored.duration_ms,kind:'model'}]})
  for(const [i,{trace,calls}] of turn.parts.entries()){
    const start=offset(trace,'response_created_ms'),end=offset(trace,'response_end_ms')
    const g=trace.trace_detail?.gateway
    const length=g&&valid(g.response_end_ms)&&valid(g.response_created_ms)&&g.response_end_ms>=g.response_created_ms
      ?g.response_end_ms-g.response_created_ms:null
    sections.push({name:'请求 '+(i+1)+' · '+(calls.length?'发起工具调用':'生成回答'),
      segments:[{name:calls.length?'模型处理':'回复生成',start:end==null?null:start,length,kind:calls.length?'model':'reply'}]})
    if(!calls.length)continue
    const segments=calls.map(c=>({name:c.tool_name,start:toolStart(trace,c),length:c.total_ms,kind:'tool'}))
    const starts=segments.map(s=>s.start)
    const ends=segments.map(s=>s.start!=null&&valid(s.length)?s.start+s.length:null)
    let parallel=''
    if(starts.every(valid)&&ends.every(valid)&&starts.some((v,j)=>j>0&&v<ends[j-1]))
      parallel=' · 并行 '+formatWaterfallTime(Math.max(...ends)-Math.min(...starts))
    sections.push({name:'第 '+(++batch)+' 批工具'+parallel,segments})
  }
  if(!turn.ignored)sections.push({name:'整轮首包',segments:[
    {name:'首字',start:0,length:turn.firstText,kind:'first'},
    {name:'首音',start:0,length:turn.firstAudio,kind:'first'}]})
  const segments=sections.flatMap(g=>g.segments)
  const limit=Math.max(0,...segments.map(s=>valid(s.start)&&valid(s.length)?s.start+s.length:0))
  const scale=Math.max(1,limit)
  return <section className="historyChart">
    <h3>整轮性能瀑布图<small>{turn.ignored?'未生成回复':turn.parts.length+' 次响应 · '+turn.parts.reduce((n,p)=>n+p.calls.length,0)+' 次工具调用'}</small></h3>
    <div className="historySpan"><small>阶段</small><small className="title">0<span>{limit?formatWaterfallTime(limit,true):'—'}</span></small><small>耗时</small></div>
    {sections.map(group=><div key={group.name}>
      <b>{group.name}</b>
      {group.segments.map(({name,start,length,kind},i)=><div className="historySpan" key={i} data-kind={kind}>
        <span>{name}</span>
        <svg viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden>
          <path d="M0 4H100" stroke="var(--od-bg)" strokeWidth="6"/>
          {valid(start)&&valid(length)&&<line x1={100*start/scale} x2={100*(start+length)/scale} y1="4" y2="4" stroke="currentColor" strokeWidth="6"/>}
        </svg><span>{formatWaterfallTime(length)}</span></div>)}
    </div>)}
    <small>{turn.ignored?'明确判定无需回应，本轮到此结束。':
      (turn.parts[0].trace.origin==='text'?'从文字提交起算。':'从网关收到 ASR 完成事件起算。')+
      (batch?'工具位置按服务端记录估算，并行耗时不累加。':'')}
      {segments.some(s=>!valid(s.start))&&'缺少时间锚点的阶段不绘制位置。'}</small>
  </section>
}

export function HistoryPerformance({rows,index,model,onSelect,onClose}:{
  rows:HistoryTurn[];index:number;model?:string|null;onSelect:(row:HistoryTurn)=>void;onClose:()=>void
}){
  const turn=rows[index],last=turn.parts.at(-1)?.trace
  const linked=rows.filter(t=>t.input)
  const pos=linked.indexOf(turn)
  const metric=(label:string,value:number|null)=><div><small>{label}</small><b>{formatWaterfallTime(value)}</b></div>
  return <div className="sessionPerformance" key={turn.id}>
    <div className="title"><h2 tabIndex={-1}>{turn.input?'第 '+turn.number+' 轮':'未关联回复'} · 性能详情</h2>
      <Button type="text" aria-label="关闭性能详情" icon={<Icon name="X"/>} onClick={onClose}/></div>
    <div className="title"><small>{formatTime(turn.at)} · {turn.ignored?'已忽略':turn.interrupted?'已打断':status[last?.status??'']||'未知'}</small>
      {pos>=0&&<div className="tools">
        <Button type="text" aria-label="上一轮" icon={<Icon name="ChevronLeft"/>} disabled={!pos} onClick={()=>onSelect(linked[pos-1])}/>
        <Button type="text" aria-label="下一轮" icon={<Icon name="ChevronRight"/>} disabled={pos===linked.length-1} onClick={()=>onSelect(linked[pos+1])}/>
      </div>}</div>
    {!turn.input&&<Notice>缺少可靠输入标识，仅显示本次响应的记录。</Notice>}
    {turn.input&&!turn.ignored&&<div className="sessionMetrics">{metric('首字 TTFT',turn.firstText)}{metric('首音 TTFA',turn.firstAudio)}
      {metric(turn.interrupted?'打断时刻（估算）':last?.status==='cancelled'?'取消时刻':'整轮结束',turn.end)}</div>}
    {turn.input&&<TurnChart turn={turn}/>}
    {turn.parts.map(({trace},i)=><section className="nativeHistory" key={trace.id}>
      <div className="traceGroupHeading"><b>请求 {i+1} · {status[trace.status]||'未知'}</b><small>网关与原生阶段</small></div>
      <RequestDetails row={trace} model={model}/>
    </section>)}
    <section className="traceIds" aria-label="关联 ID">
      <h3>关联 ID</h3>
      {turn.input&&<TraceId label="输入关联 ID" value={turn.input}/>}
      {turn.parts.map(({trace},i)=><section key={trace.id} className="traceIdResponse" aria-label={'请求 '+(i+1)+' 关联 ID'}>
        <b>请求 {i+1} · {status[trace.status]||'未知'}</b>
        <TraceId label="响应关联 ID" value={trace.id}/>
        {trace.trace_detail?.native_requests.map((r,j)=><div className="traceIdNative" key={r.request_ref} aria-label={'原生请求 '+(j+1)}>
          <small>原生请求 {j+1}</small>
          <TraceId label="原生请求 ID" value={r.request_ref}/>
        </div>)}
      </section>)}
    </section>
  </div>
}

function RequestDetails({row,model}:{row:PersistedTrace;model?:string|null}){
  const detail=row.trace_detail,g=detail?.gateway
  const events:[string,number|null][] = g ? [
    ['轮次结束',g.endpoint_ms],[row.origin==='text'?'文字提交':'ASR 完成',g.input_ms],
    ['响应创建',g.response_created_ms],['首文本',g.first_text_ms],
    ['首音频包',g.first_audio_ms],['响应结束',g.response_end_ms]
  ] : []
  events.sort((a,b)=>(a[1]??Infinity)-(b[1]??Infinity))
  const scale=Math.max(1,...events.map(([,v])=>v??0))
  return <div>
    <small>{formatTime(row.started_at)} · 首字 {ms(row.ttft_ms)} · 首音 {ms(row.ttfa_ms)}</small>
    {g&&<section aria-label="网关响应时间轴"><h3>网关时间轴<small>从最早关联事件起算</small></h3>
      <div className="sessionTiming" role="img" aria-label="网关事件时间轴">
        {events.map(([name,time])=><div key={name} className={name==='首文本'||name==='首音频包'?'firstOutput':''}>{name}
          <svg viewBox="0 0 100 8" preserveAspectRatio="none" aria-hidden>
            <line x1="0" x2="100" y1="4" y2="4" stroke="var(--od-bg)" strokeWidth="6"/>
            {time!=null&&<line x1="0" x2={100*time/scale} y1="4" y2="4" stroke="currentColor" strokeWidth="6"/>}
          </svg><span>{ms(time)}</span></div>)}
      </div>
    </section>}
    <dl><dt>轮次结束事件 → 首音</dt><dd>{ms(row.endpoint_to_audio_ms)}</dd>
      <dt>输入 / 输出 Token</dt><dd>{row.input_tokens??'—'} / {row.output_tokens??'—'}</dd></dl>
    {detail?.native_requests.length?<section className="nativeHistory" key={row.id}>
      <div className="traceGroupHeading"><b>原生请求 · {detail.native_requests.length} 个</b></div>
      <NativeRequests detail={detail} model={model}/></section>:
      <Waterfall stages={row.stages} model={model}/>}
  </div>
}
