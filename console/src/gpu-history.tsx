import {useMemo,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,HistoryTrend,Icon,Notice,Select,Spin,type TrendPoint,type TrendReading} from './ui'
import {currentConsoleZone,formatTime,request} from './client'
import {consoleZone} from './console-time'
import type {ApiResponse} from './api-contract'
import {historyHours,historyInteractionHelp} from './inference-performance'

type History=ApiResponse<'/api/admin/inference/gpu-history'>
type Point=History['points'][number]
type Metric={name:string;unit:string;labels:string[];value:(p:Point)=>number|null;ceiling?:number;variant?:'area'|'temperature'}
const metrics:Metric[]=[
  {name:'显存占用',unit:'GiB',labels:['显存占用'],variant:'area',value:p=>p.memory_used_mib==null?null:p.memory_used_mib/1024},
  {name:'GPU 利用率',unit:'%',labels:['GPU 利用率'],ceiling:100,value:p=>p.utilization_percent},
  {name:'温度',unit:'°C',labels:['温度'],variant:'temperature',value:p=>p.temperature_c},
  {name:'功耗',unit:'W',labels:['功耗'],variant:'area',value:p=>p.power_w}
]
const num=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:1})
const valueLabel=(v:number,unit:string)=>num.format(v)+' '+unit

export default function GpuHistory({monitorId,hours,setHours,device,setDevice}:{monitorId:string;hours:number;setHours:(value:number)=>void;device?:string;setDevice:(value?:string)=>void}){
  const [reading,setReading]=useState<TrendReading|null>(null)
  const query=useQuery({queryKey:['gpu-history',monitorId,hours,device],queryFn:()=>{
    const params=new URLSearchParams({monitor_id:monitorId,hours:String(hours)})
    if(device)params.set('device_ref',device)
    return request<History>('/api/admin/inference/gpu-history?'+params)
  },refetchInterval:60000})
  const data=query.data
  const zone=currentConsoleZone()
  const charts=useMemo(()=>{
    if(!data)return null
    const range={start:Date.parse(data.start),end:Date.parse(data.end)}
    const step=data.step_minutes*60000
    // Materialize missing time slots as gaps, not samples: picking inside a gap must not show a distant sample or zero.
    const slots=new Map(data.points.map(p=>[Math.floor(Date.parse(p.bucket)/step)*step,p]))
    return {range,metrics:metrics.map(metric=>{
      const points:TrendPoint[]=[],values:number[]=[]
      if(step>0&&Number.isFinite(range.start)&&Number.isFinite(range.end)){
        for(let slot=Math.floor(range.start/step)*step;slot<range.end&&points.length<=2016;slot+=step){
          const measured=slots.get(slot)
          const v=measured?metric.value(measured):null
          if(v!==null&&Number.isFinite(v))values.push(v)
          const xFallback=(Math.max(range.start,slot)+Math.min(range.end,slot+step))/2
          const time=measured?Date.parse(measured.sampled_at):slot
          points.push({slot,time,x:measured?time:xFallback,observed:!!measured,values:[v]})
        }
      }
      return {points,note:values.length?'有效样本 '+num.format(values.length)+' · 范围 '+valueLabel(Math.min(...values),metric.unit)+' – '+valueLabel(Math.max(...values),metric.unit):undefined}
    })}
  },[data])
  const refresh=()=>void query.refetch()
  return <section className="panel inferenceHistorySection" aria-label="GPU 历史趋势">
    <div className="title"><div><h2>GPU 历史趋势</h2><small>监控实例 {monitorId} · 所选物理 GPU</small></div>
      <div className="tools inferenceHistoryFilters">
        <Select aria-label="历史时间范围" value={hours} onChange={v=>{setReading(null);setHours(v);setDevice(undefined)}} options={historyHours}/>
        {data?.devices.length?<Select className="inferenceGpuDevice" aria-label="历史 GPU 设备" virtual={false} value={device??data.selected_device_ref??undefined}
          onChange={v=>{setReading(null);setDevice(v)}} options={data.devices.map(g=>({value:g.device_ref,label:'GPU '+g.index+' · '+g.name+(data.devices.filter(d=>d.index===g.index&&d.name===g.name).length>1?' · '+g.device_ref.slice(0,8):'')}))}/>:null}
        <Button aria-label="刷新历史指标" icon={<Icon name="RotateCcw" size={16}/>} aria-busy={query.isFetching} loading={query.isFetching} disabled={query.isFetching} onClick={refresh}>刷新历史指标</Button>
      </div>
    </div>
    {query.isPending?<Spin/>:query.error?<><Alert type="error" message="无法读取该设备的历史指标" action={<Button onClick={refresh}>重试</Button>}/>{device&&<Button onClick={()=>{setReading(null);setDevice(undefined)}}>返回最近设备</Button>}</>:data&&charts&&<>
      {!data.enabled&&<Notice>历史采集已关闭，仍可查看保留期限内已有记录。</Notice>}
      {!data.points.length?<Empty description="暂无历史采样。旧版采集器需要升级，且后台采集需等待首个有效设备样本。"/>:<>
        <small>{formatTime(data.start)} — {formatTime(data.end)} · 每 {data.step_minutes} 分钟最多一个实际样本 · {data.points.length} 条 · {consoleZone(zone).label}</small>
        <small>{historyInteractionHelp}</small>
        <div className="inferenceHistoryCharts">{metrics.map((m,i)=><HistoryTrend key={m.name} title={m.name} unit={m.unit} labels={m.labels}
          points={charts.metrics[i].points} note={charts.metrics[i].note} range={charts.range} zone={zone} reading={reading} onReadingChange={setReading}
          variant={m.variant} ceiling={m.ceiling} kind="sample" empty="该指标暂无有效历史采样"/>)}</div>
      </>}
      <Notice>数据来自 Console PostgreSQL，保留 {data.retention_days} 天。缺失区间不连线、不填零。7 天视图取每 5 分钟最后一条实际样本（非平均值）。GPU 为主机级物理设备指标，不代表 Stage 的资源归属。设备选项包含近期历史设备，不代表当前在线状态。</Notice>
    </>}
  </section>
}
