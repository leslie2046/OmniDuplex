import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Empty, Notice, Pagination, Spin, Table } from './ui'
import { formatTime, request } from './client'
import McpTraces from './mcp-traces'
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
type GatewayTimeline=TraceDetail['gateway']
const status:Record<string,string>={completed:'已完成',cancelled:'已取消',failed:'失败',incomplete:'未完整记录'}
export const ms=(n:number|null|undefined)=>n==null?'—':Math.round(n)+' ms'
const valid=(v:unknown):v is number=>typeof v==='number'&&Number.isFinite(v)&&v>=0

export function responseStages(stages:Record<string,Stage>,model?:string|null){
  return Object.entries(stages).sort(([a],[b])=>Number(a)-Number(b)).map(([id,s])=>{
    const label=model==='aura'?(['ASR','AURA · LLM','Talker','Code2Wav'][Number(id)]||'Stage '+id):
      id==='0'?(s.omni_api_asr_completed===true?'API ASR':'ASR'):valid(s.omni_codec_recv_ms)?'Code2Wav':valid(s.omni_codec_first_ms)?'Talker':
      valid(s.omni_llm_output_tokens)?'LLM':'Stage '+id
    const codec=label==='Code2Wav',talker=label==='Talker'
    const submit=codec?s.omni_codec_recv_ms:s.omni_observed_submit_ms
    const first=talker?s.omni_codec_first_ms:s.omni_observed_first_ms
    const last=talker?s.omni_codec_last_ms:s.omni_observed_last_ms
    const finish=s.omni_observed_finish_ms
    const start=valid(submit)?submit:null
    const f=start!==null&&valid(first)&&first>=start?first:null
    const complete=start!==null&&valid(finish)&&finish>=start&&(f===null||finish>=f)
    const end=complete?finish as number:f!==null&&valid(last)&&last>=f?last:null
    return {id,label,start,first:f,end,complete}
  })
}

function Waterfall({stages,model,requestScoped=false}:{stages:Record<string,Stage>;model?:string|null;requestScoped?:boolean}){
  const rows=responseStages(stages,model)
  if(!rows.length)return <Empty description="本响应未上报 Stage 观测"/>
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
      <div className="perfLegend">{rows.map(r=><div key={r.id}><b>{r.label}</b><small>提交 {ms(r.start)} · 首输出 {ms(r.first)} · {r.complete?'完成':'末次观测'} {ms(r.end)} · 耗时 {r.start!==null&&r.end!==null?(r.complete?'':'≥ ')+ms(r.end-r.start):'—'}</small></div>)}</div>
    </figure>
    <Notice>条形为已观测区间，竖线为首输出。未完成或无可靠边界不补齐。{requestScoped?'该请求的原生时钟与网关独立。':'旧版响应汇总可能包含多个原生请求，不保证共用请求零点。'}</Notice>
  </div>
}

export function BrowserPlaybackDetails({row}:{row:Partial<Pick<PersistedTrace,keyof BrowserPlaybackMetrics>>}){
  return <div className="perfSection"><h3>浏览器首播（客户端观测）</h3><dl>
    <dt>首音频包 → 首播</dt><dd>{ms(row.browser_packet_to_playback_ms)}</dd>
    <dt>ASR 完成事件 → 首播</dt><dd>{ms(row.browser_asr_to_playback_ms)}</dd>
    <dt>轮次结束事件 → 首播</dt><dd>{ms(row.browser_endpoint_to_playback_ms)}</dd>
  </dl><small>依据 Web Audio 输出设备时钟与本地单调时钟测得的首播估计，非扬声器回采。仅明确关联输入时显示 ASR / 轮次延迟；不与网关 TTFA 混算。</small></div>
}

