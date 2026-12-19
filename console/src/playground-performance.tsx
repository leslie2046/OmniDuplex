import { useState } from 'react'
import { BrowserPlaybackDetails, ms, responseStages, type ResponseTrace } from './performance'
import { Button, Icon, Notice, Select, Tag } from './ui'

const finite=(v:unknown):v is number=>typeof v==='number'&&Number.isFinite(v)&&v>=0
export const traceStatus:Record<string,string>={completed:'已完成',cancelled:'已打断',failed:'失败',incomplete:'未完整记录'}
type WaterfallRow={id:string;label:string;start:number|null;first:number|null;end:number|null;complete?:boolean;point?:boolean}

function Timeline({label,rows,firstOnly}:{label:string;rows:WaterfallRow[];firstOnly:boolean}) {
  if(!rows.length)return <small>没有可显示的观测数据。</small>
  const observed=rows.flatMap(row=>[row.start,row.first,row.end]).filter(finite)
  const first=rows.map(row=>row.first).filter(finite)
  if(!observed.length)return <small>没有可显示的时间边界。</small>
  const horizon=Math.max(1,...(firstOnly&&first.length?first:observed))
  const ticks=[0,1,2,3,4].map(n=>Math.round(n*horizon/4))
  const x=(v:number)=>Math.min(100,v*100/horizon)
  const mark=(v:number)=>v>=horizon?99.5:Math.max(.5,x(v))
  const points=rows.every(r=>r.point)
  return <figure className="turnTiming" aria-label={label}>
    <figcaption>{label}</figcaption>
    <div className="turnTimingRow turnTimingHead"><span>{points?'事件':'阶段'}</span><div className="turnTimingTicks">{ticks.map((n,i)=><small key={i}>{n}</small>)}</div><span>{points?'事件点':'首输出'}</span><span>耗时</span></div>
    {rows.map(r=>{
      const {start,first,end}=r
      const edge=(start!=null&&end!=null&&end-start>=0)?end-start:null
      return <div className="turnTimingRow" key={r.id} data-stage={r.label}><span>{r.label}</span>
        <svg className="turnTimingTrack" viewBox="0 0 100 20" preserveAspectRatio="none" role="img"
          aria-label={r.label+(r.point?'，事件 '+ms(first):'，提交 '+ms(start)+'，首输出 '+ms(first)+'，结束或末次观测 '+ms(end))}>
          {[0,25,50,75,100].map(i=><path key={i} d={'M'+i+' 0 V20'} className="turnTimingGrid" vectorEffect="non-scaling-stroke"/>)}
          {start!==null&&start<horizon&&end!==null&&<rect x={x(start)} y="6" width={Math.max(0,x(end)-x(start))} height="8" rx="1" className={r.complete?'turnTimingBar':'turnTimingPartial'}/>}
          {start!==null&&start<horizon&&first!==null&&<rect x={x(start)} y="6" width={Math.max(0,x(first)-x(start))} height="8" rx="1" className="turnTimingWait"/>}
          {first!==null&&first<=horizon&&<path d={'M'+mark(first)+' 4 V16'} className="turnTimingFirst" vectorEffect="non-scaling-stroke"/>}
        </svg>
        <code>{ms(r.point?first:start!==null&&first!==null?first-start:null)}</code><code>{edge==null?'—':(r.complete?'':'≥ ')+ms(edge)}</code>
      </div>
    })}
    {firstOnly&&observed.some(v=>v>horizon)&&<small>首包视图截短较长阶段，数值仍显示已观测耗时。</small>}
  </figure>
}

