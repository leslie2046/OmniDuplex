import {StageIODetail,ToolIODetail} from './stage-io'
import {Fragment,useEffect,useLayoutEffect,useRef,useState,type KeyboardEvent} from 'react'
import {Button,Dialog,Icon} from './ui'
import { responseStages,TraceId } from './performance'
import {axisTicks,clippedInterval,formatWaterfallTime,fullWindow,inWindow,observedEnd,position,segmentWindow,type TimeWindow} from './waterfall-viewport'
import type {LiveTrace,Turn} from './playground-turns'
import type { InputTiming, PacketTiming, ToolRecord } from './call'

const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value) && value >= 0
const elapsed = (from: unknown, to: unknown) => finite(from) && finite(to) && to >= from ? to - from : null
type Row = {
  id: string
  label: string
  stageId?: string
  stageIO?: {sessionId?:string;requestRef?:string}
  start: number | null
  end: number | null
  first?: number | null
  complete?: boolean
  estimate?: boolean
  measured?: number | null
  firstDelay?: number | null
  estimatedPosition?: boolean
  tool?:string
  toolIO?:{sessionId?:string;requestRef:string;responseId?:string}
}
type Group = { id:string; label: string; rows: Row[] }
type Timing = {input?: InputTiming; packet?: PacketTiming; typed: boolean;gateway?:{ttft_ms:number|null;ttfa_ms:number|null}}
type LatencyMetric='TTFT'|'TTFA'|'E2E-TTFT'|'E2E-TTFA'
type LatencyRow=Row & {label:LatencyMetric}

function latencyRows({input,packet,typed,gateway}:Timing) {
  const speech = typed ? input?.startedAt : input?.speechEndAt
  const origin = speech ?? input?.startedAt
  const add = (name:LatencyMetric,start:number|undefined,end:number|undefined,estimate=false):LatencyRow => {
    const valid = elapsed(start,end) !== null && elapsed(origin,start) !== null
    return {id:name,label:name,start:valid ? elapsed(origin,start) : null,end:valid ? elapsed(origin,end) : null,estimate}
  }
  // Only translate the bar. The gateway duration is independent of the
  // browser's estimate of when the final transcript arrived.
  const anchor=typed?elapsed(speech,speech):elapsed(speech,input?.startedAt)
  const authoritative=(label:LatencyMetric,value:number|null|undefined):LatencyRow=>{
    const measured=finite(value)?value:null
    const start=measured===null?null:anchor
    return {id:label,label,measured,start,estimatedPosition:!typed,
      end:start!==null&&measured!==null?start+measured:null}
  }
  return [
    authoritative('TTFT',gateway?.ttft_ms),
    authoritative('TTFA',gateway?.ttfa_ms),
    add('E2E-TTFT',speech,packet?.textAt,!typed),
    add('E2E-TTFA',speech,packet?.audioAt,!typed),
  ]
}

const number = (value:number|null) => value === null ? '—' : String(Math.round(value))
const lengthOf=(row:Row)=>row.measured??elapsed(row.start,row.end)
function duration(row:Row,format:(value:number)=>string=number){
  const length=lengthOf(row)
  return length===null?'—':(row.estimate?'≈':row.complete===false?'≥':'')+format(length)
}

export function LatencySummary({input,packet,typed,gateway}:Timing){
  return <span className="pgLatency">{latencyRows({input,packet,typed,gateway}).map(row=>
    <span key={row.id}>{row.label} {duration(row)}{lengthOf(row)!==null?' ms':''}</span>)}</span>
}

type View='all'|'first'|'focus'
const axisTime=(value:number)=>formatWaterfallTime(value,true)

function latencyDefinition(metric:LatencyMetric,typed:boolean){
  const client=metric.startsWith('E2E-')
  const audio=metric.endsWith('TTFA')
  const name=(client?'端到端':'网关')+(audio?'首音延迟':'首字延迟')
  const start=client?(typed?'你提交文字':'你说完话'):(typed?'网关收到你提交的文字':'网关收到最终语音转写结果')
  const end=(client?'客户端':'')+'收到'+(audio?'首个有效的回复音频包':'第一段非空的文字回复')
  const estimate=client&&!typed?'“≈”表示客户端估算了停说时刻。':''
  const note=audio?'不含音频播放前的缓冲时间。':client?'':'空白字符和工具调用参数不计入首字。'
  return {name,meaning:'从'+start+'，到'+end+'的时间。',detail:estimate+note}
}

