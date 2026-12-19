import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Icon,Notice,Spin,Tag} from './ui'
import {request,formatTime} from './client'
import type {Schema} from './api-contract'
import {SessionPerformance} from './performance'

const statuses={open:'未结束',ended:'已结束',failed:'失败'}
const channels={browser:'浏览器',sdk:'SDK'}
const date=(s:string|null)=>s?formatTime(s):'未记录'

export default function SessionDetailPage({sessionId,userId}:{sessionId:string;userId:number}){
  const query=useQuery({
    queryKey:['session-detail',userId,sessionId],
    queryFn:()=>request<Schema['SessionDetail']>('/api/me/sessions/'+encodeURIComponent(sessionId))
  })
  const data=query.data
  const appHref=data?.app_name?'/apps/'+encodeURIComponent(data.app_id)+'/logs':null
  const fromApp=new URLSearchParams(location.search).get('from')==='app'
  const back=fromApp&&appHref?appHref:'/dashboard'
  return <>
    <div className="title"><div><h1>会话详情</h1><small>运行记录 · 只读</small></div>
      <Button href={back} icon={<Icon name="ArrowLeft"/>}>返回会话记录</Button></div>
    {query.isPending?<Spin/>:query.isError||!data?<Alert type="warning" message="会话不存在、无权访问或暂时无法读取"
      action={<Button onClick={()=>query.refetch()}>重试</Button>}/>:<>
      <section className="panel" aria-label="连接信息">
        <div className="title"><h2>连接信息</h2><Tag>{statuses[data.status]}</Tag>{appHref&&<Button href={appHref}>查看应用日志</Button>}</div>
        <dl><dt>会话 ID</dt><dd><code>{data.id}</code></dd><dt>应用</dt><dd>{data.app_name||data.app_id}</dd>
          <dt>接入方式</dt><dd>{channels[data.source]}</dd></dl>
        <h3>连接事件</h3><dl><dt>连接开始</dt><dd>{date(data.started_at)}</dd>
          <dt>连接就绪</dt><dd>{date(data.ready_at)}</dd><dt>连接结束</dt><dd>{date(data.ended_at)}</dd></dl>
        <Notice>未记录不等于 0；没有结束记录不代表连接仍在线。</Notice>
      </section>
      <section className="panel" aria-label="会话 Trace">
        <h2>会话 Trace</h2><SessionPerformance key={data.id} sessionId={data.id}/>
      </section>
    </>}
  </>
}
