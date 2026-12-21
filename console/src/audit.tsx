import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Drawer, Empty, Icon, Input, Notice, PageHeading, Pagination, Select, Spin, Table, drawerRow } from './ui'
import { actionNames, auditActorLabel, formatTime, request, type Session } from './client'
import { relativeConsoleDate } from './console-time'
import './platform.css'

import type { ApiResponse } from './api-contract'

type Page=ApiResponse<'/api/admin/audit'>
type Row=Page['items'][number]
const names:Record<string,string>={...actionNames,bootstrap:'初始化管理员',register:'首次登录','local_admin.bootstrap':'初始化超级管理员','local_admin.rotate':'重置超级管理员凭据','local_admin.login':'超级管理员登录',
  'admin.access':'访问管理接口','settings.update':'更新系统设置',
  'app.create':'创建应用','app.update':'修改应用','app.delete':'删除应用','app.defaults.update':'更新会话默认值','app.mcp.update':'更新工具授权',
  'key.create':'创建密钥','key.rotate':'重置密钥','key.enable':'启用密钥','key.disable':'停用密钥','key.revoke':'吊销密钥','key.delete':'删除密钥',
  'mcp.create':'注册 MCP 服务','mcp.update':'更新 MCP 服务','mcp.delete':'删除 MCP 服务','mcp.discover':'发现 MCP 工具','mcp.allowlist':'更新工具白名单',
  'provider.create':'注册供应商','provider.update':'更新供应商','provider.delete':'删除供应商',
  'provider.model.create':'添加模型','provider.model.update':'更新模型','provider.model.delete':'删除模型','provider.model.import':'导入模型'}
const operator=(r:Row)=>auditActorLabel(r.actor_id,r.actor_username)
const outcome=(r:Row)=><span className={'state '+(r.result==='denied'?'pending':'active')}>{r.result==='denied'?'拒绝':'成功'}</span>
const label=(r:Row)=>names[r.action]||r.action

