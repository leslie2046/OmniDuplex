import {useId,useLayoutEffect,useMemo,useRef,type KeyboardEvent,type MouseEvent} from 'react'
import {consoleZone,zonedClock,zonedDate,type ConsoleTimeZone} from '../console-time'
import './hourly-chart.css'
import './history-trend.css'

export type TrendPoint={slot:number;x:number;time:number;values:readonly (number|null)[];observed?:boolean}
export type TrendReading={slot:number;pinned:boolean;announce:boolean}
export type TrendWindow={start:number;end:number}
const variants={
  line:'--od-chart-line',area:'--od-chart-line',bar:'--od-chart-bar',
  failure:'--od-danger',temperature:'--od-warning',
}
type Props={
  variant?:keyof typeof variants
  title:string;unit:string;labels:readonly string[];points:readonly TrendPoint[];range:TrendWindow;zone:ConsoleTimeZone;
  reading:TrendReading|null;onReadingChange:(reading:TrendReading|null)=>void;
  ceiling?:number;kind:'bucket'|'sample';note?:string;latestNote?:string;empty:string
}
const number=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:1})
const compact=new Intl.NumberFormat('zh-CN',{notation:'compact',maximumFractionDigits:1})
const pad={left:44,right:16,top:16,bottom:30}
const valueLabel=(value:number|null,unit:string)=>value==null?'—':number.format(value)+' '+unit
const usable=(v:number|null|undefined):v is number=>typeof v==='number'&&Number.isFinite(v)
const timestamp=(time:number,zone:ConsoleTimeZone)=>zonedDate(time,zone)+' '+zonedClock(time,zone)

