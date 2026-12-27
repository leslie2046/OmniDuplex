import {useMemo,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Empty,HistoryTrend,Notice,Select,Spin,type TrendPoint,type TrendReading} from './ui'
import {currentConsoleZone,formatTime,request} from './client'
import type {ApiResponse} from './api-contract'
import type {Monitor} from './inference-runtime'
import GpuHistory from './gpu-history'
import HostNetwork from './host-network'

type History=ApiResponse<'/api/admin/inference/host-resources'>
type Sample=History['points'][number]
const num=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:1})
const gib=(bytes:number|null|undefined)=>bytes==null?'—':num.format(bytes/1024**3)+' GiB'
const percent=(value:number|null|undefined)=>value==null?'—':num.format(value)+'%'
const usage=(used:number|null|undefined,total:number|null|undefined)=>used!=null&&total?100*used/total:null
const metrics=[
  {name:'CPU 使用率',unit:'%',ceiling:100,value:(p:Sample)=>p.cpu_percent},
  {name:'内存使用率',unit:'%',ceiling:100,value:(p:Sample)=>usage(p.memory_used_bytes,p.memory_total_bytes)},
]

export default function HostResources({monitors,userId,chosen,selectMonitor,hours,setHours,device,setDevice}:{monitors:Monitor[];userId:number;chosen?:string;selectMonitor:(id:string)=>void;hours:number;setHours:(n:number)=>void;device?:string;setDevice:(id?:string)=>void}){
  const [reading,setReading]=useState<TrendReading|null>(null)
  const monitor=monitors.find(m=>m.id===chosen)??monitors[0]
  const query=useQuery({queryKey:['host-resources',userId,monitor?.id,hours],enabled:!!monitor,
    queryFn:()=>request<History>('/api/admin/inference/host-resources?'+new URLSearchParams({monitor_id:monitor!.id,hours:String(hours)})),
    refetchInterval:60000})
  const data=query.isError?undefined:query.data
  const groups=useMemo(()=>{
    const groups=new Map<string,Monitor[]>()
    for(const m of monitors){
      const ref=data?.bindings.find(b=>b.monitor_id===m.id)?.host_ref??('unknown:'+m.id)
      groups.set(ref,[...(groups.get(ref)??[]),m])
    }
    return [...groups.values()].map(g=>g.sort((a,b)=>a.id.localeCompare(b.id)))
  },[monitors,data])
  const group=groups.find(g=>g.some(m=>m.id===monitor?.id))
  const active=group?.[0]
  const binding=data?.bindings.find(b=>b.monitor_id===monitor?.id)
  const current=data?.latest
  const history=useMemo(()=>{
    if(!data)return undefined
    const range={start:Date.parse(data.start),end:Date.parse(data.end)}
    const step=data.step_minutes*60000
    const slots=new Map(data.points.map(p=>[Math.floor(Date.parse(p.sampled_at)/step)*step,p]))
    const points:TrendPoint[][]=metrics.map(m=>{
      const out:TrendPoint[]=[]
      for(let slot=Math.floor(range.start/step)*step;step>0&&slot<range.end&&out.length<=2016;slot+=step){
        const p=slots.get(slot),time=p?Date.parse(p.sampled_at):slot
        out.push({slot,time,x:p?time:(Math.max(range.start,slot)+Math.min(range.end,slot+step))/2,observed:!!p,values:[p?m.value(p):null]})
      }
      return out
    })
    return {range,points}
  },[data])
  if(!monitor)return <section className="panel inferenceHistorySection"><h2>宿主机资源</h2><Empty description="尚未配置监控实例"/></section>
  return <>
    <div className="title inferenceInstanceBar"><div className="tools"><b>宿主机</b>
      <Select aria-label="选择宿主机" virtual={false} value={active?.id??monitor.id}
        options={groups.map(g=>({value:g[0].id,label:g.map(m=>m.id).join(' / ')}))}
        onChange={v=>{
          // A host selection may choose its representative, but metadata
          // refresh or grouping must never replace a specifically chosen alias.
          const next=groups.find(g=>g[0].id===v)
          if(!next||next.some(m=>m.id===monitor.id))return
          const representative=next.find(m=>data?.bindings.find(b=>b.monitor_id===m.id)?.current)??next[0]
          selectMonitor(representative.id);setReading(null)
        }}/>
      <span className={'state '+(current?'active':'pending')}>{current?'采集正常':binding?.host_ref?'采样缺失或过期':'宿主机未上报'}</span></div>
      <small>{current?'采样 '+formatTime(current.sampled_at):'历史样本仍可查看，不代表当前在线'}</small>
    </div>
    {chosen&&chosen!==monitor.id&&<Notice>监控实例 {chosen} 暂不可用，当前显示 {monitor.id}。原选择保留。</Notice>}
    <section className="panel inferenceHistorySection" aria-label="宿主机资源">
      <div className="title"><h2>宿主机资源</h2><small>整机资源 · 非流水线占用</small></div>
      {query.isError&&<Alert type="warning" message="无法读取宿主机资源，GPU 历史仍可查看。"/>}
      {query.isPending&&<Spin/>}
      <div className="inferenceResponseMetrics">
        <div><small>CPU 使用率</small><strong>{percent(current?.cpu_percent)}</strong><small>{current?.cpu_cores??'—'} 核 / {current?.cpu_threads??'—'} 线程</small></div>
        <div><small>内存已用</small><strong>{gib(current?.memory_used_bytes)}</strong><small>总量 {gib(current?.memory_total_bytes)} · 可用 {gib(current?.memory_total_bytes!=null&&current.memory_used_bytes!=null?current.memory_total_bytes-current.memory_used_bytes:null)}</small></div>
        <div><small>存储已用</small><strong>{gib(current?.storage_used_bytes)}</strong><small>总量 {gib(current?.storage_total_bytes)} · {percent(usage(current?.storage_used_bytes,current?.storage_total_bytes))} 已用</small></div>
      </div>
      <div className="title"><div><h2>宿主机历史趋势</h2><small>与 GPU 共用时间范围</small></div></div>
      {history&&data?.points.length?<div className="inferenceHistoryCharts">{metrics.map((m,i)=><HistoryTrend key={m.name} title={m.name} unit={m.unit}
        labels={[m.name]} points={history.points[i]} range={history.range} zone={currentConsoleZone()} reading={reading} onReadingChange={setReading}
        ceiling={m.ceiling} kind="sample" empty="该指标暂无有效历史采样"/>)}</div>:<Empty description="暂无宿主机历史采样"/>}
      <HostNetwork key={binding?.host_ref??monitor.id} monitorId={monitor.id} userId={userId} hours={hours} reading={reading} onReadingChange={setReading}/>
      <Notice>同一 Node Agent 的监控实例合并为一台宿主机；存储仅统计配置的一个真实文件系统。缺测不填零。历史保留 7 天。</Notice>
    </section>
    <GpuHistory key={monitor.id} monitorId={monitor.id} hours={hours} setHours={v=>{setReading(null);setHours(v)}} device={device} setDevice={setDevice}/>
  </>
}
