import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Drawer, Empty, Icon, Input, Select, Spin, Tag, Notice, Table, Pagination } from './ui'
import { formatTime, queries, request, type Session } from './client'
import { followLink, getPath, navigate } from './router'
import type { Schema, ApiBody, ApiResponse } from './api-contract'
import SessionLogs from './session-logs'
import { AppMcpPanel } from './mcp'
import SessionDefaultsPanel from './session-defaults'
import { appModes, canConnectApp } from './app-modes'
import quickstart from './quickstart.py?raw'
import './apps.css'
import wave from '../.generated/wave.svg?raw'

type App = Schema['AppView']
type ApiModel=ApiResponse<'/api/me/apps/available-api-models'>[number]
function useApiModels(session:Session,enabled:boolean){
  return useQuery({queryKey:['available-api-models',session.user.id],queryFn:()=>request<ApiModel[]>(root+'/available-api-models'),enabled})
}
const apiOptions=(rows:ApiModel[]|undefined)=>(rows||[]).map(m=>({value:m.id,label:m.provider_name+' / '+m.alias+' ('+m.model_id+')'}))
type Key = Schema['KeyListItem']
type Issued = Schema['Issued']
type Operation = 'create'|'edit'|'toggle'|'delete'|'issue'|'rotate'|'revoke'
const states = {active:'有效',revoked:'已吊销',expired:'已到期'}
const root = '/api/me/apps'
const address = (id:string)=>'/apps/'+id
const appTabs = [
  ['','快速接入'],['model','模型配置'],['defaults','会话配置'],['tools','工具'],['keys','API 密钥'],['logs','日志']
] as const
const tabAddress = (id:string,tab:string)=>address(id)+(tab?'/'+tab:'')
const titles = {create:'创建应用',edit:'编辑应用',toggle:'停用应用',delete:'删除应用',
  issue:'创建 API 密钥',rotate:'轮换密钥',revoke:'吊销密钥'}

function ModelConfiguration({app,session}:{app:App;session:Session}){
  const [model,setModel]=useState(app.model)
  const [bound,setBound]=useState(app.provider_model_id||'')
  const models=useApiModels(session,model==='cascade-api'||app.model==='cascade-api')
  const selected=models.data?.find(m=>m.id===bound)
  const dirty=model!==app.model||(model==='cascade-api'&&bound!==(app.provider_model_id||''))
  const canSave=dirty&&(model!=='cascade-api'||!!selected)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [saved,setSaved]=useState(false)
  async function save(){
    if(busy||!canSave)return
    setBusy(true);setError('');setSaved(false)
    try{
      await request<App>(root+'/'+app.id,session.csrf,{name:app.name,description:app.description||'',model,enabled:app.enabled,version:app.version,...(model==='cascade-api'?{provider_model_id:bound}:{})} satisfies ApiBody<'/api/me/apps/{app_id}','patch'>,'PATCH')
      setSaved(true)
      await queries.invalidateQueries({queryKey:['apps',session.user.id]})
    }catch(e){setError(e instanceof Error?e.message:'操作失败，请重试。')}
    finally{setBusy(false)}
  }
  return <div className="appSplit"><section className="panel"><h2>推理服务</h2><form className="appForm" onSubmit={e=>{e.preventDefault();void save()}}>
    <label>推理模式<Select aria-label="推理模式" value={model} onChange={setModel} options={Object.entries(appModes).map(([value,label])=>({value,label}))}/></label>
    {model==='cascade-api'&&<><label>外部语言模型<Select aria-label="外部语言模型" value={selected?bound:undefined} loading={models.isFetching} options={apiOptions(models.data)} onChange={setBound} placeholder="选择已启用且配置路由的模型"/></label>{models.error?<Alert type="error" message="模型目录读取失败" action={<Button onClick={()=>models.refetch()}>重试</Button>}/>:!models.isPending&&!models.data?.length?<Notice>暂无可用模型，请管理员配置供应商、模型和对应 API 级联实例。</Notice>:null}</>}
    <Notice>{model==='cascade-api'?'连接将使用应用绑定的外部模型，支持固定实例或共享 API Worker。':model==='cascade-local'?'本地级联使用服务端配置的模型。':model==='aura'?'AURA 2 支持语音与文本。':'端到端实时网关暂未开放。'}</Notice>
    <Notice>保存修改会断开当前应用的连接。切换模式前请确认客户端支持目标服务的会话参数。</Notice>
    {error&&<Alert type="error" message={error}/>}
    {saved&&<Alert type="success" message="模型配置已保存"/>}
    <div className="appFormActions"><Button type="primary" htmlType="submit" icon={<Icon name="Check" size={16}/>} loading={busy} disabled={!canSave}>保存模型配置</Button></div>
  </form></section><section className="panel"><h2>当前生效配置</h2><dl><dt>推理模式</dt><dd>{appModes[app.model]}</dd><dt>服务标识</dt><dd>{app.model}</dd><dt>模型</dt><dd>{app.model==='cascade-api'?(models.data?.find(m=>m.id===app.provider_model_id)?.model_id||(app.provider_model_id?'绑定不可用或尚未读取':'尚未绑定')):'由推理服务配置'}</dd><dt>活动会话</dt><dd>尚未接入</dd></dl></section></div>
}