export function HistoryTrend({title,unit,labels,points,range,zone,variant='line',reading,onReadingChange,ceiling,kind,note,latestNote,empty}:Props){
  const instructions=useId()
  const canvas=useRef<HTMLCanvasElement>(null)
  const tooltip=useRef<HTMLDivElement>(null)
  const stats=useMemo(()=>{
    const latest:({point:TrendPoint;value:number}|null)[]=labels.map(()=>null)
    let min=0,max=0
    for(const point of points)point.values.forEach((v,i)=>{if(usable(v)){latest[i]={point,value:v};min=Math.min(min,v);max=Math.max(max,v)}})
    const step=variant==='failure'?Math.max(.25,Math.ceil(max)/4):Math.max(.25,Math.ceil((max-min)/4))
    return {latest,min:Math.floor(min/step)*step,max:Math.max(ceiling??0,Math.ceil(max/step)*step,1),valid:latest.some(Boolean)}
  },[points,labels,ceiling,variant])
  const current=reading?points.findIndex(p=>p.slot===reading.slot):-1
  const point=current<0?null:points[current]
  const fullTime=(time:number)=>timestamp(time,zone)+' '+consoleZone(zone).label
  const xAt=(time:number,width:number)=>pad.left+Math.max(0,Math.min(1,(time-range.start)/Math.max(1,range.end-range.start)))*Math.max(1,width-pad.left-pad.right)
  // Pointer selection and the drawn chart use the exact same time-to-pixel transform.
  useLayoutEffect(()=>{
    const el=canvas.current
    if(!el)return
    const localX=(time:number,width:number)=>pad.left+Math.max(0,Math.min(1,(time-range.start)/Math.max(1,range.end-range.start)))*Math.max(1,width-pad.left-pad.right)
    const draw=()=>{
      const width=el.clientWidth,height=el.clientHeight
      if(!width||!height)return
      const ratio=window.devicePixelRatio||1
      el.width=Math.round(width*ratio);el.height=Math.round(height*ratio)
      const ctx=el.getContext('2d')
      if(!ctx)return
      ctx.scale(ratio,ratio)
      const style=getComputedStyle(el)
      const token=(name:string)=>style.getPropertyValue(name).trim()
      const colors=[token(variants[variant]),token('--od-violet')]
      const bottom=height-pad.bottom,right=width-pad.right
      const y=(v:number)=>bottom-(bottom-pad.top)*(v-stats.min)/(stats.max-stats.min)
      ctx.font=token('--od-caption')+' '+token('--od-font')
      ctx.fillStyle=token('--od-muted');ctx.strokeStyle=token('--od-line')
      ctx.textAlign='right';ctx.lineWidth=1
      for(let i=0;i<=4;i++){
        const v=stats.min+(stats.max-stats.min)*i/4,py=y(v)
        ctx.beginPath();ctx.moveTo(pad.left,py);ctx.lineTo(right,py);ctx.stroke()
        ctx.fillText(compact.format(v),pad.left-7,py+4,pad.left-8)
      }
      const ticks=width>460?5:3
      for(let i=0;i<ticks;i++){
        const fraction=i/(ticks-1),time=range.start+fraction*(range.end-range.start)
        ctx.textAlign=i===0?'left':i===ticks-1?'right':'center'
        const label=range.end-range.start>86400000?zonedDate(time,zone).slice(5):zonedClock(time,zone).slice(0,5)
        ctx.fillText(label,pad.left+fraction*(right-pad.left),bottom+19)
      }
      labels.forEach((_,i)=>{
        const ink=colors[i%colors.length]
        ctx.strokeStyle=ink
        ctx.fillStyle=ink
        if(variant==='bar'){
          const slot=(right-pad.left)/points.length
          for(const p of points){
            const v=p.values[i]
            if(!usable(v)||v<=0)continue
            const px=localX(p.x,width)
            // Keep partial first and last buckets inside the selected interval.
            const half=Math.min(slot*.34,px-pad.left,right-px)
            ctx.fillRect(px-half,y(v),2*half,bottom-y(v))
          }
          return
        }
        ctx.lineWidth=1.7
        ctx.setLineDash(i?[5,4]:[])
        const shade=ctx.createLinearGradient(0,pad.top,0,bottom)
        shade.addColorStop(0,ink)
        shade.addColorStop(1,token('--od-chart-fade'))
        let start=0
        points.forEach((p,j)=>{
          const v=p.values[i]
          if(!usable(v)){start=j+1;return}
          const px=localX(p.x,width)
          if(start===j){
            ctx.beginPath()
            ctx.moveTo(px,y(v))
          }else ctx.lineTo(px,y(v))
          if(usable(points[j+1]?.values[i]))return
          if(start===j){
            ctx.beginPath()
            ctx.arc(px,y(v),2.5,0,2*Math.PI)
            ctx.fill()
            return
          }
          ctx.stroke()
          // Close each sampled run separately. Missing readings must stay blank.
          if(variant==='area'){
            ctx.lineTo(px,bottom)
            ctx.lineTo(localX(points[start].x,width),bottom)
            ctx.save()
            ctx.fillStyle=shade
            ctx.globalAlpha=.42
            ctx.fill()
            ctx.restore()
          }
        })
      })
      if(point){
        const x=localX(point.x,width)
        ctx.lineWidth=1
        ctx.strokeStyle=token('--od-muted')
        ctx.setLineDash([3,4])
        ctx.beginPath();ctx.moveTo(x,pad.top);ctx.lineTo(x,bottom);ctx.stroke()
        ctx.setLineDash([])
        point.values.forEach((v,i)=>{
          if(!usable(v))return
          ctx.fillStyle=colors[i%colors.length]
          ctx.beginPath();ctx.arc(x,y(v),4,0,2*Math.PI);ctx.fill()
        })
      }
      const tip=tooltip.current
      if(tip&&point){
        const px=localX(point.x,width),w=tip.offsetWidth,preferred=px>width*.57?px-w-12:px+12
        tip.style.insetInlineStart=`${Math.max(4,Math.min(width-w-4,preferred))}px`
      }
    }
    draw()
    const resize=new ResizeObserver(draw),theme=new MutationObserver(draw)
    resize.observe(el)
    theme.observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']})
    return ()=>{resize.disconnect();theme.disconnect()}
  },[points,point,range,labels,zone,stats,variant,reading?.pinned])
  const select=(i:number,pinned:boolean,announce:boolean)=>{
    const next=points[Math.max(0,Math.min(points.length-1,i))]
    if(next&&(next.slot!==reading?.slot||reading.pinned!==pinned||reading.announce!==announce))onReadingChange({slot:next.slot,pinned,announce})
  }
  function hit(event:MouseEvent<HTMLCanvasElement>){
    const bounds=event.currentTarget.getBoundingClientRect(),x=event.clientX-bounds.left
    let a=0,b=points.length-1
    while(a<b){const j=(a+b)>>1;if(xAt(points[j].x,bounds.width)<x)a=j+1;else b=j}
    return a>0&&Math.abs(xAt(points[a-1].x,bounds.width)-x)<Math.abs(xAt(points[a].x,bounds.width)-x)?a-1:a
  }
  function keyboard(e:KeyboardEvent<HTMLCanvasElement>){
    const i=current<0?points.length-1:current
    if(e.key==='Escape'){e.preventDefault();onReadingChange(null);return}
    if(e.key==='Enter'||e.key===' '){e.preventDefault();if(reading?.pinned)onReadingChange(null);else select(i,true,true);return}
    const dest=({ArrowLeft:i-1,ArrowRight:i+1,Home:0,End:points.length-1} as Record<string,number>)[e.key]
    if(dest!==undefined){e.preventDefault();select(dest,!!reading?.pinned,true)}
  }
  const latest=stats.latest[0]
  const displayTime=point?.time??latest?.point.time
  return <section className="panel od-hourly-chart od-history-trend" data-variant={variant} aria-label={title}>
    <div className="od-history-header">
      <div><h2>{title}</h2>
        <div className="od-history-legends">{labels.map((label,i)=><small key={label} className={'od-hourly-legend'+(i?' od-history-secondary':'')}>{label}</small>)}</div>
      </div>
      {stats.valid&&<div className="od-history-stat">
        <small title={displayTime==null?undefined:fullTime(displayTime)}>{point?zonedClock(point.time,zone).slice(0,5):latestNote??(kind==='sample'?'最近有效采样':'最近有效桶')}</small>
        <strong>{valueLabel(point?point.values[0]:latest?.value??null,unit)}</strong>
      </div>}
    </div>
    {!stats.valid?<p className="od-hourly-empty" role="status">{empty}</p>:<>
      <div className="od-hourly-plot"><canvas ref={canvas} tabIndex={0} aria-label={title+'图表'} aria-describedby={instructions}
        onPointerMove={e=>{if(e.pointerType==='mouse'&&!reading?.pinned)select(hit(e),false,false)}}
        onPointerLeave={()=>{if(reading&&!reading.pinned)onReadingChange(null)}}
        onFocus={()=>{if(!point)select(points.length-1,false,true)}}
        onBlur={()=>{if(reading&&!reading.pinned)onReadingChange(null)}}
        onClick={e=>{const i=e.detail?hit(e):current<0?points.length-1:current;if(reading?.pinned&&i===current)onReadingChange(null);else select(i,true,true)}}
        onKeyDown={keyboard}/>
        {point&&<div ref={tooltip} className="od-hourly-tooltip od-history-tip" aria-hidden="true">
          <b>{fullTime(point.time)} · {kind==='bucket'?'时间桶':point.observed===false?'未采样':'采样'}</b>
          <dl>{labels.map((label,i)=><div key={label}><dt>{label}</dt><dd>{valueLabel(point.values[i]??null,unit)}</dd></div>)}</dl>
          {reading?.pinned&&<small>已固定 · 再点取消 / Esc</small>}
        </div>}</div>
      {note&&<small>{note}</small>}
    </>}
    <span id={instructions} className="od-chart-sr">使用左右方向键选点，回车固定，按 Esc 清除选中。</span>
    <span className="od-chart-sr" role="status">{reading?.announce&&point?fullTime(point.time)+'，'+title+'，'+labels.map((l,i)=>l+' '+(point.values[i]==null?'暂无数据':valueLabel(point.values[i],unit))).join('，'):''}</span>
  </section>
}