function LatencyStats({rows,typed}:{rows:LatencyRow[];typed:boolean}){
  const [metric,setMetric]=useState<LatencyMetric>()
  const help=metric&&latencyDefinition(metric,typed)
  // Until the dialog's opening animation ends, Escape can still reach
  // its trigger. Keep the surrounding performance drawer open.
  function onTriggerKey(event:KeyboardEvent<HTMLButtonElement>){
    if(metric&&event.key==='Escape'){
      event.stopPropagation()
      setMetric(undefined)
    }
  }
  return <>
    <dl className="turnStats">{rows.map(row=><div key={row.id}>
      <dt>{row.label}<Button type="text" shape="circle" aria-label={row.label+' 指标释义'} aria-haspopup="dialog"
        icon={<Icon name="CircleAlert" size={16}/>} onKeyDown={onTriggerKey} onClick={()=>setMetric(row.label)}/></dt>
      <dd>{duration(row,axisTime)}</dd>
    </div>)}</dl>
    <Dialog open={!!help} footer={null} closable={{'aria-label':'关闭释义'}} onCancel={()=>setMetric(undefined)}
      title={<span className="turnMetricTitle">{metric}<span> · </span><span>{help?.name}</span></span>}>
      {help&&<div className="turnMetricHelp">
        <p>{help.meaning}</p>
        {help.detail&&<small>{help.detail}</small>}
      </div>}
    </Dialog>
  </>
}

