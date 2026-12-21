import {useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,Notice,Select,Spin} from './ui'
import {currentConsoleZone,formatTime,request} from './client'
import {consoleZone} from './console-time'
import type {ApiResponse} from './api-contract'
import './performance.css'

type History=ApiResponse<'/api/admin/inference/gpu-history'>
type Point=History['points'][number]
type Metric={key:string;name:string;unit:string;value:(p:Point)=>number|null;ceiling?:number}
const metrics:Metric[]=[
  {key:'memory',name:'显存占用',unit:'GiB',value:p=>p.memory_used_mib==null?null:p.memory_used_mib/1024},
  {key:'utilization',name:'GPU 利用率',unit:'%',ceiling:100,value:p=>p.utilization_percent},
  {key:'temperature',name:'温度',unit:'°C',value:p=>p.temperature_c},
  {key:'power',name:'功耗',unit:'W',value:p=>p.power_w}
]
const valueLabel=(v:number|null,unit:string)=>v===null?'—':v.toLocaleString('en-US',{maximumFractionDigits:1})+' '+unit

function Trend({history,metric}:{history:History;metric:Metric}){
  const samples=history.points.map(p=>({p,v:metric.value(p)}))
  const valid=samples.filter((s):s is {p:Point;v:number}=>s.v!==null&&Number.isFinite(s.v))
  const min=Math.min(0,...valid.map(s=>s.v))
  const max=Math.max(1,metric.ceiling??0,...valid.map(s=>s.v))
  const start=Date.parse(history.start),end=Date.parse(history.end)
  const x=(s:Point)=>48+Math.max(0,Math.min(360,(Date.parse(s.sampled_at)-start)/Math.max(1,end-start)*360))
  const y=(v:number)=>14+(max-v)/(max-min)*112
  const tickFormat=new Intl.DateTimeFormat(undefined,{timeZone:consoleZone(currentConsoleZone()).iana,
    ...(end-start>86400000?{month:'2-digit',day:'2-digit'} as const:{}),hour:'2-digit',minute:'2-digit',hourCycle:'h23'})
  const slot=(p:Point)=>Math.floor(Date.parse(p.bucket)/(history.step_minutes*60000))
  // Only join adjacent observed buckets. A missing sample or N/A is a gap,
  // not zero, an interpolation, or last-value carry forward.
  const paths:{d:string;count:number;first:{x:number;y:number}}[]=[]
  let last:number|null=null
  for(const s of samples){
    if(s.v===null||!Number.isFinite(s.v)){last=null;continue}
    const current=slot(s.p),px=x(s.p),py=y(s.v)
    const previous=paths.at(-1)
    if(last!==null&&current===last+1&&previous){previous.d+=' L'+px+' '+py;previous.count++}
    else paths.push({d:'M'+px+' '+py,count:1,first:{x:px,y:py}})
    last=current
  }
  const latest=valid.at(-1)
  return <figure className="perfWaterfall gpuTrend">
    <figcaption>{metric.name} · {metric.unit}</figcaption>
    {!valid.length?<div className="chartEmpty">该指标暂无有效历史采样</div>:<>
      <strong className="gpuLatest">{valueLabel(latest?.v??null,metric.unit)}</strong>
      <svg viewBox="0 0 430 154" role="img" aria-label={metric.name+'历史趋势'}>
        {[0,1,2,3,4].map(i=><g key={i}><path d={'M48 '+(14+i*28)+' H408'} className="perfGridLine"/>
          <text x="40" y={18+i*28} textAnchor="end">{Number((max-(max-min)*i/4).toFixed(1))}</text></g>)}
        {paths.map((p,i)=>p.count===1?<circle key={i} cx={p.first.x} cy={p.first.y} r="2" className="gpuPoint"/>:
          <path key={i} d={p.d} className="gpuLine"/>)}
        {[0,0.5,1].map(f=><text key={f} data-time-tick="true" x={48+f*360} y="148" textAnchor={f===0?'start':f===1?'end':'middle'}>{tickFormat.format(new Date(start+(end-start)*f))}</text>)}
      </svg>
      <small>最近有效采样：{valueLabel(latest?.v??null,metric.unit)} · {formatTime(latest?.p.sampled_at??null)}</small>
      <small>有效样本 {valid.length} · 范围 {valueLabel(Math.min(...valid.map(s=>s.v)),metric.unit)} – {valueLabel(Math.max(...valid.map(s=>s.v)),metric.unit)}</small>
    </>}
  </figure>
}
export default function GpuHistory({monitorId}:{monitorId:string}){
  const [hours,setHours]=useState(6)
  const [device,setDevice]=useState<string|undefined>()
  const query=useQuery({queryKey:['gpu-history',monitorId,hours,device],queryFn:()=>{
    const params=new URLSearchParams({monitor_id:monitorId,hours:String(hours)})
    if(device)params.set('device_ref',device)
    return request<History>('/api/admin/inference/gpu-history?'+params)
  },refetchInterval:60000})
  const data=query.data
  return <section className="perfSection" aria-label="GPU 历史趋势">
    <div className="title"><h3>GPU 历史趋势</h3><Button aria-label="刷新历史指标" aria-busy={query.isFetching} loading={query.isFetching} disabled={query.isFetching} onClick={()=>query.refetch()}>刷新历史指标</Button></div>
    <div className="gpuHistoryFilters"><label>时间范围<Select aria-label="历史时间范围" value={hours} onChange={v=>{setHours(v);setDevice(undefined)}}
      options={[{value:1,label:'最近 1 小时'},{value:6,label:'最近 6 小时'},{value:24,label:'最近 24 小时'},{value:168,label:'最近 7 天'}]}/></label>
      {data?.devices.length?<label>GPU 设备<Select aria-label="历史 GPU 设备" virtual={false} value={device??data.selected_device_ref??undefined} onChange={setDevice}
        options={data.devices.map(g=>({value:g.device_ref,label:'GPU '+g.index+' · '+g.name+(data.devices.filter(d=>d.index===g.index&&d.name===g.name).length>1?' · '+g.device_ref.slice(0,8):'')}))}/></label>:null}</div>
    {query.isPending?<Spin/>:query.error?<><Alert type="error" message="无法读取该设备的历史指标"/>{device&&<Button onClick={()=>setDevice(undefined)}>返回最近设备</Button>}</>:data&&<>
      {!data.enabled&&<Notice>历史采集已关闭，仍可查看保留期限内已有记录。</Notice>}
      {!data.points.length?<Empty description="暂无历史采样。旧版采集器需要升级，且后台采集需等待首个有效设备样本。"/>:<>
        <small>{formatTime(data.start)} — {formatTime(data.end)} · 每 {data.step_minutes} 分钟最多一个实际样本 · {data.points.length} 条</small>
        <div className="gpuHistoryGrid">{metrics.map(metric=><Trend key={metric.key} history={data} metric={metric}/>)}</div>
      </>}
      <Notice>数据来自 Console PostgreSQL，保留 {data.retention_days} 天。缺失区间不连线，不填零。7 天视图取每 5 分钟最后一条实际样本（非平均值）。GPU 为主机级物理设备指标，设备选项优先显示最近快照中的设备，并包含近期历史设备，不代表当前在线状态。横轴使用浏览器本地时间。</Notice>
    </>}
  </section>
}

