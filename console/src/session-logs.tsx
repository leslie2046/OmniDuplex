import {correlationLabel} from './correlation-id'
import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Empty, Icon, Input, Pagination, Select, Spin, Table, drawerRow } from './ui'
import { formatTime, request } from './client'
import type { components } from './api'
import { SessionDrawer } from './session-detail'

type Log = components['schemas']['SessionLog']
type Page = components['schemas']['SessionPage']
const statuses = {open:'未结束', ended:'已结束', failed:'失败'}
const options=(all:string, values:Record<string,string>)=>[
  {value:'',label:all}, ...Object.entries(values).map(([value,label])=>({value,label}))
]
function duration(seconds:number){
  const pad=(n:number)=>String(n).padStart(2,'0')
  return [Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(pad).join(':')
}
const badge=(row:Log)=><span className={'state '+({open:'active',ended:'',failed:'pending'}[row.status])}>
  {statuses[row.status]}</span>

export default function SessionLogs({appId,userId}:{appId:string;userId:number}){
  const [page,setPage]=useState(1)
  const [q,setQuery]=useState('')
  const [status,setStatus]=useState('')
  const [participant,setParticipant]=useState('')
  const [detail,setDetail]=useState<Log>()
  const trigger=useRef<HTMLElement|null>(null)
  const params=new URLSearchParams({page:String(page)})
  if(q.trim())params.set('q',q.trim())
  if(status)params.set('status',status)
  if(participant)params.set('session_user',participant)
  const users=useQuery({
    queryKey:['session-users',userId,appId],
    queryFn:()=>request<components['schemas']['SessionUser'][]>('/api/me/apps/'+appId+'/session-users'),
    staleTime:15000
  })
  const participants=users.data??[]
  const counts=new Map<string,number>()
  for(const {username} of participants)counts.set(username,(counts.get(username)??0)+1)
  const userOptions=participants.map(({value,username})=>({
    value,label:counts.get(username)===1?username:
      username+(value==='sdk:default'?'（SDK）':'（账号 '+value.slice('browser:'.length)+'）')
  }))
  if(participant&&!userOptions.some(option=>option.value===participant)){
    userOptions.push({value:participant,label:'已选用户不可用'})
  }
  const list=useQuery({
    queryKey:['session-logs',userId,appId,params.toString()],
    queryFn:()=>request<Page>('/api/me/apps/'+appId+'/sessions?'+params),
    refetchInterval:detail?false:15000
  })
  const rows=list.data?.items||[]
  const startLabel='开始时间'
  const filtered=!!(q||status||participant)
  const searchLabel='搜索会话 ID 或密钥名称'
  const open=(row:Log,element:HTMLElement)=>{trigger.current=element;setDetail(row)}
  const rowAction=(row:Log)=>drawerRow(element=>open(row,element))
  const action=(row:Log)=><Button type="link" aria-haspopup="dialog" onClick={event=>open(row,event.currentTarget)}>详情</Button>
  return <><section className="panel">
    <div className="title"><h2>会话日志</h2>
      <Button icon={<Icon name="RotateCcw"/>} loading={list.isFetching||users.isFetching}
        onClick={()=>{void list.refetch();void users.refetch()}}>刷新</Button></div>
    <div className="filters">
      <Input allowClear prefix={<Icon name="Search"/>} placeholder={searchLabel}
        aria-label={searchLabel} maxLength={100} value={q}
        onChange={e=>{setQuery(e.target.value);setPage(1)}}/>
      <Select aria-label="会话状态" value={status} options={options('全部状态',statuses)}
        onChange={value=>{setStatus(value);setPage(1)}}/>
      <Select aria-label="会话用户" className="sessionUserFilter" value={participant}
        options={[{value:'',label:'全部用户'},...userOptions]} loading={users.isFetching}
        onOpenChange={open=>{if(open&&users.isStale)void users.refetch()}}
        onChange={value=>{setParticipant(value);setPage(1)}}/>
      {filtered&&<Button type="link" onClick={()=>{setQuery('');setParticipant('');setStatus('');setPage(1)}}>重置</Button>}
    </div>
    {users.isError&&<Alert type="warning" message="无法加载会话用户，请刷新重试。"/>}
    {list.error?<Alert type="error" message="无法加载会话日志，请刷新重试。"/>:
      list.isPending?<Spin/>:!rows.length?<Empty description={filtered?'没有匹配的会话':'暂无会话记录'}/>:<>
        <div className="wide"><Table<Log> rowKey="id" dataSource={rows} onRow={rowAction} pagination={false} columns={[
          {title:'会话 ID',render:(_,row)=><code title={row.id}>{correlationLabel('ses',row.id,rows.map(item=>item.id))}</code>},
          {title:'用户',render:(_,row)=>row.user_username??'—'},
          {title:'状态',render:(_,row)=>badge(row)},
          {title:'时长',render:(_,row)=>duration(row.duration_seconds)},
          {title:startLabel,render:(_,row)=>formatTime(row.started_at)},
          {title:'操作',align:'right',render:(_,row)=>action(row)}
        ]}/></div>
        <div className="narrow">{rows.map(row=><article key={row.id} {...rowAction(row)}>
          <div className="title"><code title={row.id}>{correlationLabel('ses',row.id,rows.map(item=>item.id))}</code>{badge(row)}</div>
          <dl><dt>用户</dt><dd>{row.user_username??'—'}</dd>
            <dt>时长</dt><dd>{duration(row.duration_seconds)}</dd>
            <dt>{startLabel}</dt><dd>{formatTime(row.started_at)}</dd></dl>
          <div className="title"><small>配置版本 v{row.app_version}</small>{action(row)}</div>
        </article>)}</div>
        <div className="title"><small>共 {list.data.total} 条</small>
          <Pagination simple current={page} total={list.data.total} pageSize={10}
            hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div>
      </>}
    <SessionDrawer sessionId={detail?.id} userId={userId} fromApp returnFocus={trigger}
      onClose={()=>setDetail(undefined)}/>
  </section></>
}
