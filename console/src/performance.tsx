import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Empty, Notice, Pagination, Spin } from './ui'
import { formatTime, request } from './client'
import McpTraces from './mcp-traces'
import type { BrowserPlaybackMetrics } from './browser-playback'
import './performance.css'

type Stage=Record<string,number|boolean>
export type ResponseTrace=Partial<BrowserPlaybackMetrics>&{id:string;input_ref:string|null;origin:string|null;started_at:string;ended_at:string;status:string;
  ttft_ms:number|null;ttfa_ms:number|null;endpoint_to_audio_ms:number|null;input_tokens:number|null;output_tokens:number|null;token_source:string|null;stages:Record<string,Stage>}
type TracePage={model:string|null;llm_model?:string|null;trace_enabled:boolean;mcp_trace_enabled?:boolean;ready_at:string|null;total:number;items:ResponseTrace[]}
const status:Record<string,string>={completed:'已完成',cancelled:'已取消',failed:'失败',incomplete:'未完整记录'}
export const ms=(n:number|null|undefined)=>n==null?'—':Math.round(n)+' ms'
const valid=(v:unknown):v is number=>typeof v==='number'&&Number.isFinite(v)&&v>=0

function Waterfall({stages,model}:{stages:Record<string,Stage>;model?:string|null}){
  const rows=Object.entries(stages).sort(([a],[b])=>Number(a)-Number(b)).map(([id,s])=>{
    const label=model==='aura'?(['ASR','AURA · LLM','Talker','Code2Wav'][Number(id)]||'Stage '+id):
      id==='0'?'ASR':valid(s.omni_codec_recv_ms)?'Code2Wav':valid(s.omni_codec_first_ms)?'Talker':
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
  if(!rows.length)return <Empty description="本响应未上报 Stage 观测"/>
  const scale=Math.max(1,...rows.flatMap(r=>[r.start??0,r.first??0,r.end??0]))
  const x=(v:number)=>v/scale*360
  return <div className="perfStages">
    <figure className="perfWaterfall"><figcaption>Stage 瀑布图 · 原生请求零点（ms）</figcaption>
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
    <Notice>条形为已观测区间，竖线为首输出。未完成或无可靠边界不补齐。Stage 轴与网关接收时钟独立，不强行对齐。</Notice>
  </div>
}

export function BrowserPlaybackDetails({row}:{row:Partial<BrowserPlaybackMetrics>}){
  return <div className="perfSection"><h3>浏览器首播（客户端观测）</h3><dl>
    <dt>首音频包 → 首播</dt><dd>{ms(row.browser_packet_to_playback_ms)}</dd>
    <dt>ASR 完成事件 → 首播</dt><dd>{ms(row.browser_asr_to_playback_ms)}</dd>
    <dt>轮次结束事件 → 首播</dt><dd>{ms(row.browser_endpoint_to_playback_ms)}</dd>
  </dl><small>依据 Web Audio 输出设备时钟与本地单调时钟测得的首播估计，非扬声器回采。仅明确关联输入时显示 ASR / 轮次延迟；不与网关 TTFA 混算。</small></div>
}

export function ResponseDetails({row,model}:{row:ResponseTrace;model?:string|null}){
  return <details className="perfResponse"><summary><span>{formatTime(row.started_at)} · {status[row.status]||'未知'}</span><small>TTFT {ms(row.ttft_ms)} · TTFA {ms(row.ttfa_ms)}</small></summary>
    <dl><dt>响应关联 ID</dt><dd><code title={row.id}>{row.id.slice(0,12)}…</code></dd><dt>输入锚点</dt><dd>{row.origin==='text'?'文字提交':row.origin==='asr'?'ASR 完成':'未关联'}</dd>
      <dt>TTFT（网关）</dt><dd>{ms(row.ttft_ms)}</dd><dt>TTFA（网关）</dt><dd>{ms(row.ttfa_ms)}</dd>
      <dt>轮次结束事件 → 首音频</dt><dd>{ms(row.endpoint_to_audio_ms)}</dd>
      <dt>输入 / 输出 Token</dt><dd>{row.input_tokens??'—'} / {row.output_tokens??'—'}</dd>
      <dt>Token 来源</dt><dd>{row.token_source==='response_usage'?'原生 response.usage':row.token_source==='native_stage'?'原生 Stage 计数':'未上报'}</dd></dl>
    {row.browser_packet_to_playback_ms!=null&&<BrowserPlaybackDetails row={row}/>}
    <Waterfall stages={row.stages} model={model}/>
  </details>
}

export function SessionPerformance({sessionId}:{sessionId:string}){
  const [page,setPage]=useState(1)
  const query=useQuery({queryKey:['session-performance',sessionId,page],queryFn:()=>request<TracePage>('/api/me/sessions/'+sessionId+'/responses?page='+page),refetchInterval:15000})
  return <section className="perfSection"><div className="title"><h3>响应性能</h3><Button type="link" onClick={()=>query.refetch()}>刷新</Button></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取性能记录"/>:query.data&&<>
      <small>{query.data.model||'历史模式未记录'}{query.data.llm_model?' · 绑定模型 '+query.data.llm_model:''} · {query.data.ready_at?'已收到会话就绪事件':'未记录就绪事件'}</small>
      {!query.data.items.length?<Empty description={query.data.trace_enabled?'暂无已结束响应记录':'此历史连接未启用性能采集'}/>:query.data.items.map(r=><ResponseDetails key={r.id} row={r} model={query.data.model}/>)}
      <Pagination simple current={page} total={query.data.total} pageSize={10} hideOnSinglePage showSizeChanger={false} onChange={setPage}/>
      <small>仅保存实际观测的数值与不可逆关联标识。不含对话正文、音频、凭证或工具参数。浏览器首播为客户端上报，缺失表示未测得或未上报。</small>
      {query.data.mcp_trace_enabled&&<McpTraces key={sessionId} sessionId={sessionId}/>}
    </>}
  </section>
}
