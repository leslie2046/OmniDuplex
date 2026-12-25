import {useState} from 'react'
import {StageIODetail} from './stage-io'
import {CorrelationId} from './correlation-id-view'
import type {CorrelationKind} from './correlation-id'
import {toolStart,knownOffset,type HistoryTurn} from './history-turns'
import {formatWaterfallTime,observedEnd} from './waterfall-viewport'
import { Button, Icon, Notice } from './ui'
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
const cascadeStageLabels=new Map([['1','响应判定（Judge）'],['2','LLM'],['3','Talker'],['4','Code2Wav'],['5','API 语音合成']])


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
    const submitOnly=model==='cascade'&&id==='4'&&start!==null
      &&!valid(s.omni_codec_recv_ms)&&!valid(s.omni_observed_first_ms)&&!valid(s.omni_observed_last_ms)&&!valid(s.omni_observed_finish_ms)
    return {id,label,stageId:id,submitOnly,asr:timingRole==='ASR'||timingRole==='API ASR',start,first:f,end,complete}
  })
}

function Waterfall({stages,model,requestNumber,sessionId,requestRef,canRead,nativePeers}:{stages:Record<string,Stage>;model?:string|null;requestNumber?:number;sessionId?:string;requestRef?:string;canRead?:boolean;nativePeers?:readonly string[]}){
  const [opened,setOpened]=useState<Set<string>>(new Set())
  const all=responseStages(stages,model)
  const rows=all.filter(row=>!row.submitOnly)
  const deferred=all.filter(row=>row.submitOnly)
  const max=observedEnd(rows)
  const scale=Math.max(1,max??0)
  const x=(v:number)=>v/scale*100
  return <figure className="perfWaterfall">
    <figcaption>{requestNumber===undefined?'Stage 瀑布图 · 兼容响应汇总':'原生请求 '+requestNumber+' · Stage 瀑布图（独立零点）'}</figcaption>
    {!rows.length?<small className="sessionStageMissing">本响应未上报 Stage 观测</small>:<>
      <div className="perfStageAxis"><small>阶段</small><small>{formatWaterfallTime(0,true)}<span>{max!==null&&max>0?formatWaterfallTime(max/2,true):''}</span>{formatWaterfallTime(max,true)}</small><small>耗时</small></div>
      <div className="perfLegend">{rows.map(r=>{
        const duration=r.start!==null&&r.end!==null?(r.complete?'':'≥ ')+formatWaterfallTime(r.end-r.start):'—'
        return <details key={r.id} className="perfStage" data-stage-id={r.stageId} onToggle={e=>{const open=e.currentTarget.open;setOpened(previous=>{const next=new Set(previous);if(open)next.add(r.id);else next.delete(r.id);return next})}}>
          <summary className="perfStageRow">
            <b title={'Stage '+r.stageId}>{r.asr?'语音识别（'+r.label+'）':r.label}</b>
            <svg viewBox="0 0 100 20" preserveAspectRatio="none" role="img" aria-label="各阶段提交、首输出、完成时间">
              <rect x="0" y="4" width="100" height="12" rx="1" className="perfTrack"/>
              {r.start!==null&&r.end!==null&&<rect x={x(r.start)} y="4" width={Math.max(0,x(r.end)-x(r.start))} height="12" rx="1" className={r.complete?'perfComplete':'perfPartial'}/>}
              {r.start!==null&&r.first!==null&&<rect x={x(r.start)} y="4" width={Math.max(0,x(r.first)-x(r.start))} height="12" rx="1" className="perfWait"/>}
              {r.first!==null&&<path d={'M'+x(r.first)+' 1 v18'} className="perfFirst" vectorEffect="non-scaling-stroke"/>}
            </svg><span className="perfDuration">{duration}<Icon name="ChevronDown"/></span>
          </summary>
          <small className="perfStageTimes">提交 {formatWaterfallTime(r.start)} · 首输出 {formatWaterfallTime(r.first)} · {r.complete?'完成':'末次观测'} {formatWaterfallTime(r.end)} · 耗时 {duration}</small>
          {opened.has(r.id)&&<StageIODetail sessionId={sessionId} requestRef={requestRef} stageId={r.stageId} canRead={canRead}/>}
        </details>
      })}</div>
    </>}
    {requestRef&&<details className="perfNativeId"><summary>查看原生请求 ID<Icon name="ChevronDown"/></summary><TraceId label="原生请求 ID" value={requestRef} kind="native" peers={nativePeers}/></details>}
    {!!deferred.length&&<details className="perfGateway"><summary>未观测到输出的 Stage（{deferred.length}）<Icon name="ChevronDown"/></summary>
      {deferred.map(row=><small key={row.id}>{row.label} · 已提交 {formatWaterfallTime(row.start)} · 未观测到输出或完成，耗时 —</small>)}
    </details>}
  </figure>
}

