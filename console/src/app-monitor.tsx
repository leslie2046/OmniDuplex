import {useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,Icon,Select,Spin} from './ui'
import {request,type Session} from './client'
import type {Schema} from './api-contract'
import {consoleZone,defaultConsoleZone,zonedClock} from './console-time'
import {UsageMetrics} from './usage-metrics'

export default function AppMonitor({appId,session}:{appId:string;session:Session}){
  const zone=session.time_zone??defaultConsoleZone
  const [days,setDays]=useState(1)
  const query=useQuery({queryKey:['app-monitor',session.user.id,appId,zone,days],
    queryFn:()=>request<Schema['AppMonitor']>('/api/me/apps/'+encodeURIComponent(appId)+'/monitor?days='+days)})
  const {data}=query
  const refresh=()=>void query.refetch()
  return <>
    <div className="title dashboardFilters"><div><h2>应用监测</h2>
      <small>统计时区 {consoleZone(zone).label} {query.dataUpdatedAt>0&&' · 最近更新 '+zonedClock(query.dataUpdatedAt,zone)}</small>
    </div><div className="filters">
      <Select aria-label="统计时间范围" value={days} options={[{value:1,label:'今天'},{value:7,label:'近 7 天'},{value:30,label:'近 30 天'}]} onChange={setDays}/>
      <Button icon={<Icon name="RotateCcw" size={16}/>} loading={query.isFetching} onClick={refresh}>刷新</Button>
    </div></div>
    {query.isPending?<Spin/>:query.isError||!data?<Alert type="error" message="无法读取应用监测数据" action={<Button onClick={refresh}>重试</Button>}/>:
      !data.sessions&&!data.turns?<section className="panel"><Empty description="所选时间范围内暂无会话数据"/></section>:
      <UsageMetrics key={zone+days} data={data} zone={zone} monitor/>}
  </>
}