function Copy({value,label}:{value:string;label:string}){
  const [status,setStatus]=useState('')
  return <Button icon={<Icon name="Copy"/>} onClick={async()=>{
    try { await navigator.clipboard.writeText(value);setStatus('已复制') }
    catch {setStatus('请手动复制')}
  }}>{status||label}</Button>
}

function KeyList({rows,app,busy,open,tools}:{rows:Key[],app:App,busy:boolean,tools?:string[],
  open:(op:'rotate'|'revoke',app:App,key:Key)=>void}){
  const [query,setQuery]=useState('')
  const [status,setStatus]=useState('')
  const [page,setPage]=useState(1)
  const [selected,setSelected]=useState<string>()
  const trigger=useRef<HTMLElement|null>(null)
  const detail=rows.find(k=>k.id===selected)
  const term=query.trim().toLowerCase()
  const visible=rows.filter(k=>(!status||status===k.status)&&
    (k.name.toLowerCase().includes(term)||k.prefix.toLowerCase().includes(term)))
  const lastUsed=(k:Key)=>k.last_used_at?formatTime(k.last_used_at):'尚未使用'
  const expiry=(k:Key)=>k.expires_at?formatTime(k.expires_at):'长期有效'
  const pageSize=6
  const currentPage=Math.min(page,Math.max(1,Math.ceil(visible.length/pageSize)))
  const items=visible.slice((currentPage-1)*pageSize,currentPage*pageSize)
  const reset=()=>{setQuery('');setStatus('');setPage(1)}
  const badge=(k:Key)=><span className={'state '+(k.status==='active'?'active':k.status==='expired'?'pending':'')}>{states[k.status]}</span>
  const name=(k:Key)=><Button type="link" className="keyName" onClick={e=>{trigger.current=e.currentTarget;setSelected(k.id)}}>{k.name}</Button>
  const actions=(k:Key)=>k.status==='active'?<div className="tools keyActions">
    <Button type="link" disabled={!app.enabled||busy} onClick={()=>open('rotate',app,k)}>轮换</Button>
    <Button type="link" danger disabled={busy} onClick={()=>open('revoke',app,k)}>吊销</Button>
  </div>:<span aria-label="无可用操作">—</span>
  return <>
    <div className="filters directory-filters">
      <Input allowClear prefix={<Icon name="Search"/>} placeholder="搜索名称或前缀"
        aria-label="搜索用途或密钥前缀" value={query} onChange={e=>{setQuery(e.target.value);setPage(1)}}/>
      <Select aria-label="密钥状态" value={status} onChange={value=>{setStatus(value);setPage(1)}}
        options={Object.entries({'':'全部状态',...states}).map(([value,label])=>({value,label}))}/>
      {(query||status)&&<Button type="link" onClick={reset}>清除筛选</Button>}
    </div>
    {!items.length?<Empty description={query||status?'没有匹配的密钥':'尚未创建密钥'}/>:<>
      <div className="wide"><Table<Key> flat rowKey="id" dataSource={items} pagination={false} columns={[
        {title:'用途',render:(_,k)=>name(k)},
        {title:'密钥前缀',render:(_,k)=><code>{k.prefix}…</code>},
        {title:'状态',render:(_,k)=>badge(k)},
        {title:'到期日期',render:(_,k)=>expiry(k)},
        {title:'最近使用',render:(_,k)=>lastUsed(k)},
        {title:'操作',align:'right',render:(_,k)=>actions(k)}
      ]}/></div>
      <div className="narrow keyCards">{items.map(k=><article key={k.id}>
        <div className="title">{name(k)}{badge(k)}</div>
        <dl><dt>密钥前缀</dt><dd><code>{k.prefix}…</code></dd>
          <dt>到期日期</dt><dd>{expiry(k)}</dd><dt>最近使用</dt><dd>{lastUsed(k)}</dd></dl>
        <div className="title"><small>操作</small>{actions(k)}</div>
      </article>)}</div>
      <div className="title"><small>共 {visible.length} 条</small><Pagination simple current={currentPage} total={visible.length} pageSize={pageSize} hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div>
    </>}
    <Drawer title="密钥权限与工具" returnFocus={trigger} open={!!detail} onClose={()=>setSelected(undefined)}>
      {detail&&<div className="appForm">
        <dl><dt>用途</dt><dd>{detail.name}</dd>
          <dt>密钥前缀</dt><dd><code>{detail.prefix}…</code></dd>
          <dt>所属应用</dt><dd>{app.name}</dd>
          <dt>密钥状态</dt><dd>{states[detail.status]}</dd>
          <dt>创建时间</dt><dd>{formatTime(detail.created_at)}</dd>
          <dt>到期时间</dt><dd>{detail.expires_at?formatTime(detail.expires_at):'无到期时间'}</dd>
          {detail.revoked_at&&<><dt>吊销时间</dt><dd>{formatTime(detail.revoked_at)}</dd></>}
          <dt>最近使用</dt><dd>{lastUsed(detail)}</dd><dt>权限范围</dt><dd>当前应用</dd><dt>云端工具（继承应用）</dt><dd>{tools?tools.length?tools.join('、'):'未授权可用工具':'暂未取得授权信息'}</dd>
        </dl>
        <p>仅可调用所属应用，无控制台管理权限。最近使用按该密钥通过网关鉴权的最后一次 SDK 会话开始时间计算。</p>
      </div>}
    </Drawer>
  </>
}