export function TraceId({label,value,kind,peers}:{label:string;value:string;kind:CorrelationKind;peers?:readonly string[]}){
  return <div className="traceId"><b>{label}</b><div className="traceIdValue"><CorrelationId kind={kind} value={value} peers={peers} copyLabel={'复制'+label} clickToCopy/></div></div>
}

function NativeRequests({detail,model,sessionId,canRead,nativePeers}:{detail:TraceDetail;model?:string|null;sessionId?:string;canRead?:boolean;nativePeers?:readonly string[]}){
  return <section className="perfSection" aria-label="原生请求 Trace">
    {detail.native_requests.map((r,i)=><section className="perfResponse" key={r.request_ref}>
      <Waterfall stages={r.stages} model={model} requestNumber={i+1} sessionId={sessionId} requestRef={r.request_ref} canRead={canRead} nativePeers={nativePeers}/>
    </section>)}
    <small>各原生请求时钟与网关独立。条形为观测区间，竖线为首输出；未完成或缺测不补齐。</small>
    {detail.native_requests_truncated&&<Notice>该响应超过 8 个原生请求，仅保留前 8 个已关联请求的观测。</Notice>}
  </section>
}

export function HistoryPerformance({rows,index,model,onSelect,onClose,sessionId,canRead}:{
  rows:HistoryTurn[];index:number;model?:string|null;sessionId?:string;canRead?:boolean;onSelect:(row:HistoryTurn)=>void;onClose:()=>void
}){
  const turn=rows[index],last=turn.parts.at(-1)?.trace
  const linked=rows.filter(t=>t.input)
  const pos=linked.indexOf(turn)
  const metric=(label:string,value:number|null)=><div><small>{label}</small><b>{formatWaterfallTime(value)}</b></div>
  return <div className="sessionPerformance" key={turn.id}>
    <div className="title"><h2 tabIndex={-1}>{turn.input?(turn.number===undefined?'用户输入':'第 '+turn.number+' 轮'):'未关联回复'} · 性能详情</h2>
      <Button type="text" aria-label="关闭性能详情" icon={<Icon name="X"/>} onClick={onClose}/></div>
    <div className="title"><small>{formatTime(turn.at)} · {turn.ignored?'已忽略':turn.interrupted?'已打断':status[last?.status??'']||'未知'}</small>
      {pos>=0&&<div className="tools">
        <Button type="text" aria-label="上一轮" icon={<Icon name="ChevronLeft"/>} disabled={!pos} onClick={()=>onSelect(linked[pos-1])}/>
        <Button type="text" aria-label="下一轮" icon={<Icon name="ChevronRight"/>} disabled={pos===linked.length-1} onClick={()=>onSelect(linked[pos+1])}/>
      </div>}</div>
    {!turn.input&&<Notice>缺少可靠输入标识，仅显示本次响应的记录。</Notice>}
    {turn.input&&!turn.ignored&&<div className="sessionMetrics">{metric('首字 TTFT',turn.firstText)}{metric('首音 TTFA',turn.firstAudio)}
      {metric(turn.interrupted?'打断时刻（估算）':last?.status==='cancelled'?'取消时刻':'整轮结束',turn.end)}</div>}
    {turn.ignored&&!turn.ignored.native_request&&<section className="perfRequests" aria-label="响应判定"><h3>响应判定</h3><div className="perfRequestMeta"><small>判定耗时</small><b>{formatWaterfallTime(turn.ignored.duration_ms)}</b></div><small>明确判定无需回应，本轮到此结束。</small></section>}
    {turn.ignored?.native_request&&<section className="perfRequests" aria-label="请求与 Stage 明细"><h3>响应判定 · Stage 明细</h3><Waterfall model={model} stages={turn.ignored.native_request.stages} requestNumber={1} requestRef={turn.ignored.native_request.request_ref} sessionId={sessionId} canRead={canRead}/></section>}
    {turn.parts.length>0&&<section className="perfRequests" aria-label="请求与 Stage 明细"><h3>请求与 Stage 明细</h3>
      {turn.parts.map(({trace,calls},i)=><section className="perfRequest" key={trace.id} aria-label={'请求 '+(i+1)}>
        <div className="traceGroupHeading"><b>请求 {i+1} · {status[trace.status]||'未知'}</b></div>
        <RequestDetails row={trace} calls={calls} model={model} sessionId={sessionId} canRead={canRead} nativePeers={turn.parts.flatMap(p=>p.trace.trace_detail?.native_requests.map(n=>n.request_ref)??[])} orphan={!turn.input} asrMissing={i===0&&trace.origin==='asr'&&!turn.parts.some(({trace:t})=>{
          const requests=t.trace_detail?.native_requests
          return requests?.length?requests.some(r=>responseStages(r.stages,model).some(s=>s.asr)):responseStages(t.stages,model).some(s=>s.asr)
        })}/>
      </section>)}
    </section>}
    <section className="traceIds" aria-label="关联 ID">
      <h3>关联 ID</h3>
      {turn.input&&<TraceId label="输入关联 ID" kind="input" value={turn.input}/>}
      {turn.parts.map(({trace},i)=><section key={trace.id} className="traceIdResponse" aria-label={'请求 '+(i+1)+' 关联 ID'}>
        <b>请求 {i+1} · {status[trace.status]||'未知'}</b>
        <TraceId label="响应关联 ID" kind="res" value={trace.id} peers={turn.parts.map(p=>p.trace.id)}/>
      </section>)}
    </section>
  </div>
}

