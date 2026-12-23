import {useId, useLayoutEffect, useRef, type KeyboardEvent, type PointerEvent, type MouseEvent} from 'react'
import {consoleZone, zonedDate, zonedClock, type ConsoleTimeZone} from '../console-time'
import './hourly-chart.css'

export type HourlyPoint = {hour:string; value:number | null}
export type HourlyReading = {hour:string; pinned:boolean; announce:boolean}

const padding = {left:42,right:16,top:16,bottom:30}
const number = new Intl.NumberFormat('zh-CN')
const seriesOptions = {
  sessions:{label:'发起会话', color:'--od-chart-line', empty:'所选范围暂无发起会话'},
  completed:{label:'已完成', color:'--od-chart-line', empty:'所选范围暂无已完成会话'},
  turns:{label:'对话轮数', color:'--od-chart-bar', empty:'所选范围暂无对话轮次'},
}
export function HourlyChart({points,title,note,series,reading,onReadingChange,zone='UTC'}: {
  points:HourlyPoint[]; title:string; note?:string; series:keyof typeof seriesOptions
  reading:HourlyReading|null; onReadingChange:(reading:HourlyReading|null)=>void
  zone?:ConsoleTimeZone
}) {
  const canvasRef=useRef<HTMLCanvasElement>(null)
  const tipRef=useRef<HTMLDivElement>(null)
  const instructions=useId()
  const {label,color,empty}=seriesOptions[series]
  const available=points.some(point=>point.value!==null)
  const maximum=Math.max(0,...points.map(point=>point.value??0))
  const index=reading?points.findIndex(point=>point.hour===reading.hour):-1
  const selected=index<0?null:points[index]
  const fullHour=(hour:string)=>zonedDate(hour,zone).slice(5)+' '+zonedClock(hour,zone).slice(0,5)+' '+consoleZone(zone).label

  useLayoutEffect(()=>{
    const canvas=canvasRef.current
    if(!canvas||!maximum)return
    const draw=()=>{
      const width=canvas.clientWidth, height=canvas.clientHeight
      if(!width||!height)return
      const dpr=window.devicePixelRatio||1
      canvas.width=Math.round(width*dpr)
      canvas.height=Math.round(height*dpr)
      const ctx=canvas.getContext('2d')
      if(!ctx)return
      ctx.scale(dpr,dpr)
      const theme=getComputedStyle(canvas)
      const ink=theme.getPropertyValue(color).trim()
      const muted=theme.getPropertyValue('--od-muted').trim()
      const grid=theme.getPropertyValue('--od-line').trim()
      ctx.font=`${theme.getPropertyValue('--od-caption').trim()} ${theme.getPropertyValue('--od-font').trim()}`
      const {left,top}=padding
      const right=width-padding.right, bottom=height-padding.bottom
      const step=maximum<6?Math.max(1,Math.ceil(maximum/3)):Math.ceil(maximum/20)*5
      const ceiling=Math.ceil(maximum/step)*step
      const slot=(right-left)/points.length
      const x=(i:number)=>left+slot*(i+.5)
      const y=(value:number)=>bottom-(bottom-top)*value/ceiling
      ctx.strokeStyle=grid
      ctx.fillStyle=muted
      ctx.textAlign='right'
      for(let tick=0;tick<=ceiling;tick+=step){
        const ty=y(tick)
        ctx.beginPath();ctx.moveTo(left,ty);ctx.lineTo(right,ty);ctx.stroke()
        ctx.fillText(number.format(tick),left-7,ty+4,left-8)
      }
      const tickCount=width>460?5:3
      const ticks=new Set(Array.from({length:tickCount},(_,i)=>Math.round((points.length-1)*i/(tickCount-1))))
      for(const tick of ticks){
        ctx.textAlign=tick===0?'left':tick===points.length-1?'right':'center'
        const hour=points[tick].hour
        ctx.fillText(points.length>24?zonedDate(hour,zone).slice(5):zonedClock(hour,zone).slice(0,5),x(tick),bottom+19)
      }
      ctx.fillStyle=ink
      if(series==='turns'){
        const barWidth=Math.min(32,slot*.64)
        points.forEach(({value},i)=>{
          if(!value)return
          const h=bottom-y(value)
          ctx.beginPath()
          ctx.roundRect(x(i)-barWidth/2,y(value),barWidth,h,[2,2,0,0])
          ctx.fill()
        })
      }else{
        const shade=ctx.createLinearGradient(0,top,0,bottom)
        shade.addColorStop(0,ink)
        shade.addColorStop(1,theme.getPropertyValue('--od-chart-fade').trim())
        ctx.strokeStyle=ink
        ctx.lineWidth=2
        // Fill each contiguous run independently so missing hours remain gaps.
        let start=0
        points.forEach(({value},i)=>{
          if(value===null){start=i+1;return}
          const previous=points[i-1]?.value
          if(previous==null){
            ctx.beginPath()
            ctx.moveTo(x(i),y(value))
          }else{
            const mid=x(i)-slot/2
            ctx.bezierCurveTo(mid,y(previous),mid,y(value),x(i),y(value))
          }
          if(points[i+1]?.value!=null)return
          if(start===i){
            ctx.beginPath()
            ctx.arc(x(i),y(value),3,0,2*Math.PI)
            ctx.fill()
            return
          }
          ctx.stroke()
          ctx.lineTo(x(i),bottom)
          ctx.lineTo(x(start),bottom)
          ctx.save()
          ctx.fillStyle=shade
          ctx.globalAlpha=.53
          ctx.fill()
          ctx.restore()
        })
      }
      if(index>=0){
        ctx.lineWidth=1
        ctx.strokeStyle=ink
        ctx.setLineDash([3,4])
        ctx.beginPath()
        ctx.moveTo(x(index),top);ctx.lineTo(x(index),bottom);ctx.stroke()
        if(selected?.value!=null){
          ctx.setLineDash([])
          ctx.strokeStyle=theme.getPropertyValue('--od-surface').trim()
          ctx.beginPath()
          ctx.arc(x(index),y(selected.value),4,0,2*Math.PI)
          ctx.fill()
          ctx.stroke()
        }
      }
      const tip=tipRef.current
      if(tip&&index>=0){
        const pointX=x(index),tipWidth=tip.offsetWidth
        const preferred=pointX>width*.57?pointX-tipWidth-12:pointX+12
        tip.style.insetInlineStart=`${Math.max(4,Math.min(width-tipWidth-4,preferred))}px`
      }
    }
    draw()
    const resize=new ResizeObserver(draw)
    resize.observe(canvas)
    const theme=new MutationObserver(draw)
    theme.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']})
    return ()=>{resize.disconnect();theme.disconnect()}
  },[points,index,maximum,color,series,selected,zone,reading?.pinned])

  function pointAt(event:PointerEvent<HTMLCanvasElement>|MouseEvent<HTMLCanvasElement>){
    const bounds=event.currentTarget.getBoundingClientRect()
    const ratio=(event.clientX-bounds.left-padding.left)/Math.max(1,bounds.width-padding.left-padding.right)
    return points[Math.max(0,Math.min(points.length-1,Math.floor(ratio*points.length)))]
  }

  function selectPoint(point:HourlyPoint,pinned:boolean,announce:boolean){
    if(reading?.hour!==point.hour||reading.pinned!==pinned||reading.announce!==announce){
      onReadingChange({hour:point.hour,pinned,announce})
    }
  }

  function onKeyDown(event:KeyboardEvent<HTMLCanvasElement>){
    const current=index<0?points.length-1:index
    if(event.key==='Escape'){
      event.preventDefault()
      onReadingChange(null)
      return
    }
    if(event.key==='Enter'||event.key===' '){
      event.preventDefault()
      selectPoint(points[current],!reading?.pinned,true)
      return
    }
    const targets:Partial<Record<string,number>>={ArrowLeft:current-1,ArrowRight:current+1,Home:0,End:points.length-1}
    const next=targets[event.key]
    if(next===undefined)return
    event.preventDefault()
    selectPoint(points[Math.max(0,Math.min(points.length-1,next))],!!reading?.pinned,true)
  }

  return <section className="panel od-hourly-chart" data-series={series} aria-label={title}>
    <div className="title"><h2>{title}</h2><small>{note??consoleZone(zone).label}</small></div>
    {!maximum?<p className="od-hourly-empty" role="status">{available||!points.length?empty:'暂无可用的小时统计'}</p>:<div className="od-hourly-plot">
      <canvas ref={canvasRef} tabIndex={0} aria-label={series==='completed'?'每小时已完成会话数图表':`${title}图表`} aria-describedby={instructions}
        onPointerMove={event=>{if(event.pointerType==='mouse'&&!reading?.pinned)selectPoint(pointAt(event),false,false)}}
        onPointerLeave={()=>{if(reading&&!reading.pinned)onReadingChange(null)}}
        onFocus={()=>{if(!reading)selectPoint(points.at(-1)!,false,true)}}
        onBlur={()=>{if(reading&&!reading.pinned)onReadingChange(null)}}
        onClick={event=>{
          const point=pointAt(event)
          if(reading?.pinned&&point.hour===reading.hour)onReadingChange(null)
          else selectPoint(point,true,true)
        }} onKeyDown={onKeyDown}/>
      {selected&&<div ref={tipRef} className="od-hourly-tooltip" aria-hidden="true">
        <b>{fullHour(selected.hour)}</b><dl><dt>{label}</dt><dd>{selected.value===null?'—':number.format(selected.value)}</dd></dl>
        {reading?.pinned&&<small>已固定 · 再点取消</small>}
      </div>}
    </div>}
    <small className="od-hourly-legend">{label}</small>
    <span className="od-chart-sr" id={instructions}>使用左右方向键选择小时，回车固定选中，按 Esc 清除选中。</span>
    <span className="od-chart-sr" role="status">{reading?.announce&&selected?`${fullHour(selected.hour)}，${label} ${selected.value??'暂无数据'}`:''}</span>
  </section>
}
