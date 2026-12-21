import {useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,Notice,Select,Spin} from './ui'
import {currentConsoleZone,formatTime,request} from './client'
import {consoleZone} from './console-time'
import type {ApiResponse} from './api-contract'
import './performance.css'

type History=ApiResponse<'/api/admin/inference/performance-history'>
type Bucket=History['buckets'][number]
type Series={label:string;value:(b:Bucket)=>number|null}
function Trend({data,title,unit,series,ceiling=0}:{data:History;title:string;unit:string;series:Series[];ceiling?:number}){
  const start=Date.parse(data.start),end=Date.parse(data.end),step=data.step_minutes*60000
  const x=(b:Bucket)=>48+Math.max(0,Math.min(360,((Math.max(start,Date.parse(b.start))+Math.min(end,Date.parse(b.start)+step))/2-start)/(end-start)*360))
  const values=series.flatMap(s=>data.buckets.map(s.value)).filter((v):v is number=>v!==null)
  const max=Math.max(1,ceiling,...values)
  const y=(v:number)=>14+112*(1-v/max)
  const time=new Intl.DateTimeFormat(undefined,{timeZone:consoleZone(currentConsoleZone()).iana,
    ...(end-start>86400000?{month:'2-digit',day:'2-digit'} as const:{}),hour:'2-digit',minute:'2-digit',hourCycle:'h23'})
  return <figure className="perfWaterfall gpuTrend"><figcaption>{title} · {unit}</figcaption>
    {values.length>0&&<div className="chartLatest">{series.map((s,i)=>{
      const latest=[...data.buckets].reverse().find(b=>s.value(b)!==null)
      return <div key={s.label} className={i?'chartP95':''}><small>{s.label} · 最近有效桶</small><strong>{latest?s.value(latest)?.toLocaleString('en-US',{maximumFractionDigits:1}):'—'} <small>{unit}</small></strong>{latest&&<small>{formatTime(latest.start)}</small>}</div>
    })}</div>}
    {values.length===0?<div className="chartEmpty">该指标暂无有效样本</div>:<svg viewBox="0 0 430 154" role="img" aria-label={title+'趋势'}>
      {[0,1,2,3,4].map(i=><g key={i}><path d={'M48 '+(14+i*28)+' H408'} className="perfGridLine"/><text x="40" y={18+i*28} textAnchor="end">{(max*(1-i/4)).toLocaleString('en-US',{notation:'compact',maximumFractionDigits:1})}</text></g>)}
      {series.map((s,i)=><g key={s.label} className={i?'gpuSecondary':undefined} strokeDasharray={i?'4 3':undefined}>
        {data.buckets.map((b,j)=>{const v=s.value(b),prev=j?s.value(data.buckets[j-1]):null
          if(v===null)return null
          return <g key={b.start}>{prev!==null&&<path className="gpuLine" d={'M'+x(data.buckets[j-1])+' '+y(prev)+' L'+x(b)+' '+y(v)}/>}
            <circle className="gpuPoint" cx={x(b)} cy={y(v)} r="2"><title>{formatTime(b.start)} · {s.label}: {v.toFixed(1)} {unit}</title></circle></g>
        })}
      </g>)}
      {[0,.5,1].map(f=><text key={f} x={48+f*360} y="148" textAnchor={f===0?'start':f===1?'end':'middle'}>{time.format(new Date(start+(end-start)*f))}</text>)}
    </svg>}
    <small>{series.map((s,i)=>s.label+(series.length>1?(i?'（虚线）':'（实线）'):'')).join(' · ')}</small>
  </figure>
}
const count=(b:Bucket)=>b.measured
export default function InferencePerformance({service}:{service:string}){
  const [hours,setHours]=useState(24)
  const query=useQuery({queryKey:['inference-performance-history',service,hours],queryFn:()=>request<History>('/api/admin/inference/performance-history?'+new URLSearchParams({service,hours:String(hours)})),refetchInterval:60000})
  const data=query.data
  return <section className="panel inferencePerformance" aria-label="历史响应性能"><div className="title"><h2>历史响应性能</h2><div className="tools inferencePerformanceFilters"><Select aria-label="性能时间范围" virtual={false} value={hours} onChange={setHours} options={[{value:1,label:'最近 1 小时'},{value:6,label:'最近 6 小时'},{value:24,label:'最近 24 小时'},{value:168,label:'最近 7 天'}]}/><Button disabled={query.isFetching} loading={query.isFetching} onClick={()=>query.refetch()}>刷新性能</Button></div></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取历史响应性能"/>:data&&<>
      <small>{formatTime(data.start)} — {formatTime(data.end)} · 每 {data.step_minutes} 分钟聚合 · {consoleZone(currentConsoleZone()).label}</small>
      {data.buckets.every(b=>b.measured===0)?<Empty description="所选范围内暂无已测响应"/>:<>
        <div className="gpuHistoryGrid">
          <Trend data={data} title="TTFT" unit="ms" series={[{label:'平均',value:b=>b.ttft_avg_ms},{label:'P95',value:b=>b.ttft_p95_ms}]}/>
          <Trend data={data} title="TTFA" unit="ms" series={[{label:'平均',value:b=>b.ttfa_avg_ms},{label:'P95',value:b=>b.ttfa_p95_ms}]}/>
          <Trend data={data} title="响应失败率" unit="%" ceiling={100} series={[{label:'失败率',value:b=>b.measured?100*b.failed/b.measured:null}]}/>
          <Trend data={data} title="响应量" unit="次" series={[{label:'已测响应',value:count}]}/>
        </div>
        <small>TTFT 有效样本 {data.buckets.reduce((n,b)=>n+b.ttft_samples,0)} · TTFA 有效样本 {data.buckets.reduce((n,b)=>n+b.ttfa_samples,0)} · 失败 {data.buckets.reduce((n,b)=>n+b.failed,0)} / {data.buckets.reduce((n,b)=>n+b.measured,0)}</small>
      </>}
      <Notice>数据来自 Console PostgreSQL，按响应结束时间及历史推理模式统计。延迟仅统计已完成且有对应测量的响应；失败率分母为完成或失败，不含取消与未完成。无样本延迟及失败率不补零；响应量为实际记录数，不代表请求总量或服务在线率。首尾区间可能不足一个完整时间桶。</Notice>
    </>}
  </section>
}

