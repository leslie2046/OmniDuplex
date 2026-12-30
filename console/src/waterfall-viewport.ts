/** Presentation only. Keep trace timestamps untouched when moving or clipping the viewport. */
export type TimeWindow = {from:number;to:number}
export type TimeBounds = {start:number|null;first?:number|null;end:number|null}
const observed=(n:unknown):n is number=>typeof n==='number'&&Number.isFinite(n)&&n>=0

const axisMilliseconds=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:1})
const axisSeconds=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:4})
const preciseMilliseconds=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2})
const preciseSeconds=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:5})
const nearSecondBoundary=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:15})

/** Same precision in milliseconds and seconds; pick the unit before rounding. */
export function formatWaterfallTime(value:number|null|undefined,compact=false){
  if(!observed(value))return '—'
  if(value<=1_000)return (compact?axisMilliseconds:preciseMilliseconds).format(value)+' ms'
  const seconds=value/1_000
  const label=(compact?axisSeconds:preciseSeconds).format(seconds)
  // Do not hide the fact that a value just above the boundary exceeded 1,000 ms.
  return (label==='1'?nearSecondBoundary.format(seconds):label)+' s'
}

export function observedEnd(rows:TimeBounds[]){
  let end:number|null=null
  for(const row of rows)for(const value of [row.start,row.first,row.end])if(observed(value))end=Math.max(end??0,value)
  return end
}

export function fullWindow(end:number|null):TimeWindow{
  return {from:0,to:Math.max(1,end??0)}
}

export function segmentWindow(row:TimeBounds,end:number|null):TimeWindow|null{
  if(!observed(row.start)||!observed(row.end)||row.end<=row.start)return null
  const padding=Math.max(5,(row.end-row.start)*.2)
  return {from:Math.max(0,row.start-padding),to:Math.min(fullWindow(end).to,row.end+padding)}
}

export const inWindow=(time:number,window:TimeWindow)=>time>=window.from&&time<=window.to
export const position=(time:number,{from,to}:TimeWindow)=>(time-from)/(to-from)*100

export function clippedInterval(start:number|null|undefined,end:number|null|undefined,window:TimeWindow){
  if(!observed(start)||!observed(end))return null
  const left=Math.max(start,window.from),right=Math.min(end,window.to)
  if(right<=left)return null
  const x=position(left,window)
  return {x,width:position(right,window)-x}
}

/** A bounded number of evenly spaced ticks; scale is never quantized. */
export function axisTicks(window:TimeWindow,width:number,hasData:boolean){
  if(!hasData)return []
  const {from,to}=window,span=to-from
  if(width<210)return [from,to]
  const divisions=width<350?3:5
  const rough=span/divisions,unit=10**Math.floor(Math.log10(rough))
  const step=([1,2,2.5,5,10].find(size=>size*unit>=rough)??10)*unit
  if(!Number.isFinite(step)||step<=0)return [from,to]
  // Both ends are inset. Only the zero label is reliably short.
  const leftClearance=span*(from===0?65:100)/width
  const rightClearance=span*100/width
  const ticks=[from]
  // Index cap is a second guard for untrusted or extremely large durations.
  for(let i=1;i<=divisions;i++){
    const tick=(Math.floor(from/step)+i)*step
    if(tick-from>leftClearance&&to-tick>rightClearance)ticks.push(tick)
  }
  return [...ticks,to]
}