export default function AuditPanel({session}:{session:Session}){
  const day=(offset=0)=>relativeConsoleDate(session.time_zone,offset)
  const [q,setQ]=useState('')
  const [result,setResult]=useState('')
  const [action,setAction]=useState('')
  const [period,setPeriod]=useState('1')
  const [start,setStart]=useState(day())
  const [end,setEnd]=useState(day())
  const [page,setPage]=useState(1)
  const [detail,setDetail]=useState<Row>()
  const trigger=useRef<HTMLElement|null>(null)
  const lower=period==='custom'?start:day(Number(period)-1),upper=period==='custom'?end:day()
  const valid=Boolean(lower&&upper&&lower<=upper&&upper<=day()&&Date.parse(upper)-Date.parse(lower)<=30*86400000)
  const params=new URLSearchParams({start:lower,end:upper,page:String(page)})
  if(q.trim())params.set('q',q.trim())
  if(result)params.set('result',result)
  if(action)params.set('action',action)
  const list=useQuery({queryKey:['global-audit',session.user.id,session.time_zone,params.toString()],queryFn:()=>request<Page>('/api/admin/audit?'+params),enabled:valid&&session.user.role==='admin'})
  const reset=()=>{setQ('');setResult('');setAction('');setPeriod('1');setStart(day());setEnd(day());setPage(1)}
  function showDetail(record:Row,element:HTMLElement){
    trigger.current=element
    setDetail(record)
  }
  const row=(record:Row)=>drawerRow(element=>showDetail(record,element))
  const open=(r:Row)=><Button type="link" aria-haspopup="dialog" icon={<Icon name="ChevronRight" size={16}/>} onClick={e=>showDetail(r,e.currentTarget)}>详情</Button>
  if(session.user.role!=='admin')return <Alert type="warning" message="需要管理员权限"/>
  return <>
    <PageHeading title="审计日志" description="记录账号、应用、接入凭证和平台配置变更。"/>
    <section className="panel"><div className="title"><h2>操作记录</h2><Button icon={<Icon name="RotateCcw"/>} loading={list.isFetching} disabled={!valid} onClick={()=>list.refetch()}>刷新</Button></div>
      <div className="filters auditFilters">
        <Input allowClear prefix={<Icon name="Search"/>} aria-label="搜索操作者、操作或目标" placeholder="操作者、操作或目标" maxLength={100} value={q} onChange={e=>{setQ(e.target.value);setPage(1)}}/>
        <Select aria-label="操作类型" value={action} options={[{value:'',label:'全部操作'},...Object.entries(names).map(([value,label])=>({value,label}))]} onChange={v=>{setAction(v);setPage(1)}}/>
        <Select aria-label="操作结果" value={result} options={[{value:'',label:'全部结果'},{value:'success',label:'成功'},{value:'denied',label:'拒绝'}]} onChange={v=>{setResult(v);setPage(1)}}/>
        <Select aria-label="审计时间范围" value={period} options={[{value:'1',label:'今天'},{value:'7',label:'近 7 天'},{value:'30',label:'近 30 天'},{value:'custom',label:'自定义日期'}]} onChange={v=>{setPeriod(v);setPage(1)}}/>
        <Button type="link" icon={<Icon name="RotateCcw" size={16}/>} onClick={reset}>重置</Button>
      </div>
      {period==='custom'&&<div className="filters dashboardDates"><label>开始日期<Input type="date" value={start} max={day()} onChange={e=>{setStart(e.target.value);setPage(1)}}/></label><label>结束日期<Input type="date" value={end} max={day()} onChange={e=>{setEnd(e.target.value);setPage(1)}}/></label></div>}
      {!valid?<Alert type="warning" message="请选择不超过 31 天、且不晚于今天的日期范围。"/>:list.isPending?<Spin/>:list.error?<Alert type="error" message="审计日志读取失败" action={<Button onClick={()=>list.refetch()}>重新查询</Button>}/>:!list.data.items.length?<Empty description="没有匹配的审计记录"><Button onClick={reset}>清除筛选</Button></Empty>:<>
        <div className="wide"><Table<Row> rowKey="request_id" dataSource={list.data.items} onRow={row} pagination={false} columns={[
          {title:'时间',render:(_,r)=>formatTime(r.created_at)},{title:'操作者',render:(_,r)=>operator(r)},
          {title:'操作',render:(_,r)=>label(r)},{title:'目标',render:(_,r)=><span className="auditTarget">{r.target}</span>},
          {title:'结果',render:(_,r)=>outcome(r)},{title:'操作',align:'right',render:(_,r)=>open(r)}
        ]}/></div>
        <div className="narrow">{list.data.items.map(r=><article key={r.request_id} {...row(r)}><div className="title"><b>{label(r)}</b>{outcome(r)}</div>
          <dl><dt>时间</dt><dd>{formatTime(r.created_at)}</dd><dt>操作者</dt><dd>{operator(r)}</dd><dt>目标</dt><dd className="auditTarget">{r.target}</dd></dl><div className="title">{open(r)}</div></article>)}</div>
        <div className="title"><small>{lower===upper?lower:lower+' 至 '+upper} · 共 {list.data.total} 条</small><Pagination simple current={page} total={list.data.total} pageSize={10} hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div>
      </>}
    </section>
    <Drawer title="审计详情" open={!!detail} returnFocus={trigger} onClose={()=>setDetail(undefined)}>{detail&&<div className="userDetail">
      <div className="title"><b>{label(detail)}</b>{outcome(detail)}</div>
      <dl><dt>时间</dt><dd>{formatTime(detail.created_at)}</dd><dt>操作者</dt><dd>{operator(detail)}</dd><dt>操作</dt><dd>{label(detail)}</dd><dt>对象</dt><dd className="auditTarget">{detail.target}</dd><dt>结果</dt><dd>{outcome(detail)}</dd><dt>请求 ID</dt><dd><code>{detail.request_id}</code></dd></dl>
      <h3>变更摘要</h3><dl><dt>变更前</dt><dd>{detail.before||'未记录'}</dd><dt>变更后</dt><dd>{detail.after}</dd></dl>
      <Notice>仅显示已记录的脱敏状态和标识，密钥与凭据原文不保存。</Notice>
    </div>}</Drawer>
  </>
}
