import type { ApiBody } from './api-contract'
import { useRef, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Drawer, Empty, Icon, Input, Notice, PageHeading, Pagination, Select, Spin, Table, drawerRow } from './ui'
import { accountLabel, auditActorLabel, actionNames, formatTime, queries, request, roleNames, statusNames,
  type Account, type Action, type Event, type Session, type Users } from './client'

const effects: Record<Action,string> = {
  approve:'批准后，该用户可直接进入控制台。',
  disable:'该账号的全部控制台会话会立即失效，所有应用密钥将被吊销。恢复后需重新登录并创建新密钥。',
  restore:'恢复后该用户可以重新登录控制台。',
  promote:'此账号将能够审批用户和管理平台权限。角色变更会结束该账号的所有会话。',
  demote:'此账号将失去管理权限，所有控制台会话都会结束。'
}
const options=(all:string,values:Record<string,string>)=>[
  {value:'',label:all},...Object.entries(values).map(([value,label])=>({value,label}))
]
const roleLabel=(user:Account)=>user.auth_source==='local'?'超级管理员':roleNames[user.role]
const badge=(user:Account)=><span className={'state '+user.status}>{statusNames[user.status]}</span>
const avatarTones=['brand','teal','blue','violet','amber']
const renderIdentity=(user:Account)=><div className="identity">
  <i data-tone={avatarTones[user.id%avatarTones.length]}><Icon name="UserRound" size={24}/></i>
  <div><b>{accountLabel(user)}</b><small>{user.email||'未提供邮箱'}</small></div></div>

function History({id}:{id:number}){
  const log=useQuery({queryKey:['history',id],queryFn:()=>request<Event[]>('/api/admin/audit-events?user_id='+id)})
  const names:Record<string,string>={...actionNames,bootstrap:'初始化管理员',register:'首次登录','local_admin.bootstrap':'初始化超级管理员','local_admin.rotate':'重置超级管理员凭据','local_admin.login':'超级管理员登录',
    'app.create':'创建应用','app.update':'更新应用','app.delete':'删除应用',
    'key.create':'创建密钥','key.rotate':'重置密钥','key.enable':'启用密钥','key.disable':'停用密钥','key.revoke':'吊销密钥'}
  return <div className="history"><h2>账号操作记录</h2>
    {log.isPending?'正在读取…':log.error?<Alert type="error" message="暂时无法读取账号操作记录"/>:
      log.data.map(e=><details key={e.request_id}>
        <summary>{names[e.action]||e.action} · {formatTime(e.created_at)}</summary>
        <small>{'操作人 '+auditActorLabel(e.actor_id,e.actor_username)} · {e.before||'—'} → {e.after}</small>
        <small>请求 ID　{e.request_id}</small>
      </details>)}
  </div>
}