function Timeline({groups,firstPacket,zero}:{groups:Group[];firstPacket:number|null;zero:string}){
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
  const selected=items.find(item=>item.key===selection)
  const row=selected?.row
  const end=observedEnd(items.map(item=>item.row))
  const completeWindow=fullWindow(end)
  const view=mode==='focus'&&focused?focused:mode==='first'&&firstPacket!==null?fullWindow(firstPacket):completeWindow
  const time=(v:number|null|undefined)=>v!=null&&v<0?'≈−'+formatWaterfallTime(-v):
    (row?.estimatedPosition&&finite(v)&&v>0?'≈':'')+formatWaterfallTime(v)
  const focusWindow=row?segmentWindow(row,end):null
  const ticks=axisTicks(view,width,end!==null)
  const description=mode==='focus'?'局部放大':mode==='first'?'截至最后一个已观测首包':'完整过程'
  const step=(event:KeyboardEvent<HTMLButtonElement>)=>{
    if(event.key!=='ArrowDown'&&event.key!=='ArrowUp')return
    const buttons=Array.from(viewport.current?.querySelectorAll<HTMLButtonElement>('button[data-timing-row]')??[])
    const index=buttons.indexOf(event.currentTarget)
    if(index<0)return
    event.preventDefault()
    const next=Math.min(buttons.length-1,Math.max(0,index+(event.key==='ArrowDown'?1:-1)))
    setSelection(items[next]?.key)
    buttons[next]?.focus()
  }
  return <>
    <div className="turnTimingControls" role="group" aria-label="瀑布图时间视图">
      <Button size="small" aria-pressed={mode==='all'} onClick={()=>setMode('all')}>完整过程</Button>
      <Button size="small" aria-pressed={mode==='first'} disabled={firstPacket===null} onClick={()=>setMode('first')}>只看首包</Button>
    </div>
    <small className="turnTimingWindow" aria-live="polite">{zero} · {end===null?'暂无可绘制的时间':description+' · '+axisTime(view.from)+' 至 '+axisTime(view.to)}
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
          const waiting=finite(first)&&start!==null?clippedInterval(Math.max(0,start),first,view):null
          const running=start===null?null:clippedInterval(Math.max(0,first??start),end,view)
          const firstOutput=formatWaterfallTime(row.firstDelay??elapsed(start,first))
          const total=duration(row,formatWaterfallTime)
          return <Fragment key={key}><button type="button" className="turnTimingRow turnTimingItem" data-tool={row.tool} data-timing-row
            data-stage={row.label} data-stage-id={row.stageId} aria-expanded={key===selection}
            onClick={()=>setSelection(current=>current===key?undefined:key)} onKeyDown={step}>
            <span title={row.stageId===undefined?undefined:'Stage '+row.stageId}><Icon name={key===selection?'ChevronDown':'ChevronRight'} size={16}/>{row.label}
              {row.tool&&(row.tool==='completed'?<Icon name="Check" size={16}/>:<small>{row.tool==='running'?'执行中':row.tool==='cancelled'?'已打断':'失败'}</small>)}</span>
            <svg className="turnTimingTrack" viewBox="0 0 100 20" preserveAspectRatio="none" aria-hidden="true">
              {ticks.map(tick=><path key={tick} d={'M'+position(tick,view)+' 0 V20'} className="turnTimingGrid" vectorEffect="non-scaling-stroke"/>)}
              {running&&<rect {...running} y="6" height="8" rx="1" className={row.complete===false?'turnTimingBar turnTimingPartial':'turnTimingBar'}/>}
              {waiting&&<rect {...waiting} y="6" height="8" rx="1" className="turnTimingBar turnTimingWait"/>}
              {finite(first)&&inWindow(first,view)&&<path d={'M'+position(first,view)+' 4 V16'} className="turnTimingFirst" vectorEffect="non-scaling-stroke"/>}
            </svg>
            <code title={firstOutput==='—'?undefined:firstOutput}>{firstOutput}</code><code title={total==='—'?undefined:total}>{total}</code>
          </button>
          {key===selection&&<section className="turnTimingReading" aria-label="选中阶段的精确时间">
            <div className="turnTimingReadingHead"><b>{row.label==='响应判定（RJ）'?'Response Judge':row.label}</b>
              <Button size="small" disabled={!focusWindow} onClick={()=>{if(focusWindow){setFocused(focusWindow);setMode('focus')}}}>放大此段</Button></div>
            {row.start!==null&&row.end!==null&&(row.end<view.from||row.start>view.to)&&<small>此段在当前窗口外，原始读数仍保留。</small>}
            <dl><div><dt>开始</dt><dd>{time(row.start)}</dd></div>
              <div><dt>首输出时刻</dt><dd>{time(row.first)}</dd></div>
              <div><dt>完成／末次观测</dt><dd>{time(row.end)}</dd></div>
              <div><dt>全部耗时</dt><dd>{duration(row,formatWaterfallTime)}</dd></div></dl>
            {row.stageIO?.requestRef&&<TraceId label="原生请求 ID" value={row.stageIO.requestRef} kind="native" peers={items.flatMap(item=>item.row.stageIO?.requestRef?[item.row.stageIO.requestRef]:[])}/>}
            {row.toolIO&&<>
              <TraceId label="请求 ID" value={row.toolIO.requestRef} kind="req" peers={items.flatMap(item=>item.row.toolIO?[item.row.toolIO.requestRef]:[])}/>
              {row.toolIO.responseId&&<TraceId label="关联响应 ID" value={row.toolIO.responseId} kind="res"/>}
              <ToolIODetail sessionId={row.toolIO.sessionId} requestRef={row.toolIO.requestRef} status={row.tool}/>
            </>}
            {row.stageId!==undefined&&<StageIODetail key={group.id+':'+row.id} stageId={row.stageId} {...row.stageIO}/>}
          </section>}
          </Fragment>
        })}
      </div>)}
    </div>
  </>
}

type DetailTiming=Timing&{traces:LiveTrace[];model?:string;turn?:Turn;tools?:ToolRecord[]}

function toolGroup(batch:ToolRecord[],index:number,origin:number|undefined,now:number,sessionId?:string):Group {
  const rows=batch.map(t=>{
    const offset=elapsed(origin,t.startedAt)
    const observed=elapsed(t.startedAt,t.endedAt??(t.status==='running'?now:undefined))
    const length=finite(t.elapsed_ms)?t.elapsed_ms:observed
    const start=offset
    return {id:t.call_id,label:t.name,tool:t.status,measured:length,start,end:start!==null&&length!==null?start+length:null,
      complete:t.status!=='running'&&t.status!=='cancelled',toolIO:{sessionId,requestRef:t.request_id,responseId:t.responseId}}
  })
  const independent=batch.some(t=>elapsed(origin,t.startedAt)===null)
  const starts=rows.map(r=>r.start).filter(finite), ends=rows.map(r=>r.end).filter(finite)
  const parallel=rows.some((r,i)=>rows.slice(0,i).some(p=>r.start!==null&&p.end!==null&&r.start<p.end))
  const summary=!independent&&parallel&&ends.length===rows.length
    ?' · 并行 · 共 '+number(Math.max(...ends)-Math.min(...starts))+' ms':''
  return {id:'tools:'+batch[0].call_id,label:'工具 · 第 '+index+' 批'+(independent?' · 时间未对齐':summary),rows}
}