const gatewayLabels={
  input_ms:'输入提交 / ASR 完成',endpoint_ms:'轮次结束事件',response_created_ms:'响应创建',
  first_text_ms:'首文本',first_audio_ms:'首音频包',response_end_ms:'响应观测结束'
} as const
function GatewayTiming({trace,firstOnly}:{trace:ResponseTrace;firstOnly:boolean}){
  const gateway=trace.trace_detail?.gateway
  const rows=(Object.keys(gatewayLabels) as (keyof typeof gatewayLabels)[]).flatMap(key=>{
    const value=gateway?.[key]
    return finite(value)?[{id:key,label:gatewayLabels[key],start:null,first:value,end:null,point:true}]:[]
  }).sort((a,b)=>a.first-b.first)
  const packet=rows.filter(r=>r.id==='first_text_ms'||r.id==='first_audio_ms')
  const cut=packet.length?Math.max(...packet.map(r=>r.first)):null
  const spans=[['TTFT',trace.ttft_ms],['TTFA',trace.ttfa_ms]].flatMap(([label,value])=>
    typeof label==='string'&&finite(value)?[{id:label,label,start:0,first:null,end:value,complete:true}]:[])
  return <section className="turnClock" aria-label="网关响应时间轴">
    <h4>网关响应时间轴</h4>
    <small>输入锚点：{trace.origin==='text'?'文字提交':trace.origin==='asr'?'ASR 完成':'未关联'}。网关与 Native 时钟不混算。</small>
    {spans.length>0&&<Timeline label="首包延迟 · 网关（ms）" rows={spans} firstOnly={false}/>}
    {rows.length?(firstOnly?<details className="turnGatewayDetails"><summary>网关事件明细</summary><Timeline label="网关独立时间轴" rows={cut!==null?rows.filter(r=>r.first<=cut):rows} firstOnly={false}/></details>:
      <Timeline label="网关独立时间轴" rows={rows} firstOnly={false}/>):<small>网关未上报事件时间轴。</small>}
    {trace.status==='cancelled'&&!packet.length&&<small>回复已打断，网关未观测到首包。</small>}
  </section>
}

function NativeTiming({trace,model,firstOnly}:{trace:ResponseTrace;model?:string;firstOnly:boolean}){
  const detail=trace.trace_detail
  const native=detail?.native_requests??[]
  return <section className="turnClock" aria-label="Native Stage 瀑布图">
    <h4>Native Stage 瀑布图</h4>
    <small>原生请求使用各自的时钟，不和网关对齐。浅色为等待首输出，竖线为首输出，实色为后续处理；≥ 为已观测下限。</small>
    {native.length?native.map((r,i)=><section className="turnNativeRequest" key={r.request_ref}>
      <small>原生请求 {i+1} · <code title={r.request_ref}>{r.request_ref.slice(0,12)}…</code></small>
      <Timeline label="Stage 瀑布图 · 原生请求零点（ms）" rows={responseStages(r.stages,model)} firstOnly={firstOnly}/>
    </section>):Object.keys(trace.stages).length?<><Timeline label="Stage 瀑布图 · 兼容响应汇总（ms）" rows={responseStages(trace.stages,model)} firstOnly={firstOnly}/><small>旧版响应汇总可能包含多个原生请求，不保证共用请求零点。</small></>:<small>本响应未上报 Stage 观测。</small>}
    {detail?.native_requests_truncated&&<Notice>该响应超过 8 个原生请求，仅保留前 8 个已关联请求的观测。</Notice>}
  </section>
}

function decoding(trace:ResponseTrace|undefined){
  // Do not derive counts from text or combine snapshots from multiple requests.
  const native=trace?.trace_detail?.native_requests??[]
  if(trace?.status!=='completed'||native.length!==1)return null
  const stages=Object.values(native[0].stages).filter(s=>!s.omni_llm_token_count_invalid&&
    finite(s.omni_observed_finish_ms)&&finite(s.omni_llm_decode_ms)&&s.omni_llm_decode_ms>0&&
    finite(s.omni_llm_output_tokens)&&s.omni_llm_output_tokens>1&&
    finite(s.omni_llm_tps)&&s.omni_llm_tps>0&&finite(s.omni_llm_tpot_ms)&&s.omni_llm_tpot_ms>0)
  if(stages.length!==1)return null
  const stage=stages[0]
  return {tps:Number(stage.omni_llm_tps).toFixed(2),tpot:Number(stage.omni_llm_tpot_ms).toFixed(2),decode:Number(stage.omni_llm_decode_ms)}
}

