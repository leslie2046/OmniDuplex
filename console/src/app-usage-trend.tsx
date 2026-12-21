import {useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,Select,Spin,Trend} from './ui'
import type {Schema} from './api-contract'
import {currentConsoleZone,request} from './client'
import {consoleZone} from './console-time'
import './dashboard.css'

export default function AppUsageTrend({appId,userId}:{appId:string;userId:number}){
  const [days,setDays]=useState('7')
  const zone=currentConsoleZone()
  const query=useQuery({queryKey:['app-session-usage',userId,appId,days,zone],
    queryFn:()=>request<Schema['AppSessionUsage']>('/api/me/apps/'+encodeURIComponent(appId)+'/session-usage?days='+days)})
  const data=query.data?.app_id===appId?query.data:undefined
  return <section className="panel" aria-label="当前应用趋势">
    <div className="title"><h2>当前应用趋势</h2><Select aria-label="趋势时间范围" value={days}
      options={[{value:'7',label:'近 7 天'},{value:'30',label:'近 30 天'}]} onChange={setDays}/></div>
    <small>按连接开始日统计本应用已授权的连接尝试 · {consoleZone(zone).label}</small>
    {query.isPending?<Spin/>:query.isError||!data?<Alert type="warning" message="无法读取当前应用趋势"
      action={<Button onClick={()=>query.refetch()}>重试</Button>}/>:(
      data.buckets.some(b=>b.browser||b.sdk)?<div className="dashboardPair">
        <div><h3>浏览器</h3><Trend title="浏览器会话趋势" points={data.buckets.map(b=>({label:b.day.slice(5),value:b.browser}))}/></div>
        <div><h3>SDK</h3><Trend title="SDK 会话趋势" series="turns" points={data.buckets.map(b=>({label:b.day.slice(5),value:b.sdk}))}/></div>
      </div>:<Empty description="所选时间内没有当前应用的会话记录"/>
    )}
  </section>
}