// Keep native durations even when the request cannot be placed on this turn.
// A stage can begin before the estimated speech end. Clip only its drawing.
function placeStages(rows:ReturnType<typeof responseStages>,shift:number|null,stageIO:Row['stageIO'],typed:boolean):Row[]{
  const move=(value:number|null)=>value===null||shift===null?null:value+shift
  return rows.map(r=>({...r,stageIO,
    label:typed&&r.label==='响应判定（Judge）'?'响应判定（RJ）':r.label,
    measured:elapsed(r.start,r.end),firstDelay:elapsed(r.start,r.first),estimatedPosition:true,
    start:move(r.start),first:move(r.first),end:move(r.end)}))
}

function timelineGroups({traces,input,typed,model,tools=[],turn}:DetailTiming,now:number){
  const origin=typed?input?.startedAt:input?.speechEndAt
  const anchor=elapsed(origin,input?.startedAt)
  const endpoint=elapsed(input?.speechEndAt,input?.endpointAt)
  const groups:Group[]=[]
  const batches=new Map<string,ToolRecord[]>()
  for(const tool of tools){
    const key=tool.responseId??tool.call_id
    const batch=batches.get(key)??[]
    batch.push(tool)
    batches.set(key,batch)
  }
  let requestIndex=0,batchIndex=0
  const addBatch=(id:string)=>{
    const batch=batches.get(id)
    if(!batch)return
    const matches=traces.filter(trace=>trace.responseId===id&&typeof trace.session_id==='string')
    const sessions=new Set(matches.map(trace=>trace.session_id))
    const sessionId=sessions.size===1&&typeof matches[0].session_id==='string'?matches[0].session_id:undefined
    groups.push(toolGroup(batch,++batchIndex,origin,now,sessionId))
    batches.delete(id)
  }
  const inputRows:Row[]=endpoint===null?[]:[{id:'endpoint',label:'轮次检测等待',start:0,end:endpoint,estimate:true}]
  let unplaced=false
  // Each response has its own gateway zero. Subtract its own input time before
  // adding the browser ASR offset. Never sum model or parallel tool durations.
  const offset=(trace:LiveTrace)=>{
    const g=trace.trace_detail?.gateway
    return g&&finite(g.input_ms)&&finite(g.response_created_ms)?g.response_created_ms-g.input_ms:null
  }
  const sorted=[...traces].sort((a,b)=>(offset(a)??Infinity)-(offset(b)??Infinity))
  for(const trace of sorted){
    const native=trace.trace_detail?.native_requests
    const requests=native?.length?native:Object.keys(trace.stages).length?
      [{request_ref:trace.id,stages:trace.stages,preflight_offset_ms:null}]:[]
    const generation=requests.filter(r=>r.preflight_offset_ms==null)
    for(const req of requests){
      const rows=responseStages(req.stages,model)
      const asr=rows.find(r=>r.asr)
      const gateway=offset(trace)
      const preflight=req.preflight_offset_ms
      const probe=typeof preflight==='number'&&Number.isFinite(preflight)
      let shift:number|null=null
      if(anchor!==null&&native?.length){
        if(probe)shift=anchor+preflight
        else if(generation.length===1&&!trace.trace_detail?.native_requests_truncated){
          if(!typed&&asr?.complete&&asr.end!==null)shift=anchor-asr.end
          else if(!asr&&gateway!==null&&gateway>=0)shift=anchor+gateway
        }
      }
      const stageIO=native?.length?{sessionId:typeof trace.session_id==='string'?trace.session_id:undefined,requestRef:req.request_ref}:undefined
      const moved=placeStages(rows,shift,stageIO,typed&&probe)
      if(shift===null&&rows.length)unplaced=true
      requestIndex++
      const split=model==='cascade'&&(probe||(!typed&&asr&&requestIndex===1&&shift!==null))
      const body=split?moved.filter(r=>r.id!=='0'&&r.id!=='1'):moved
      if(split)inputRows.push(...moved.filter(r=>r.id==='0'||r.id==='1'))
      const calling=trace.responseId&&batches.has(trace.responseId)
      const name=tools.length||sorted.length>1||generation.length>1?'请求 '+requestIndex:'模型 Stage'
      const suffix=!native?.length?'兼容响应汇总':calling?'发起工具调用':'生成回答'
      if(body.length)groups.push({id:req.request_ref,label:name+' · '+suffix,rows:body})
    }
    if(trace.responseId)addBatch(trace.responseId)
  }
  if(input?.ignored&&!requestIndex){
    const rows=responseStages(input.ignored,model)
    const asr=rows.find(r=>r.asr)
    const offset=input.ignoredNative?.offset
    const shift=anchor===null?null:typed&&finite(offset)?anchor+offset:
      !typed&&asr?.complete&&asr.end!==null?anchor-asr.end:null
    if(shift===null&&rows.length)unplaced=true
    inputRows.push(...placeStages(rows,shift,input.ignoredNative,typed))
  }
  if(inputRows.length)groups.unshift({id:'input',label:typed?'文字输入':'语音输入',rows:inputRows})
  for(const id of batches.keys())addBatch(id)
  const status=!turn?'未关联':input?.ignored?'已忽略':turn.cancelled?'已打断':
    tools.some(t=>t.status==='cancelled')?'已打断':tools.some(t=>t.status==='running')?'等待工具':
    !turn.messages.length&&tools.length?'等待续答':turn.messages.length&&!traces.length?'等待性能上报':'已完成'
  return {groups,requestIndex,unplaced,status}
}