export default function Apps({session,route}:{session:Session;route:string}){
  const [query,setQuery]=useState('')
  const [modeFilter,setModeFilter]=useState('')
  const [operation,setOperation]=useState<Operation>()
  const [target,setTarget]=useState<App>()
  const [key,setKey]=useState<Key>()
  const [issued,setIssued]=useState<Issued>()
  const [name,setName]=useState('')
  const [model,setModel]=useState<App['model']>('cascade-local')
  const [bound,setBound]=useState('')
  const models=useApiModels(session,model==='cascade-api')
  const validBinding=model!=='cascade-api'||!!models.data?.some(m=>m.id===bound)
  const [description,setDescription]=useState('')
  const [expiry,setExpiry]=useState('')
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const creating=route==='/apps/create'
  const id=creating?'':route.split('/')[2]||''
  const [managedId,setManagedId]=useState<string>()
  const tab=route.split('/')[3]||''
  const showKeys=tab==='keys'
  const showLogs=tab==='logs'
  const list=useQuery({queryKey:['apps',session.user.id],queryFn:()=>request<App[]>(root)})
  const current=list.data?.find(a=>a.id===id)
  const managed=list.data?.find(a=>a.id===managedId)
  const keys=useQuery({queryKey:['keys',session.user.id,id],enabled:!!current&&showKeys,
    queryFn:()=>request<Key[]>(root+'/'+id+'/keys'),refetchInterval:60000})
  const mcpGrants=useQuery({queryKey:['app-mcp',session.user.id,id],enabled:!!current&&showKeys,
    queryFn:()=>request<ApiResponse<'/api/me/apps/{aid}/mcp'>>(root+'/'+id+'/mcp'),refetchInterval:30000})
  useEffect(()=>{
    setIssued(undefined);setOperation(undefined);setManagedId(undefined);setError('');setName('');setDescription('');setModel('cascade-local');setBound('')
  },[route])
  function open(op:Operation,a?:App,k?:Key){
    setOperation(op);setTarget(a);setKey(k);setError('')
    setName(k?.name ?? (a && op!=='issue' ? a.name : ''))
    setDescription(a?.description||'');setModel(a?.model||'cascade-local')
    const date=k?.expires_at?new Date(k.expires_at):null
    setExpiry(date?new Date(date.getTime()-date.getTimezoneOffset()*60000).toISOString().slice(0,16):'')
  }
  function refresh(){
    void queries.invalidateQueries({queryKey:['apps',session.user.id]})
    void queries.invalidateQueries({queryKey:['keys',session.user.id]})
  }
  async function submit(){
    if(busy||(!operation&&!creating)||(creating&&(!name.trim()||!validBinding)))return
    const csrf=session.csrf
    const url=root+'/'+target?.id
    const spec={name:name.trim(),description:description.trim(),model,...(creating&&model==='cascade-api'?{provider_model_id:bound}:{})} satisfies ApiBody<'/api/me/apps','post'>
    setError('')
    setBusy(true)
    try{
      if(creating||operation==='create'){
        const app=await request<App>(root,csrf,spec,'POST')
        setQuery('');setModeFilter('')
        queries.setQueryData<App[]>(['apps',session.user.id],old=>[...(old||[]),app])
        if(getPath()==='/apps/create')navigate(address(app.id))
      }else if(target){
        if(operation==='edit'||operation==='toggle'){
          await request<App>(url,csrf,{...spec,version:target.version,
            enabled:operation==='toggle'?!target.enabled:target.enabled},'PATCH')
        }else if(operation==='delete'){
          await request(url+'?version='+target.version,csrf,undefined,'DELETE')
          navigate('/apps')
        }else if(operation==='revoke'){
          await request(url+'/keys/'+key?.id+'/revoke',csrf)
        }else{
          const path=url+'/keys'+(key?'/'+key.id+'/rotate':'')
          const result=await request<Issued>(path,csrf,{name:name.trim(),
            expires_at:expiry?new Date(expiry).toISOString():null} satisfies ApiBody<'/api/me/apps/{app_id}/keys','post'>,'POST')
          setIssued(result)
        }
      }
      setOperation(undefined)
    }catch(e){setError(e instanceof Error?e.message:'操作失败，请重试。')}
    finally{setBusy(false);refresh()}
  }
  const visible=list.data?.filter(a=>(!modeFilter||a.model===modeFilter)&&(a.name+' '+a.id).toLowerCase().includes(query.trim().toLowerCase()))
  const editing=operation==='create'||operation==='edit'
  const issuing=operation==='issue'||operation==='rotate'
  const title=operation==='toggle'&&!target?.enabled?'启用应用':operation?titles[operation]:''
  const toggle=(a:App)=><Button icon={<Icon name="Power"/>} disabled={busy} onClick={()=>open('toggle',a)}>{a.enabled?'停用':'启用'}</Button>
  const state=(a:App)=><span className={'state '+(a.enabled?'active':'')}>{a.enabled?'已启用':'已停用'}</span>
  const sample='Authorization: Bearer ${OMNIDUPLEX_API_KEY}'
  const endpoint=new URL(location.origin)
  endpoint.protocol=location.protocol==='https:'?'wss:':'ws:'
  const canConnect=current!==undefined&&canConnectApp(current)
  const example=quickstart.replace('ws://localhost:8145',endpoint.origin)
    .replaceAll('cascade-local',current?.model??'cascade-local')
  return <>
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="读取应用失败" action={<Button onClick={()=>list.refetch()}>重试</Button>}/>:
    creating?<><div className="title"><h1>创建应用</h1><Button href="/apps" icon={<Icon name="ArrowLeft"/>}>返回列表</Button></div>
      <div className="appSplit"><section className="panel"><h2>基本信息</h2><form className="appForm" onSubmit={e=>{e.preventDefault();if(name.trim())void submit()}}>
        <label>应用名称<Input autoFocus required value={name} maxLength={24} placeholder="例如，智能客服" onChange={e=>setName(e.target.value)}/></label>
        <label>用途说明<Input value={description} maxLength={80} placeholder="选填" onChange={e=>setDescription(e.target.value)}/></label>
        <label>推理模式<Select aria-label="推理模式" value={model} onChange={setModel} options={Object.entries(appModes).map(([value,label])=>({value,label}))}/></label>
        {model==='cascade-api'?<><Notice>仅显示已启用且具有服务端路由的外部语言模型。</Notice><label>外部语言模型<Select aria-label="外部语言模型" value={bound||undefined} loading={models.isFetching} placeholder="选择外部语言模型" options={apiOptions(models.data)} onChange={setBound}/></label>{models.error?<Alert type="error" message="模型目录读取失败"/>:!models.isPending&&!models.data?.length?<Notice>暂无可用模型，请联系管理员。</Notice>:null}</>:<Notice>{model==='cascade-local'?'本地级联使用服务端配置的模型，无需选择外部模型。':model==='aura'?'AURA 2 连接已运行的 AURA Stage 服务，支持语音与文本。':'端到端模式由独立实例提供，实时网关暂未开放。'}</Notice>}
        {error&&<Alert type="error" message={error}/>}
        <div className="appFormActions"><Button type="primary" htmlType="submit" loading={busy} disabled={!name.trim()||!validBinding} icon={<Icon name="Check" size={16}/>}>创建应用</Button></div>
      </form></section><section className="panel"><h2>接入步骤</h2><div className="appSteps">{['绑定一种推理模式','配置会话和工具','在应用内创建密钥','通过 WebSocket 接入'].map((step,i)=><div key={step}>{'0'+(i+1)}　{step}</div>)}</div><Notice>创建应用不会启动新的推理实例。浏览器在线调试无需创建长期密钥。</Notice></section></div></>:
    !id?<>{!list.data?.length?<><h1>我的应用</h1><section className="panel appOnboarding">
      <div><h1>开始第一次通话</h1><p>创建应用并选择推理模式，就能在 Playground 测试语音对话。浏览器调试无需 API 密钥。</p>
      <Button type="primary" icon={<Icon name="Plus"/>} href="/apps/create">创建应用</Button></div>
      <div className="appOnboardingWave" aria-hidden="true" dangerouslySetInnerHTML={{__html:wave}}/>
    </section></>:<>
      <div className="title"><div><h1>我的应用</h1><p>选择推理模式、授权工具和管理密钥。停用应用会断开当前会话。</p></div><Button type="primary" icon={<Icon name="Plus"/>} href="/apps/create">创建应用</Button></div>
      <div className="title"><div className="filters appFilters"><Input allowClear prefix={<Icon name="Search"/>} placeholder="搜索应用名称或 App ID" aria-label="搜索应用" value={query} onChange={e=>setQuery(e.target.value)}/>
        <Select aria-label="推理模式筛选" value={modeFilter} onChange={setModeFilter} options={[{value:'',label:'全部模式'},...Object.entries(appModes).map(([value,label])=>({value,label}))]}/></div><small>共 {visible?.length||0} 个应用</small></div>
      {visible?.length?<div className="appGrid appTiles">{visible.map(a=>
        <article className="panel appCard" key={a.id}>
          <div className="title"><div className="identity"><i><Icon name="Blocks" size={24}/></i><div><h2><a href={address(a.id)} onClick={followLink}>{a.name}</a></h2><small>{a.id}</small></div></div>
            <Button type="text" aria-label={'管理应用 '+a.name} icon={<Icon name="Ellipsis"/>} onClick={()=>setManagedId(a.id)}/></div>
          <div className="title"><Tag>{appModes[a.model]}</Tag>{state(a)}</div>
          <div className="appModel"><Icon name="BrainCircuit" size={16}/>{a.model}</div>
          <div className="appFacts"><div><small>今日会话</small><b title="尚未接入统计">—</b></div><div><small>云端工具</small><b title="已授权且目录可用的工具">{a.mcp_tool_count??"—"}</b></div><div><small>有效密钥</small><b>{a.active_keys}</b></div></div>
          <div className="title appCardActions"><Button type="link" href={address(a.id)} icon={<Icon name="ArrowUpRight" size={16}/>}>应用详情</Button><div className="tools">{toggle(a)}{a.enabled&&canConnectApp(a)&&<Button href={'/playground/'+a.id} icon={<Icon name="Mic"/>}>调试</Button>}</div></div>
        </article>)}</div>:<section className="panel"><Empty description="没有匹配的应用"/><Button onClick={()=>{setQuery('');setModeFilter('')}}>清除筛选</Button></section>}
      </>}</>:!current?<section className="panel"><Empty description={list.isFetching?'正在读取应用':'应用不存在或无权访问'}/><Button href="/apps">返回我的应用</Button></section>:
    <>
      <section className="panel appHead">
        <div className="title"><div className="identity appHeadIdentity"><i><Icon name="Blocks" size={24}/></i><div>
          <div className="tools"><Select aria-label="切换应用" variant="borderless" value={current.id} options={(list.data||[]).map(a=>({value:a.id,label:a.name}))} onChange={(value:string)=>{navigate(tabAddress(value,tab))}}/>{state(current)}</div>
          <small>{current.id}　·　{appModes[current.model]}</small></div></div>
          <div className="tools"><Button icon={<Icon name="Settings2"/>} onClick={()=>setManagedId(current.id)}>管理</Button>
          {canConnect&&current.enabled&&<Button type="primary" href={'/playground/'+current.id} icon={<Icon name="Mic"/>}>在线调试</Button>}</div>
        </div>
        <nav className="appNav" aria-label="应用详情">{appTabs.map(([value,label])=><a key={value} href={tabAddress(current.id,value)} onClick={followLink} aria-current={tab===value?'page':undefined}>{label}</a>)}</nav>
      </section>
      {!current.enabled&&<Alert type="warning" message="应用已停用，无法创建或轮换密钥。已有密钥仍可吊销。"/>}
      {tab==='model'?<ModelConfiguration key={current.id+':'+current.version} app={current} session={session}/>:tab==='defaults'?<SessionDefaultsPanel key={current.id+':'+current.model} session={session} appId={current.id} model={current.model}/>:tab==='tools'?<AppMcpPanel key={current.id} session={session} appId={current.id} model={current.model}/>:showLogs?<SessionLogs key={id} appId={id} userId={session.user.id}/>:showKeys?<section className="panel">
        <div className="title"><h2>应用密钥</h2>
          <Button type="primary" icon={<Icon name="Plus"/>} disabled={!current.enabled||busy} onClick={()=>open('issue',current)}>创建密钥</Button></div>
        <Notice>仅能调用当前应用。原文只在创建时展示一次，列表只显示前缀。请保存在服务端，勿写入浏览器代码。</Notice>
        {!canConnect&&<Alert type="warning" message={current.model==='cascade-api'?'请先在模型配置中绑定可用的外部语言模型。':'实时网关暂未开放此推理模式。'}/>}
        {keys.isPending?<Spin/>:keys.error?<Alert type="error" message="读取密钥失败" action={<Button onClick={()=>keys.refetch()}>重试</Button>}/>:
          <KeyList key={id} rows={keys.data} app={current} busy={busy} open={open} tools={mcpGrants.data?.tools.filter(t=>t.selected&&t.available).map(t=>t.name)}/>}
      </section>:tab!==''?<section className="panel"><Empty description="找不到此页面"/><Button href={address(current.id)}>返回快速接入</Button></section>:<div className="appSplit">
        <section className="panel"><h2>快速接入</h2>
          {canConnect?<>
            <p>在服务端运行 <code>python -m pip install websockets==16.0</code>，将本应用的密钥存入环境变量 <code>OMNIDUPLEX_API_KEY</code>。把示例保存为 <code>demo.py</code>，运行 <code>python demo.py</code> 查看一轮文本回复。</p>
          </>:<p>{current.model==='cascade-api'?'请先在模型配置中绑定可用的外部语言模型。':'实时网关暂未开放此推理模式。'}</p>}
          <div className="tools">{canConnect&&<>
            <Copy value={example} label="复制示例"/></>}
          <Button href={address(id)+'/keys'} icon={<Icon name="KeyRound"/>}>管理密钥</Button></div>
          {canConnect&&<pre className="snippet" tabIndex={0} aria-label="Python 接入示例">{example}</pre>}
        </section>
        <section className="panel"><h2>应用信息</h2><dl><dt>App ID</dt><dd>{id}</dd>
          <dt>推理模式</dt><dd>{appModes[current.model]}</dd><dt>调用标识</dt><dd>{current.model}</dd>{current.model==='cascade-api'&&<><dt>模型绑定</dt><dd>{current.provider_model_id||'未绑定'}</dd></>}
          <dt>云端工具</dt><dd>{current.mcp_tool_count??'—'} 个 <a href={address(current.id)+'/tools'} onClick={followLink}>管理授权</a></dd><dt>有效密钥</dt><dd>{current.active_keys} 把</dd><dt>用途</dt><dd>{current.description||'未填写'}</dd></dl></section>
      </div>}
    </>}
    <Dialog open={!!managed} title={managed?'管理应用 · '+managed.name:'管理应用'} footer={null} onCancel={()=>setManagedId(undefined)}>
      {managed&&<div className="appForm"><Button icon={<Icon name="ArrowUpRight"/>} href={address(managed.id)} onClick={()=>setManagedId(undefined)}>应用详情</Button><Button onClick={()=>{setManagedId(undefined);open('edit',managed)}}>编辑应用</Button><Button icon={<Icon name="Power"/>} onClick={()=>{setManagedId(undefined);open('toggle',managed)}}>{managed.enabled?'停用应用':'启用应用'}</Button><Button danger onClick={()=>{setManagedId(undefined);open('delete',managed)}}>删除应用</Button></div>}
    </Dialog>
    <Dialog open={!!operation} title={title} danger={operation==='delete'||operation==='revoke'||operation==='rotate'||operation==='toggle'&&target?.enabled}
      okText={title} confirmLoading={busy} okButtonProps={{disabled:(editing||issuing)&&!name.trim()}}
      onOk={submit} onCancel={()=>{if(!busy)setOperation(undefined)}}>
      <div className="appForm">
        {(editing||issuing)&&<label>{editing?'应用名称':'密钥用途'}<Input autoFocus value={name} maxLength={64} onChange={e=>setName(e.target.value)}/></label>}
        {editing&&<><label>应用用途<Input value={description} maxLength={256} onChange={e=>setDescription(e.target.value)}/></label>
          <small>保存修改将断开当前应用的连接。推理模式请在模型配置中修改。</small></>}
        {issuing&&<label>到期时间（本地时间，留空长期有效）<Input type="datetime-local" value={expiry} onChange={e=>setExpiry(e.target.value)}/></label>}
        {operation==='rotate'&&<p>创建成功后立即吊销旧密钥 {key?.prefix}…，使用旧密钥的连接将断开。请及时更新客户端。</p>}
        {operation==='delete'&&<p>永久删除「{target?.name}」及其全部密钥？此操作无法撤销。</p>}
        {operation==='toggle'&&<p>{target?.enabled?'停用后断开当前连接，暂停密钥使用，保留配置。':'启用后将恢复尚未到期且未吊销的密钥。'}</p>}
        {operation==='revoke'&&<p>立即吊销「{key?.name}」的密钥 {key?.prefix}…？使用此密钥的连接将断开。此操作无法撤销。</p>}
        {error&&<Alert type="error" message={error}/>}
      </div>
    </Dialog>
    <Dialog open={!!issued} title="保存应用密钥" footer={null} maskClosable={false} onCancel={()=>setIssued(undefined)}>
      {issued&&<div className="appForm">
        <Alert type="warning" message="请立即保存，关闭后无法再次查看完整密钥。"/>
        {issued.replaced&&<small>旧密钥 {issued.replaced.prefix}… 已于 {formatTime(issued.replaced.revoked_at)} 吊销。</small>}
        <code className="snippet">{issued.secret}</code>
        <Copy value={issued.secret} label="复制密钥"/>
        <small>请求头示例</small><code className="snippet">{sample}</code>
        <Button type="primary" onClick={()=>setIssued(undefined)}>我已保存</Button>
      </div>}
    </Dialog>
  </>
}
