import { useState } from 'react'
import { responseStages, type ResponseTrace } from './performance'
import { Button } from './ui'
import type { InputTiming, PacketTiming } from './call'

const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0
const elapsed = (from: unknown, to: unknown) => finite(from) && finite(to) && to >= from ? to - from : null
type Row = {
  id: string
  label: string
  start: number | null
  end: number | null
  first?: number | null
  complete?: boolean
  estimate?: boolean
}
type Group = { label: string; rows: Row[] }
type Timing = {input?: InputTiming; packet?: PacketTiming; typed: boolean}

function latencyRows({input,packet,typed}:Timing) {
  const speech = typed ? input?.startedAt : input?.speechEndAt
  const origin = speech ?? input?.startedAt
  const add = (name:string,start:number|undefined,end:number|undefined,estimate=false):Row => {
    const valid = elapsed(start,end) !== null && elapsed(origin,start) !== null
    return {id:name,label:name,start:valid ? elapsed(origin,start) : null,end:valid ? elapsed(origin,end) : null,estimate}
  }
  return [
    add('TTFT',input?.startedAt,packet?.textAt),
    add('TTFA',input?.startedAt,packet?.audioAt),
    add('E2E-TTFT',speech,packet?.textAt,!typed),
    add('E2E-TTFA',speech,packet?.audioAt,!typed),
  ]
}

const number = (value:number|null) => value === null ? '—' : String(Math.round(value))
const duration = (row:Row) => row.start === null || row.end === null ? '—'
  : (row.estimate?'≈':row.complete===false?'≥':'')+number(row.end-row.start)

export function LatencySummary({input,packet,typed}:Timing){
  return <span className="pgLatency">{latencyRows({input,packet,typed}).map(row=>
    <span key={row.id}>{row.label} {duration(row)}{row.end!==null?' ms':''}</span>)}</span>
}

function Timeline({groups,scale}:{groups:Group[];scale:number}){
  const x=(value:number)=>Math.min(100,value*100/scale)
  const ticks=[0,1,2,3,4].map(n=>Math.round(n*scale/4))
  return <div className="turnTiming">
    <div className="turnTimingRow turnTimingHead"><span>指标（ms）</span><div className="turnTimingTicks">
      {ticks.map(tick=><small key={tick}>{tick}</small>)}
    </div><span>首输出</span><span>耗时</span></div>
    {groups.map(group=><div className="turnClock" key={group.label}>
      <h4>{group.label}</h4>
      {group.rows.map(row=>{
        const {start,first,end}=row
        const visible=start!==null&&end!==null&&start<scale
        const waiting=first!=null&&visible
        return <div className="turnTimingRow" key={row.id} data-stage={row.label}><span>{row.label}</span>
          <svg className="turnTimingTrack" viewBox="0 0 100 20" preserveAspectRatio="none" aria-hidden="true">
            {[0,25,50,75,100].map(tick=><path key={tick} d={'M'+tick+' 0 V20'} className="turnTimingGrid" vectorEffect="non-scaling-stroke"/>)}
            {visible&&(!waiting||first<end)&&<rect x={x(waiting?first:start)} y="6" width={Math.max(0,x(end)-x(waiting?first:start))} height="8" rx="1" className={row.complete===false?'turnTimingBar turnTimingPartial':'turnTimingBar'}/>}
            {waiting&&<rect x={x(start)} y="6" width={Math.max(0,x(first)-x(start))} height="8" rx="1" className="turnTimingBar turnTimingWait"/>}
            {waiting&&first<=scale&&<path d={'M'+x(first)+' 4 V16'} className="turnTimingFirst" vectorEffect="non-scaling-stroke"/>}
          </svg>
          <code>{number(elapsed(start,first))}</code><code>{duration(row)}</code>
        </div>
      })}
    </div>)}
  </div>
}

export function PlaygroundResponse({traces,model,input,packet,typed}:Timing&{traces:ResponseTrace[];model?:string}){
  const [full,setFull]=useState(false)
  const latency=latencyRows({input,packet,typed})
  const anchor=elapsed(input?.speechEndAt,input?.startedAt)
  const endpoint=elapsed(input?.speechEndAt,input?.endpointAt)
  const requests=traces.flatMap(trace=>{
    const detail=trace.trace_detail
    return detail?.native_requests?.length
      ? detail.native_requests.map(r=>({key:r.request_ref,rows:responseStages(r.stages,model),native:true}))
      : Object.keys(trace.stages).length?[{key:trace.id,rows:responseStages(trace.stages,model),native:false}]:[]
  })
  const asr=requests.length===1&&requests[0].native?requests[0].rows.find(row=>row.label==='ASR'||row.label==='API ASR'):undefined
  const shift=!typed&&anchor!==null&&asr?.complete&&asr.end!==null&&anchor>=asr.end?anchor-asr.end:null
  const move=(value:number|null)=>value===null?null:value+(shift??0)
  const groups:Group[]=[
    ...(endpoint===null?[]:[{label:'轮次检测 · 客户端',rows:[{id:'endpoint',label:'轮次检测等待',start:0,end:endpoint,estimate:true}]}]),
    ...requests.map((request,index)=>({
      label:'模型 Stage'+(requests.length>1?' · 请求 '+(index+1):'')+
        (shift!==null?' · ASR 锚点对齐（估算）':request.native?' · 原生请求独立零点':' · 兼容响应汇总'),
      rows:request.rows.map(row=>({...row,start:move(row.start),first:move(row.first),end:move(row.end)})),
    })),
    {label:'首包延迟 · '+(typed?'文字提交':anchor===null?'ASR 完成事件':'发声结束（估算）'),rows:latency},
  ]
  const scaleFor=(values:number[])=>{
    const target=Math.max(1,...values)/4, base=10**Math.floor(Math.log10(Math.max(1,target)))
    return ([1,2,2.5,5,10].find(step=>step*base>=target)??10)*base*4
  }
  const fullScale=scaleFor(groups.flatMap(group=>group.rows.flatMap(row=>[row.start,row.first,row.end]).filter(finite)))
  const shortScale=Math.max(2000,Math.ceil(Math.max(0,...latency.map(row=>row.end??0))/500)*500)
  const scale=full?fullScale:Math.min(shortScale,fullScale)
  return <section className="turnWaterfall">
    <div className="turnDrawerMeta"><h3>性能瀑布图</h3><Button onClick={()=>setFull(!full)}>{full?'首包视图':'完整视图'}</Button></div>
    <small>{shift!==null?'统一零点 · 发声结束（估算） · ASR 完成事件对齐（含网络误差）':'统一毫秒刻度 · 服务端与客户端各用独立零点'}</small>
    <Timeline groups={groups} scale={scale}/>
    <small>{scale<fullScale?'首包视图截取时间窗口，右侧保留完整观测耗时。':''}浅色为等待首输出，实色为后续处理，竖线为首输出。≈ 为估算，≥ 为已观测下限。语音 TTFT / TTFA 从 ASR 完成起算，E2E 从估算发声结束起算。文字从提交起算。缺失值显示为 —。</small>
  </section>
}