export function PlaygroundResponse(props:DetailTiming){
  const {input,typed,turn,tools=[]}=props
  const [now,setNow]=useState(performance.now())
  const running=tools.some(t=>t.status==='running')
  useEffect(()=>{
    if(!running)return
    const timer=window.setInterval(()=>setNow(performance.now()),250)
    return ()=>window.clearInterval(timer)
  },[running])
  const {groups,requestIndex,unplaced,status}=timelineGroups(props,now)
  const latency=latencyRows(props)
  const firstPacket=latency.reduce<number|null>((latest,row)=>row.end===null?latest:Math.max(latest??0,row.end),null)
  const zero=typed?'0 ms = 文字提交':finite(input?.speechEndAt)?'0 ms = 客户端估算的停说时刻':'缺少停说时刻'
  const gatewayStart=typed?'从文字提交起算':finite(input?.startedAt)?'从 ASR 完成起算':'缺少 ASR 完成时间'
  if(!input?.ignored)groups.push({id:'client-latency',label:'首包延迟 · '+gatewayStart,rows:latency.slice(0,2)})
  if(!input?.ignored)groups.push({id:'client-e2e',label:typed?'E2E · 从文字提交起算':'E2E · 从停说起算',rows:latency.slice(2)})
  const explanation=status==='已忽略'?'响应判定已确认本次输入无需回应。此轮到此结束，未生成文字或音频。':
    status==='已打断'?'已保留打断前的观测。后续输入单独计时。':
    status==='未关联'?'无法确认属于哪条输入，仅显示本次请求的观测。':
    status==='等待工具'?'工具仍在执行，续答和首包指标会更新在这一轮。':''
  return <>
    <div className="turnDrawerMeta"><small>{turn?<><Icon name={typed?'CodeXml':'Mic'} size={16}/> {typed?'文字输入':'语音输入'}
        {input?.ignored?' · 无输出':props.packet?.audioAt!==undefined?' · 语音及文字输出':turn.messages.length?' · 文字回复':''}</>:'输入未关联'}
      {requestIndex>0&&' · '+requestIndex+' 次模型请求'}{tools.length>0&&' · '+tools.length+' 次工具调用'}</small>
      <small className="turnStatus">{status}</small></div>
    {turn&&<b>{turn.input.text}</b>}
    {explanation&&<p className="turnNotice">{explanation}</p>}
    <section className="turnWaterfall">
      <div className="turnDrawerMeta"><h3>性能瀑布图</h3>
        <small className="turnLegend"><i/>等待首输出 <i/>首输出 <i/>后续处理 {tools.length>0&&<><i/>工具</>}</small>
      </div>
      {latency.some(r=>lengthOf(r)!==null)&&<LatencyStats rows={latency} typed={typed}/>}
      <Timeline groups={groups} firstPacket={firstPacket} zero={zero}/>
      {(unplaced||latency.some(r=>r.measured!=null&&r.start===null))&&<small>无法对齐的阶段仅显示耗时。</small>}
    </section>
    {turn?.input.inputId&&<p className="turnInputId"><span>输入 ID</span><code>{turn.input.inputId}</code></p>}
  </>
}