function RequestDetails({row,calls,model,orphan,asrMissing,sessionId,canRead,nativePeers}:{row:PersistedTrace;calls:HistoryTurn["parts"][number]["calls"];model?:string|null;orphan:boolean;asrMissing:boolean;sessionId?:string;canRead?:boolean;nativePeers?:readonly string[]}){
  const detail=row.trace_detail,g=detail?.gateway
  const events:[string,number|null][] = g ? [
    ['轮次结束',g.endpoint_ms],[row.origin==='text'?'文字提交':'ASR 完成',g.input_ms],
    ['响应创建',g.response_created_ms],['首文本',g.first_text_ms],
    ['首音频包',g.first_audio_ms],['响应结束',g.response_end_ms]
  ] : []
  events.sort((a,b)=>(a[1]??Infinity)-(b[1]??Infinity))
  const responseDuration=g&&valid(g.response_created_ms)&&valid(g.response_end_ms)&&g.response_end_ms>=g.response_created_ms
    ?g.response_end_ms-g.response_created_ms:null
  const toolStarts=calls.map(call=>toolStart(row,call))
  const toolEnds=calls.map((call,i)=>toolStarts[i]!=null&&valid(call.total_ms)?toolStarts[i]!+call.total_ms:null)
  const parallel=toolStarts.every(knownOffset)&&toolEnds.every(knownOffset)&&toolStarts.some((v,j)=>j>0&&v<toolEnds[j-1])
    ?Math.max(...toolEnds)-Math.min(...toolStarts):null
  return <>
    <div className="perfRequestMeta"><small>{formatTime(row.started_at)}</small>
      {orphan&&<small>首字 {formatWaterfallTime(row.ttft_ms)} · 首音 {formatWaterfallTime(row.ttfa_ms)}</small>}
      <dl><dt>输入 / 输出 Token</dt><dd>{row.input_tokens??'—'} / {row.output_tokens??'—'}</dd>
        <dt>原生请求</dt><dd>{detail?.native_requests?.length?detail.native_requests.length+' 个':'未记录'}</dd></dl>
    </div>
    <details className="perfGateway" aria-label="网关响应时间轴">
      <summary>网关时间轴明细<Icon name="ChevronDown"/></summary>
      <small>{g?'从最早关联事件起算。以下为事件时刻，不是阶段耗时。':'未上报网关时间轴。'}</small>
      <dl className="perfGatewayEvents">{events.map(([name,time])=><div key={name}><dt>{name}</dt><dd>{formatWaterfallTime(time)}</dd></div>)}
        <div><dt>轮次结束事件 → 首音</dt><dd>{formatWaterfallTime(row.endpoint_to_audio_ms)}</dd></div>
        <div><dt>本响应首字 / 首音</dt><dd>{formatWaterfallTime(row.ttft_ms)} / {formatWaterfallTime(row.ttfa_ms)}</dd></div>
        <div><dt>本响应耗时</dt><dd>{formatWaterfallTime(responseDuration)}</dd></div>
      </dl>
      {!orphan&&!!calls.length&&<><small>本请求工具调用{parallel!==null?' · 并行 '+formatWaterfallTime(parallel):''}</small>
        <dl className="perfGatewayEvents">{calls.map(call=><div key={call.id}><dt>{call.tool_name}{call.status==='cancelled'?' · 已取消':call.status==='completed'?' · 成功':call.status==='pending'?' · 未记录结束':' · 失败'}</dt><dd>{formatWaterfallTime(call.total_ms)}</dd></div>)}</dl></>}

    </details>
    {detail?.native_requests?.length?<NativeRequests detail={detail} model={model} sessionId={sessionId} canRead={canRead} nativePeers={nativePeers}/>:<>
      <Waterfall stages={row.stages} model={model} canRead={canRead}/>
      {Object.keys(row.stages).length>0&&<small>旧版响应汇总可能包含多个原生请求，不保证共用请求零点。</small>}
    </>}
    {asrMissing&&<small>语音识别耗时 —（未上报）</small>}
  </>
}