export default function UsersPanel({session}:{session:Session}){
  const [query,setQuery]=useState('')
  const [role,setRole]=useState('')
  const [status,setStatus]=useState('')
  const [page,setPage]=useState(1)
  const [detail,setDetail]=useState<Account>()
  const detailTrigger=useRef<HTMLElement|null>(null)
  const [edit,setEdit]=useState<{user:Account,action:Action}>()
  const params=new URLSearchParams({page:String(page),q:query})
  if(role)params.set('role',role)
  if(status)params.set('status',status)
  const list=useQuery({queryKey:['users',session.user.id,params.toString()],
    queryFn:()=>request<Users>('/api/admin/users?'+params)})
  const change=useMutation({
    mutationFn:({user,action}:NonNullable<typeof edit>)=>
      request<Account>('/api/admin/users/'+user.id,session.csrf,{version:user.version,action} satisfies ApiBody<'/api/admin/users/{user_id}','patch'>),
    onSuccess:async user=>{
      if(user.id===session.user.id){queries.clear();location.replace('/?auth=expired');return}
      setEdit(undefined)
      setDetail(undefined)
      if(list.data?.items.length===1&&page>1)setPage(page-1)
      await queries.invalidateQueries({queryKey:['users']})
      await queries.invalidateQueries({queryKey:['history',user.id]})
    },
    onError:()=>{void list.refetch()}
  })
  const act=(user:Account,action:Action,compact=false)=><Button key={action} size={compact?'small':'middle'}
    icon={action==='approve'?<Icon name="Check" size={16}/>:undefined}
    type={action==='approve'?'primary':'default'} danger={action==='disable'||action==='demote'}
    onClick={()=>{change.reset();setEdit({user,action})}}>{actionNames[action]}</Button>
  function showDetail(user:Account,trigger:HTMLElement){
    detailTrigger.current=trigger
    setDetail(user)
  }
  const row=(user:Account)=>drawerRow(trigger=>showDetail(user,trigger))
  const actions=(user:Account)=><div className="tools">
    {user.status==='pending'&&act(user,'approve',true)}
    <Button type="link" size="small" aria-haspopup="dialog" icon={<Icon name="ChevronRight" size={16}/>}
      onClick={e=>showDetail(user,e.currentTarget)}>管理</Button>
  </div>
  const clear=()=>{setQuery('');setRole('');setStatus('');setPage(1)}
  const rows=list.data?.items||[]
  const filtered=Boolean(query||role||status)
  const empty=<Empty description={filtered?'没有匹配的用户':'暂无平台用户'}>
    {filtered&&<Button onClick={clear}>清除筛选</Button>}
  </Empty>
  return <>
    <PageHeading title="用户管理" badge={list.data&&`${list.data.pending} 人等待审批`}
      description={session.auto_approve?'通过 OIDC 登录的新用户自动启用为普通用户。':'通过 OIDC 登录的新用户需要管理员批准。'}/>
    <section className="panel directory" aria-labelledby="directory-title">
      <div className="title"><h2 id="directory-title">平台用户</h2>
        <Button type="text" size="small" title="刷新用户" aria-label="刷新用户" icon={<Icon name="RotateCcw"/>}
          loading={list.isFetching} onClick={()=>list.refetch()}/></div>
      <div className="filters directory-filters">
        <Input prefix={<Icon name="Search"/>} placeholder="搜索用户名、姓名或邮箱" aria-label="搜索用户名、姓名或邮箱"
          value={query} allowClear maxLength={100} onChange={e=>{setQuery(e.target.value);setPage(1)}}/>
        <Select aria-label="账号状态" options={options('全部状态',statusNames)} value={status}
          onChange={value=>{setStatus(value);setPage(1)}}/>
        <Select className="directory-role" aria-label="平台角色" options={options('全部角色',roleNames)} value={role}
          onChange={value=>{setRole(value);setPage(1)}}/>
        {filtered&&<Button type="link" onClick={clear}>重置</Button>}
      </div>
      {list.error?<Alert type="error" message="无法加载用户，请刷新重试。"
        action={<Button size="small" autoInsertSpace={false} onClick={()=>list.refetch()}>重试</Button>}/>:list.isPending?
        <div className="directory-loading" role="status"><Spin/>正在读取用户…</div>:!rows.length?empty:<>
        <div className="wide"><Table<Account> flat rowKey="id" dataSource={rows} onRow={row}
          pagination={false} scroll={{}} columns={[
            {title:'用户', width:'35%', render:(_,u)=>renderIdentity(u)},
            {title:'角色', render:(_,u)=>roleLabel(u)},
            {title:'账号状态', render:(_,u)=>badge(u)},
            {title:'最近登录',render:(_,u)=>formatTime(u.last_login)},
            {title:'操作',align:'right',render:(_,u)=>actions(u)}
          ]}/></div>
        <div className="narrow">{rows.map(user=>
          <article key={user.id} {...row(user)}>{renderIdentity(user)}
            <dl><dt>角色</dt><dd>{roleLabel(user)}</dd>
              <dt>账号状态</dt><dd>{badge(user)}</dd>
              <dt>最近登录</dt><dd>{formatTime(user.last_login)}</dd></dl>
            <div className="title"><small>操作</small>{actions(user)}</div>
          </article>)}</div>
        <div className="title"><small>共 {list.data?.total} 条</small>
          <Pagination current={page} pageSize={10} total={list.data?.total} hideOnSinglePage
            showSizeChanger={false} simple onChange={setPage}/></div>
      </>}
    </section>
    <Notice>角色变更后需要重新登录。平台至少保留一位启用的管理员。</Notice>
    <Drawer title="用户详情" open={!!detail} returnFocus={detailTrigger} onClose={()=>setDetail(undefined)}>
      {detail&&<div className="userDetail">{renderIdentity(detail)}
        <dl><dt>用户名</dt><dd>{accountLabel(detail)}</dd><dt>姓名</dt><dd>{detail.name||'未提供'}</dd><dt>登录方式</dt><dd>{detail.auth_source==='local'?'本地密码':'OIDC'}</dd><dt>角色</dt><dd>{roleLabel(detail)}</dd>
        <dt>账号状态</dt><dd>{badge(detail)}</dd><dt>最近登录</dt><dd>{formatTime(detail.last_login)}</dd></dl>
        {detail.auth_source==='local'?<Notice>受保护的本地超级管理员，仅部署者可重置凭据。</Notice>:<div className="tools">
          {detail.status==='active'&&act(detail,detail.role==='admin'?'demote':'promote')}
          {detail.status==='pending'?act(detail,'approve'):act(detail,detail.status==='active'?'disable':'restore')}
        </div>}
        <History id={detail.id}/>
      </div>}
    </Drawer>
    <Dialog title={edit?actionNames[edit.action]+' · '+accountLabel(edit.user):''} open={!!edit}
      danger={edit?.action!=='approve'&&edit?.action!=='restore'} confirmLoading={change.isPending}
      okText={edit&&actionNames[edit.action]} onOk={()=>edit&&change.mutate(edit)}
      onCancel={()=>{if(!change.isPending){setEdit(undefined);if(change.isError)setDetail(undefined)}}}>
      {edit&&<p>{edit.user.email||'账号 #'+edit.user.id} · {effects[edit.action]}{edit.user.id===session.user.id?'此操作会退出当前账号。':''}</p>}
      {change.error&&<Alert type="error" message={change.error.message}/>}
    </Dialog>
  </>
}