function GatewayEvents({events}:{events:GatewayTimeline}){
  const labels:Record<keyof GatewayTimeline,string>={input_ms:'输入提交 / ASR 完成',endpoint_ms:'轮次结束事件',
    response_created_ms:'响应创建',first_text_ms:'首文本',first_audio_ms:'首音频包',response_end_ms:'响应观测结束'}
  const rows=(Object.keys(labels) as (keyof GatewayTimeline)[]).map(key=>({key,name:labels[key],at:events[key]}))
    .filter((r):r is {key:keyof GatewayTimeline;name:string;at:number}=>valid(r.at)).sort((a,b)=>a.at-b.at)
  const scale=Math.max(1,...rows.map(r=>r.at))
  return <section className="perfSection" aria-label="网关响应时间轴">
    <h3>网关响应时间轴</h3>
    <figure className="perfWaterfall"><figcaption>最早关联观测为零点（ms）</figcaption>
      <svg viewBox={'0 0 360 '+(24+rows.length*34)} role="img" aria-label="网关事件时间轴">
        {[0,1,2,3,4].map(i=><g key={i}><path d={'M'+(i*90)+' 20 V'+(24+rows.length*34)} className="perfGridLine"/><text x={i*90} y="13" textAnchor={i===0?'start':i===4?'end':'middle'}>{Math.round(scale*i/4)}</text></g>)}
        {rows.map((r,i)=><g key={r.key}><path d={'M0 '+(38+i*34)+' H'+(r.at/scale*360)} className="perfGridLine"/><path d={'M'+(r.at/scale*360)+' '+(27+i*34)+' v22'} className="perfFirst"/></g>)}
      </svg>
      <dl>{rows.map(r=><div key={r.key}><dt>{r.name}</dt><dd>{ms(r.at)}</dd></div>)}</dl>
    </figure>
    <Notice>仅显示同一网关单调时钟上实际关联的事件。未收到响应结束时，结束点是停止观测的时间，不代表推理正常完成。</Notice>
  </section>
}

function NativeRequests({detail,model}:{detail:TraceDetail;model?:string|null}){
  return <section className="perfSection" aria-label="原生请求 Trace"><h3>原生请求 Trace</h3>
    <small>已关联 {detail.native_requests.length} 个独立原生请求。每个请求使用自己的时间轴。</small>
    {detail.native_requests.map(r=><details className="perfResponse" key={r.request_ref}>
      <summary>请求 <code title={r.request_ref}>{r.request_ref.slice(0,12)}…</code></summary>
      <Waterfall stages={r.stages} model={model} requestScoped/>
    </details>)}
    {detail.native_requests_truncated&&<Notice>该响应超过 8 个原生请求，仅保留前 8 个已关联请求的观测。</Notice>}
    <Notice>原生阶段观测不是 GPU 内核执行时间。终态或阶段边界未上报时不补估算值。</Notice>
  </section>
}

export function ResponseDetails({row,model,sessionId,mcpEnabled=false}:{row:ResponseTrace;model?:string|null;sessionId?:string;mcpEnabled?:boolean}){
  const [showMcp,setShowMcp]=useState(false)
  return <details className="perfResponse"><summary><span>{formatTime(row.started_at)} · {status[row.status]||'未知'}</span><small>TTFT {ms(row.ttft_ms)} · TTFA {ms(row.ttfa_ms)}</small></summary>
    <dl><dt>响应关联 ID</dt><dd><code title={row.id}>{row.id.slice(0,12)}…</code></dd><dt>输入锚点</dt><dd>{row.origin==='text'?'文字提交':row.origin==='asr'?'ASR 完成':'未关联'}</dd>
      <dt>TTFT（网关）</dt><dd>{ms(row.ttft_ms)}</dd><dt>TTFA（网关）</dt><dd>{ms(row.ttfa_ms)}</dd>
      <dt>轮次结束事件 → 首音频</dt><dd>{ms(row.endpoint_to_audio_ms)}</dd>
      <dt>输入 / 输出 Token</dt><dd>{row.input_tokens??'—'} / {row.output_tokens??'—'}</dd>
      <dt>Token 来源</dt><dd>{row.token_source==='response_usage'?'原生 response.usage':row.token_source==='native_stage'?'原生 Stage 计数':'未上报'}</dd></dl>
    {row.browser_packet_to_playback_ms!=null&&<BrowserPlaybackDetails row={row}/>}
    {row.trace_detail&&<GatewayEvents events={row.trace_detail.gateway}/>}
    {row.trace_detail?.native_requests.length?<NativeRequests detail={row.trace_detail} model={model}/>:<Waterfall stages={row.stages} model={model}/>}
    {sessionId&&mcpEnabled&&<><Button onClick={()=>setShowMcp(v=>!v)}>{showMcp?'收起关联 MCP':'查看关联 MCP'}</Button>{showMcp&&<McpTraces sessionId={sessionId} responseRef={row.id}/>}</>}
  </details>
}

