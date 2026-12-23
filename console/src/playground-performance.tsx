import {useLayoutEffect,useRef,useState,type KeyboardEvent} from 'react'
import {Button} from './ui'
import { responseStages, type ResponseTrace } from './performance'
import {axisTicks,clippedInterval,formatWaterfallTime,fullWindow,inWindow,observedEnd,position,segmentWindow,type TimeWindow} from './waterfall-viewport'
import type { InputTiming, PacketTiming } from './call'

const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0
const elapsed = (from: unknown, to: unknown) => finite(from) && finite(to) && to >= from ? to - from : null
type Row = {
  id: string
  label: string
  stageId?: string
  start: number | null
  end: number | null
  first?: number | null
  complete?: boolean
  estimate?: boolean
}
type Group = { id:string; label: string; rows: Row[] }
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
const duration = (row:Row,format=number) => row.start === null || row.end === null ? '—'
  : (row.estimate?'≈':row.complete===false?'≥':'')+format(row.end-row.start)

export function LatencySummary({input,packet,typed}:Timing){
  return <span className="pgLatency">{latencyRows({input,packet,typed}).map(row=>
    <span key={row.id}>{row.label} {duration(row)}{row.end!==null?' ms':''}</span>)}</span>
}

type View='all'|'first'|'focus'
const axisTime=(value:number)=>formatWaterfallTime(value,true)

function Timeline({groups,firstPacket}:{groups:Group[];firstPacket:number|null}){
  const viewport=useRef<HTMLDivElement>(null)
  const axis=useRef<HTMLDivElement>(null)
  const [width,setWidth]=useState(0)
  const [mode,setMode]=useState<View>('all')
  const [selection,setSelection]=useState<string>()
  const [focused,setFocused]=useState<TimeWindow>()
  useLayoutEffect(()=>{
    const track=axis.current
    if(!track)return
    const measure=()=>setWidth(track.getBoundingClientRect().width)
    measure()
    const observer=typeof ResizeObserver==='undefined'?undefined:new ResizeObserver(measure)
    observer?.observe(track)
    return ()=>observer?.disconnect()
  },[])
  const items=groups.flatMap(group=>group.rows.map(row=>({row,key:group.id+':'+row.id})))
  const selected=items.find(item=>item.key===selection)??items.find(item=>item.row.stageId==='1')??
    items.find(item=>item.row.start!==null)??items[0]
  const row=selected?.row
  const end=observedEnd(items.map(item=>item.row))
  const completeWindow=fullWindow(end)
  const view=mode==='focus'&&focused?focused:mode==='first'&&firstPacket!==null?fullWindow(firstPacket):completeWindow
  const focusWindow=row?segmentWindow(row,end):null
  const ticks=axisTicks(view,width,end!==null)
  const description=mode==='focus'?'局部放大':mode==='first'?'截至最后一个已观测首包':'完整过程'
  const step=(event:KeyboardEvent<HTMLButtonElement>)=>{
    if(event.key!=='ArrowDown'&&event.key!=='ArrowUp')return
    const buttons=Array.from(viewport.current?.querySelectorAll<HTMLButtonElement>('button[data-timing-row]')??[])
    const index=buttons.indexOf(event.currentTarget)
    if(index<0)return
    event.preventDefault()
    buttons[Math.min(buttons.length-1,Math.max(0,index+(event.key==='ArrowDown'?1:-1)))]?.focus()
  }
  return <>
    <div className="turnTimingControls" role="group" aria-label="瀑布图时间视图">
      <Button size="small" aria-pressed={mode==='all'} onClick={()=>setMode('all')}>完整过程</Button>
      <Button size="small" aria-pressed={mode==='first'} disabled={firstPacket===null} onClick={()=>setMode('first')}>只看首包</Button>
    </div>
    <small className="turnTimingWindow" aria-live="polite">{end===null?'暂无可绘制的时间':description+' · '+axisTime(view.from)+' 至 '+axisTime(view.to)}
      {end!==null&&mode!=='all'?' · 右侧保留完整耗时':''}</small>
    <div className="turnTiming" ref={viewport}>
      <div className="turnTimingRow turnTimingHead"><span>指标</span><div className="turnTimingTicks" ref={axis} aria-hidden="true">
        <svg width="100%" height="16" aria-hidden="true">
          {ticks.map((tick,i)=><text key={tick} x={position(tick,view)+'%'} y="12"
            textAnchor={i===0?'start':i===ticks.length-1?'end':'middle'}>{axisTime(tick)}</text>)}
        </svg>
      </div><span>首输出</span><span>耗时</span></div>
      {groups.map(group=><div className="turnClock" key={group.id}>
        <h4>{group.label}</h4>
        {group.rows.map(row=>{
          const {start,first,end}=row
          const key=group.id+':'+row.id
          const waiting=finite(first)?clippedInterval(start,first,view):null
          const running=clippedInterval(finite(first)?first:start,end,view)
          const firstOutput=formatWaterfallTime(elapsed(start,first))
          const total=duration(row,formatWaterfallTime)
          return <button type="button" className="turnTimingRow turnTimingItem" key={key} data-timing-row
            data-stage={row.label} data-stage-id={row.stageId} aria-pressed={key===selected?.key}
            onFocus={()=>setSelection(key)} onClick={()=>setSelection(key)} onKeyDown={step}>
            <span title={row.stageId===undefined?undefined:'Stage '+row.stageId}>{row.label}</span>
            <svg className="turnTimingTrack" viewBox="0 0 100 20" preserveAspectRatio="none" aria-hidden="true">
              {ticks.map(tick=><path key={tick} d={'M'+position(tick,view)+' 0 V20'} className="turnTimingGrid" vectorEffect="non-scaling-stroke"/>)}
              {running&&<rect {...running} y="6" height="8" rx="1" className={row.complete===false?'turnTimingBar turnTimingPartial':'turnTimingBar'}/>}
              {waiting&&<rect {...waiting} y="6" height="8" rx="1" className="turnTimingBar turnTimingWait"/>}
              {finite(first)&&inWindow(first,view)&&<path d={'M'+position(first,view)+' 4 V16'} className="turnTimingFirst" vectorEffect="non-scaling-stroke"/>}
            </svg>
            <code title={firstOutput==='—'?undefined:firstOutput}>{firstOutput}</code><code title={total==='—'?undefined:total}>{total}</code>
          </button>
        })}
      </div>)}
    </div>
    {row&&<section className="turnTimingReading" aria-label="选中阶段的精确时间">
      <div className="turnTimingReadingHead"><b>{row.label}</b>
        <Button size="small" disabled={!focusWindow} onClick={()=>{if(focusWindow){setFocused(focusWindow);setMode('focus')}}}>放大此段</Button></div>
      {row.start!==null&&row.end!==null&&(row.end<view.from||row.start>view.to)&&<small>此段在当前窗口外，原始读数仍保留。</small>}
      <dl><div><dt>开始</dt><dd>{formatWaterfallTime(row.start)}</dd></div>
        <div><dt>首输出时刻</dt><dd>{formatWaterfallTime(row.first)}</dd></div>
        <div><dt>完成／末次观测</dt><dd>{formatWaterfallTime(row.end)}</dd></div>
        <div><dt>全部耗时</dt><dd>{duration(row,formatWaterfallTime)}</dd></div></dl>
    </section>}
  </>
}