export function PlaygroundResponse({traces,model,showStatus,unassociated,onUnassociated}:{traces:ResponseTrace[];model?:string;showStatus:boolean;unassociated?:number;onUnassociated?:()=>void}) {
  const [view,setView]=useState<'first'|'full'>('first')
  const [shown,setShown]=useState<string>()
  const row=traces.find(r=>r.id===shown)??traces[0]
  const decode=decoding(row)
  const canToggle=Boolean(row&&(row.status!=='cancelled'||finite(row.ttft_ms)||finite(row.ttfa_ms)))
  const firstOnly=canToggle&&view==='first'
  const marks=[
    {label:'TTFT · 网关',value:finite(row?.ttft_ms)?Math.round(row.ttft_ms):'—',unit:'ms'},
    {label:'TTFA · 网关',value:finite(row?.ttfa_ms)?Math.round(row.ttfa_ms):'—',unit:'ms'},
    {label:'输入 Token',value:row?.input_tokens??'—',unit:''},
    {label:'输出 Token',value:row?.output_tokens??'—',unit:''}
  ]
  return <>
    {row&&(showStatus||traces.length>1)&&<div className="turnDrawerMeta">{showStatus&&<Tag>{traceStatus[row.status]||'未知'}</Tag>}
      {traces.length>1&&<Select virtual={false} aria-label="选择关联响应" getPopupContainer={(node:HTMLElement)=>node.closest<HTMLElement>('.pgDrawer')??document.body} value={row.id} onChange={setShown}
        options={traces.map((r,i)=>({value:r.id,label:'响应 '+(i+1)+' · '+(traceStatus[r.status]||'未知')}))}/>}
    </div>}
    <div className="turnMetricCards">{marks.map(({label,value,unit})=><div key={label}><small>{label}</small><div><strong>{value}</strong>{value!=='—'&&unit&&<> <small>{unit}</small></>}</div></div>)}</div>
    {decode&&<div className="turnDecode" aria-label="解码统计"><small>TPS {decode.tps} tokens/s</small><small>TPOT {decode.tpot} ms/token</small><small>解码耗时 {ms(decode.decode)}</small></div>}
    <div className="turnDrawerMeta"><h3>性能瀑布图 · ms</h3>{canToggle&&<div className="tools" role="group" aria-label="瀑布图视图">
      <Button aria-pressed={view==='first'} icon={<Icon name="Activity" size={16}/>} onClick={()=>setView('first')}>首包视图</Button>
      <Button aria-pressed={view==='full'} onClick={()=>setView('full')}>完整视图</Button>
    </div>}</div>
    {row?<>
      <GatewayTiming trace={row} firstOnly={firstOnly}/>
      <NativeTiming trace={row} model={model} firstOnly={firstOnly}/>
      <section className="turnClock" aria-label="浏览器首播 · 客户端">
        {finite(row.browser_packet_to_playback_ms)?<BrowserPlaybackDetails row={row}/>:<><h4>浏览器首播 · 客户端</h4><small>— 未测得或未上报。不与网关 TTFA 混算。</small></>}
      </section>
      <small>Token 来源：{row.token_source==='response_usage'?'原生 response.usage':row.token_source==='native_stage'?'原生 Stage 计数':'未上报'}</small>
    </>:<section className="turnClock" aria-label="本轮性能数据未关联">
      <Notice>本轮尚无已关联的性能观测；未上报不按 0 处理。{unassociated?'相同会话还有 '+unassociated+' 条未关联响应，不能自动算作本轮。':'当前未收到可关联到这轮输入的响应指标。'}</Notice>
      {Boolean(unassociated)&&onUnassociated&&<div><Button type="link" onClick={onUnassociated}>查看未关联响应</Button></div>}
    </section>}
  </>
}