type AsrPage=ApiResponse<'/api/me/sessions/{session_id}/asr-calls'>
type AsrCall=AsrPage['items'][number]
const asrStatus:Record<AsrCall['status'],string>={unknown:'未知终态',succeeded:'成功',empty:'空结果',failed:'失败',cancelled:'取消'}
function AsrAttempts({sessionId}:{sessionId:string}){
  const [page,setPage]=useState(1)
  const query=useQuery({queryKey:['session-asr-calls',sessionId,page],
    queryFn:()=>request<AsrPage>('/api/me/sessions/'+sessionId+'/asr-calls?page='+page),refetchInterval:15000})
  const rows=query.data?.items||[]
  if(query.data&&!query.data.asr_model&&!query.data.total)return null
  return <section className="perfSection" aria-label="ASR 识别请求"><div className="title"><h3>ASR 识别请求</h3><Button type="link" onClick={()=>void query.refetch()}>刷新</Button></div>
    {query.isPending?<Spin/>:query.isError?<Alert type="error" message="无法读取 ASR 识别记录"/>:query.data&&<>
      <small>历史 ASR 模型：{query.data.asr_model||'未记录'} · 共 {query.data.total} 次识别尝试</small>
      {!rows.length?<Empty description="暂无已观测的远程识别请求"/>:<>
      <div className="wide"><Table<AsrCall> flat rowKey="id" dataSource={rows} pagination={false} columns={[
        {title:'识别请求 / 时间',render:(_,r)=><><code title={r.id}>{r.id.slice(0,12)}…</code><small>{formatTime(r.observed_at)}</small></>},
        {title:'终态',render:(_,r)=><span className={'state '+(r.status==='succeeded'?'active':r.status==='failed'||r.status==='empty'?'pending':'')}>{asrStatus[r.status]}</span>},
        {title:'识别耗时',render:(_,r)=>ms(r.total_ms)},
        {title:'关联响应 Trace',render:(_,r)=>r.response_trace_observed===null?'无法关联':r.response_trace_observed?'已观测到':'未观测到'}
      ]}/></div>
      <div className="narrow">{rows.map(r=><article key={r.id}><div className="title"><code>{r.id.slice(0,12)}…</code><span className={'state '+(r.status==='succeeded'?'active':r.status==='failed'?'pending':'')}>{asrStatus[r.status]}</span></div>
      <dl><dt>时间</dt><dd>{formatTime(r.observed_at)}</dd><dt>识别耗时</dt><dd>{ms(r.total_ms)}</dd><dt>关联响应 Trace</dt><dd>{r.response_trace_observed===null?'无法关联':r.response_trace_observed?'已观测到':'未观测到'}</dd></dl></article>)}</div>
      <Pagination simple current={page} total={query.data.total} pageSize={10} hideOnSinglePage showSizeChanger={false} onChange={setPage}/>
      </>}
      <Notice>记录不含音频或转录正文。没有关联响应 Trace 不代表 Judge 拒绝；未知终态和缺失耗时不按失败或 0 处理。</Notice>
    </>}
  </section>
}
export function SessionPerformance({sessionId}:{sessionId:string}){
  const [page,setPage]=useState(1)
  const query=useQuery({queryKey:['session-performance',sessionId,page],queryFn:()=>request<TracePage>('/api/me/sessions/'+sessionId+'/responses?page='+page),refetchInterval:15000})
  return <>{query.data?.model==='cascade-api'&&<AsrAttempts key={sessionId} sessionId={sessionId}/>}<section className="perfSection"><div className="title"><h3>响应性能</h3><Button type="link" onClick={()=>query.refetch()}>刷新</Button></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取性能记录"/>:query.data&&<>
      <small>内部 Trace · 数据来源：Console PostgreSQL</small>
      <small>{query.data.model||'历史模式未记录'}{query.data.llm_model?' · 绑定模型 '+query.data.llm_model:''} · {query.data.ready_at?'已收到会话就绪事件':'未记录就绪事件'}</small>
      {!query.data.items.length?<Empty description={query.data.trace_enabled?'暂无已结束响应记录':'此历史连接未启用性能采集'}/>:query.data.items.map(r=><ResponseDetails key={r.id} row={r} model={query.data.model} sessionId={sessionId} mcpEnabled={query.data.mcp_trace_enabled}/>)}
      <Pagination simple current={page} total={query.data.total} pageSize={10} hideOnSinglePage showSizeChanger={false} onChange={setPage}/>
      <small>仅保存实际观测的数值与不可逆关联标识。不含对话正文、音频、凭证或工具参数。浏览器首播为客户端上报，缺失表示未测得或未上报。</small>
      {query.data.mcp_trace_enabled&&<McpTraces key={sessionId} sessionId={sessionId}/>}
    </>}
  </section></>
}