export function PlaygroundResponse({traces,model,input,packet,typed}:Timing&{traces:ResponseTrace[];model?:string}){
  const latency=latencyRows({input,packet,typed})
  const anchor=elapsed(input?.speechEndAt,input?.startedAt)
  const endpoint=elapsed(input?.speechEndAt,input?.endpointAt)
  const requests=traces.flatMap(trace=>{
    const detail=trace.trace_detail
    return detail?.native_requests?.length
      ? detail.native_requests.map(r=>({key:r.request_ref,rows:responseStages(r.stages,model),native:true}))
      : Object.keys(trace.stages).length?[{key:trace.id,rows:responseStages(trace.stages,model),native:false}]:[]
  })
  const asr=requests.length===1&&requests[0].native?requests[0].rows.find(row=>row.asr):undefined
  const shift=!typed&&anchor!==null&&asr?.complete&&asr.end!==null&&anchor>=asr.end?anchor-asr.end:null
  const move=(value:number|null)=>value===null?null:value+(shift??0)
  const groups:Group[]=[
    ...(endpoint===null?[]:[{id:'client-endpoint',label:'轮次检测 · 客户端',rows:[{id:'endpoint',label:'轮次检测等待',start:0,end:endpoint,estimate:true}]}]),
    ...requests.map((request,index)=>({
      id:'native-'+request.key,
      label:'模型 Stage'+(requests.length>1?' · 请求 '+(index+1):'')+
        (shift!==null?' · ASR 锚点对齐（估算）':request.native?' · 原生请求独立零点':' · 兼容响应汇总'),
      rows:request.rows.map(row=>({...row,start:move(row.start),first:move(row.first),end:move(row.end)})),
    })),
    {id:'client-latency',label:'首包延迟 · '+(typed?'文字提交':anchor===null?'ASR 完成事件':'发声结束（估算）'),rows:latency},
  ]
  const firstPacket=latency.reduce<number|null>((latest,row)=>row.end===null?latest:Math.max(latest??0,row.end),null)
  return <section className="turnWaterfall">
    <div className="turnDrawerMeta"><h3>性能瀑布图</h3></div>
    <small>{shift!==null?'统一零点 · 发声结束（客户端估算） · ASR 完成事件对齐（含网络误差）':'统一时间刻度 · 服务端与客户端各用独立零点'}</small>
    <Timeline groups={groups} firstPacket={firstPacket}/>
    <small>横轴按实际时间线性缩放。浅色为等待首输出，实色为后续处理，竖线为首输出。≈ 为估算，≥ 为已观测下限。语音 TTFT / TTFA 从 ASR 完成起算，E2E 从估算发声结束起算。文字从提交起算。缺失值显示为 —。</small>
  </section>
}
