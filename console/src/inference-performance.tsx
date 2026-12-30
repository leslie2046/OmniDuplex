import {useMemo,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,HistoryTrend,Icon,Popover,Select,Spin,type TrendPoint,type TrendReading} from './ui'
import {currentConsoleZone,formatTime,request} from './client'
import {consoleZone} from './console-time'
import type {ApiResponse} from './api-contract'

type History=ApiResponse<'/api/admin/inference/performance-history'>
type Bucket=History['buckets'][number]
const metrics=[
  {name:'首字延迟（TTFT）',unit:'ms',labels:['平均','P95'],values:(b:Bucket)=>[b.ttft_avg_ms,b.ttft_p95_ms]},
  {name:'首音延迟（TTFA）',unit:'ms',labels:['平均','P95'],values:(b:Bucket)=>[b.ttfa_avg_ms,b.ttfa_p95_ms]},
  {name:'响应失败率',unit:'%',labels:['失败率'],variant:'failure' as const,values:(b:Bucket)=>[b.measured?100*b.failed/b.measured:null]},
  {name:'响应量',unit:'次',labels:['已测响应'],variant:'bar' as const,values:(b:Bucket)=>[b.measured]}
]
export const historyHours=[{value:1,label:'最近 1 小时'},{value:6,label:'最近 6 小时'},{value:24,label:'最近 24 小时'},{value:168,label:'最近 7 天'}]

export function HistoryChartHelp(){
  const [open,setOpen]=useState(false)
  return <Popover placement="bottom" trigger="click" open={open} onOpenChange={setOpen}
    content={<div className="inferenceHelp">悬停看数值，点击或点触固定。键盘可用 ← / → 选点，回车固定，Esc 清除。</div>}>
    <Button type="text" size="small" aria-label="图表操作说明" aria-expanded={open} icon={<Icon name="Info" size={16}/>}
      onKeyDown={event=>{if(event.key==='Escape')setOpen(false)}}/>
  </Popover>
}

export default function InferencePerformance({service,hours,setHours}:{service:string;hours:number;setHours:(value:number)=>void}){
  const [reading,setReading]=useState<TrendReading|null>(null)
  const query=useQuery({queryKey:['inference-performance-history',service,hours],queryFn:()=>request<History>('/api/admin/inference/performance-history?'+new URLSearchParams({service,hours:String(hours)})),refetchInterval:60000})
  const data=query.data
  const zone=currentConsoleZone()
  const charts=useMemo(()=>{
    if(!data)return null
    const start=Date.parse(data.start),end=Date.parse(data.end),step=data.step_minutes*60000
    const range={start,end}
    const chartPoints=metrics.map(m=>data.buckets.map((b):TrendPoint=>{
      const time=Date.parse(b.start)
      return {slot:time,time,x:(Math.max(start,time)+Math.min(end,time+step))/2,values:m.values(b)}
    }))
    const count=data.buckets.reduce((a,b)=>({ttft:a.ttft+b.ttft_samples,ttfa:a.ttfa+b.ttfa_samples,failed:a.failed+b.failed,measured:a.measured+b.measured}),{ttft:0,ttfa:0,failed:0,measured:0})
    return {range,chartPoints,count}
  },[data])
  const refresh=()=>void query.refetch()
  return <section className="panel inferenceHistorySection" aria-label="历史响应性能">
    <div className="title"><div><div className="tools"><h2>历史响应性能</h2>{!!charts?.count.measured&&<HistoryChartHelp/>}</div><small>服务级 · 不按实例筛选</small></div><div className="tools inferenceHistoryFilters">
      <Select aria-label="性能时间范围" virtual={false} value={hours} onChange={v=>{setReading(null);setHours(v)}} options={historyHours}/>
      <Button icon={<Icon name="RotateCcw" size={16}/>} disabled={query.isFetching} loading={query.isFetching} onClick={refresh}>刷新性能</Button>
    </div></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取历史响应性能" action={<Button onClick={refresh}>重试</Button>}/>:data&&charts&&<>
      <small>{formatTime(data.start)} — {formatTime(data.end)} · 每 {data.step_minutes} 分钟聚合 · {consoleZone(zone).label}</small>
      {!charts.count.measured?<Empty description="所选范围内暂无已测响应"/>:<>
        <div className="inferenceHistoryCharts">
          {metrics.map((m,i)=><HistoryTrend key={m.name} title={m.name} unit={m.unit} labels={m.labels} points={charts.chartPoints[i]} range={charts.range}
            kind="bucket" reading={reading} onReadingChange={setReading} zone={zone} variant={m.variant} empty="该指标暂无有效样本"/>)}
        </div>
        <small>TTFT 有效样本 {charts.count.ttft} · TTFA 有效样本 {charts.count.ttfa} · 失败 {charts.count.failed} / {charts.count.measured}</small>
      </>}
    </>}
  </section>
}
