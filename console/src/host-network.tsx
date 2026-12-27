import {useMemo,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Empty,HistoryTrend,Notice,Select,Spin,type TrendPoint,type TrendReading} from './ui'
import {currentConsoleZone,formatTime,request} from './client'
import type {ApiResponse} from './api-contract'

type History=ApiResponse<'/api/admin/inference/host-network'>
const number=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:2})
const rate=(value:number|null|undefined)=>value==null?'—':number.format(value)

export default function HostNetwork({monitorId,userId,hours,reading,onReadingChange}:{monitorId:string;userId:number;hours:number;reading:TrendReading|null;onReadingChange:(reading:TrendReading|null)=>void}){
  const [iface,setIface]=useState<string>()
  const query=useQuery({queryKey:['host-network',userId,monitorId,hours,iface],
    queryFn:()=>request<History>('/api/admin/inference/host-network?'+new URLSearchParams({monitor_id:monitorId,hours:String(hours),...(iface?{interface_ref:iface}:{})})),
    refetchInterval:60000})
  const data=query.isError?undefined:query.data
  const latest=data?.latest
  const history=useMemo(()=>{
    if(!data)return undefined
    const range={start:Date.parse(data.start),end:Date.parse(data.end)}
    const step=data.step_minutes*60000
    const slots=new Map(data.points.map(p=>[Math.floor(Date.parse(p.bucket)/step)*step,p]))
    const points:TrendPoint[]=[]
    for(let slot=Math.floor(range.start/step)*step;step>0&&slot<range.end&&points.length<=2016;slot+=step){
      const p=slots.get(slot),time=p?Date.parse(p.sampled_at):slot
      points.push({slot,time,x:p?time:(Math.max(range.start,slot)+Math.min(range.end,slot+step))/2,
        observed:!!p,values:[p?.rx_peak_mbps??null,p?.tx_peak_mbps??null]})
    }
    return {range,points}
  },[data])
  const timestamp=latest&&'采样 '+formatTime(latest.sampled_at)
  const current=(label:string,value:number|null|undefined)=><div><small>{label}</small><strong>{rate(value)} {value!=null&&<small>Mbps</small>}</strong>
    <small>{value!=null?timestamp:'等待有效采样'}</small></div>
  return <section className="hostNetworkSection" aria-label="网络 I/O">
    <div className="title"><h2>网络 I/O</h2><div className="tools"><small>网卡</small>
      <Select aria-label="选择网卡" virtual={false} disabled={!data?.interfaces.length}
        value={data?.selected_interface_ref??undefined} placeholder="暂无网卡"
        options={data?.interfaces.map(x=>({value:x.interface_ref,label:data.interfaces.filter(p=>p.name===x.name).length>1?x.name+' · '+x.interface_ref.slice(0,8):x.name}))??[]}
        onChange={v=>{setIface(v);onReadingChange(null)}}/></div></div>
    {query.isError&&<Alert type="warning" message="无法读取网络 I/O，其他宿主机及 GPU 指标不受影响。"/>}
    {query.isPending&&<Spin/>}
    <div className="inferenceResponseMetrics hostNetworkMetrics">
      {current('当前接收 RX',latest?.rx_mbps)}
      {current('当前发送 TX',latest?.tx_mbps)}
    </div>
    <small>接收、发送分别观察 · 线路限速未知 · 不计算利用率</small>
    {data?.truncated&&<Alert type="warning" message="网卡数量超过采集上限，仅展示已采集网卡。"/>}
    {history&&data?.interfaces.length?<HistoryTrend title="网络收发吞吐（每分钟峰值）" unit="Mbps" labels={['接收 RX','发送 TX']}
      points={history.points} range={history.range} zone={currentConsoleZone()} reading={reading} onReadingChange={onReadingChange}
      kind="sample" note="各方向独立取秒级有效样本峰值；当前分钟可能尚未结束。"
      empty="所选网卡暂无有效历史采样"/>:<Empty description="暂无网络历史采样（旧 Agent 或宿主机网卡未上报）"/>}
    <Notice>秒级采样，页面每分钟刷新。按单网卡展示，不叠加 RX/TX 或网卡流量。近 7 天视图取每 5 分钟最后一条有效分钟峰值；缺测不填零。网卡统计包含内网流量，不等于云公网带宽。</Notice>
  </section>
}
