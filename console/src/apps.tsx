import {consoleZone,consoleDateTimeToIso} from './console-time'
import AppMonitor from './app-monitor'
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, CopyButton, Dialog, Drawer, Empty, Icon, Input, Select, Spin, Switch, Tag, Notice, Table, Pagination } from './ui'
import { ApiError, formatTime, queries, request, type Session } from './client'
import { followLink, getPath, navigate } from './router'
import type { Schema, ApiBody, ApiResponse } from './api-contract'
import SessionLogs from './session-logs'
import ConfigurationPanel from './session-defaults'
import { appModes, canConnectApp } from './app-modes'
import { findLlmChoice, llmPlaceholder, selectableLlmChoices, useLlmCatalog } from './llm-catalog'
import { useTtsCatalog } from './tts-settings'
import './apps.css'

type App = Schema['AppView']
type ApiModel=ApiResponse<'/api/me/apps/available-api-asr-models'>[number]
function useApiAsrModels(session:Session,enabled:boolean){
  return useQuery({queryKey:['available-api-asr-models',session.user.id],queryFn:()=>request<ApiModel[]>(root+'/available-api-asr-models'),enabled})
}
const apiOptions=(rows:ApiModel[]|undefined)=>(rows||[]).map(m=>({value:m.id,label:m.provider_name+' / '+m.model_id}))
function LlmChoice({value,onChange,models,apiSpeech}:{value:string;onChange:(value:string)=>void;
  models:ReturnType<typeof useLlmCatalog>;apiSpeech:boolean}){
  const selected=findLlmChoice(models.choices,value||null,apiSpeech)
  const choices=selectableLlmChoices(models.choices,apiSpeech)
  return <><label>语言模型（LLM）<Select aria-label="语言模型（LLM）" value={selected?.id}
    options={choices.map(m=>({value:m.id,label:m.label}))} disabled={!choices.length}
    placeholder={llmPlaceholder(models,value)} loading={models.isFetching} onChange={id=>{
      const choice=choices.find(m=>m.id===id)
      if(choice)onChange(choice.binding_id??'')
    }}/></label>
    {models.isError?<Alert type="error" message="LLM 模型目录读取失败" action={<Button onClick={()=>models.refetch()}>重试</Button>}/>:
      models.isSuccess&&value&&!selected?<small role="alert">原绑定已不可用，请重新选择。</small>:
      models.isSuccess&&!choices.length?<small>请检查全级联服务或供应商配置。</small>:null}</>
}
const asrOptions=(rows:ApiModel[]|undefined)=>[{value:'',label:'本地 ASR · 服务端配置'},...apiOptions(rows)]
function AsrChoice({value,onChange,models}:{value:string;onChange:(value:string)=>void;models:ReturnType<typeof useApiAsrModels>}){
  const options=asrOptions(models.data)
  if(value&&!options.some(o=>o.value===value))options.push({value,label:'当前绑定不可用（请选择可用模型）'})
  return <><label>语音识别（ASR）<Select aria-label="语音识别（ASR）" value={value} options={options}
    loading={models.isFetching} onChange={onChange}/></label>
    {models.isError&&<Alert type="error" message="ASR 模型目录读取失败" action={<Button onClick={()=>models.refetch()}>重试</Button>}/>}
    {value?<Notice>选择远程 ASR 会将提交的语音发送给该供应商。当前为整段转录；失败不会自动回退到本地 ASR。</Notice>:
      <Notice>默认使用本地 ASR，保持原有语音识别路径。</Notice>}</>
}
function refreshProviderReferences(){
  void queries.invalidateQueries({queryKey:['providers']})
  void queries.invalidateQueries({queryKey:['provider-app-references']})
  void queries.invalidateQueries({queryKey:['referenced-app']})
}
type Key = Schema['KeyListItem']
type Issued = Schema['Issued']
type Operation = 'create'|'edit'|'toggle'|'delete'|'issue'|'resetKey'|'disableKey'|'removeKey'
const states = {active:'启用',disabled:'停用',revoked:'已吊销',expired:'已到期'}
const root = '/api/me/apps'
const address = (id:string)=>'/apps/'+id
const appTabs = [
  ['','快速接入'],['model','模型配置'],['defaults','会话配置'],['tools','工具'],['keys','API 密钥'],['monitor','监测'],['logs','日志']
] as const
const tabAddress = (id:string,tab:string)=>address(id)+(tab?'/'+tab:'')
const titles = {create:'创建应用',edit:'编辑应用',toggle:'停用应用',delete:'删除应用',
  issue:'创建 API 密钥',resetKey:'重置 API Key？',disableKey:'停用 API Key？',removeKey:'删除密钥'}

function ReferencedApplication({id,session}:{id:string;session:Session}){
  const detail=useQuery({queryKey:['referenced-app',session.user.id,id],queryFn:()=>request<Schema['ReferencedAppDetail']>('/api/admin/providers/referenced-apps/'+id)})
  return <><div className="title"><div><h1>{detail.data?.name||'引用应用'} · 模型配置</h1><p>供应商引用应用的只读配置</p></div><Button href="/providers" icon={<Icon name="ArrowLeft"/>}>返回模型供应商</Button></div>
    {detail.isPending?<Spin/>:detail.isError?<section className="panel"><Empty description="应用不存在、已解除引用或无权访问"/><Button onClick={()=>detail.refetch()}>重试</Button></section>:
      <section className="panel"><div className="title"><div className="identity"><i><Icon name="Blocks" size={24}/></i><div><h2>{detail.data.name}</h2><small>{detail.data.id}</small></div></div><span className={'state '+(detail.data.enabled?'active':'')}>{detail.data.enabled?'已启用':'已停用'}</span></div>
      <h2>当前生效配置</h2><dl><dt>推理模式</dt><dd>{appModes[detail.data.model]}</dd><dt>服务标识</dt><dd>{detail.data.model}</dd><dt>LLM</dt><dd>{detail.data.llm_model||'尚未绑定'}</dd><dt>ASR</dt><dd>{detail.data.asr_model||'本地 ASR · 服务端配置'}</dd><dt>TTS</dt><dd>{detail.data.tts_model||'服务端默认 TTS'}</dd><dt>应用版本</dt><dd>v{detail.data.version}</dd></dl>
      <Notice>此应用由其他用户管理。仅显示当前引用及模型配置，不开放密钥、工具、会话或修改权限。</Notice></section>}</>
}

function KeyList({rows,app,busy,open,tools,enable}:{rows:Key[],app:App,busy:boolean,tools?:string[],
  enable:(k:Key)=>void,open:(op:'resetKey'|'disableKey'|'removeKey',app:App,key:Key)=>void}){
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
  const [feedback,setFeedback]=useState('')
  const mutable=(k:Key)=>k.status==='active'||k.status==='disabled'
  const badge=(k:Key)=>mutable(k)?<span className="keyControl"><Switch aria-label={'启用 '+k.prefix}
    checked={k.status==='active'} disabled={busy||!app.enabled&&k.status==='disabled'}
    onChange={on=>on?enable(k):open('disableKey',app,k)}/>{states[k.status]}</span>:<span className="state">{states[k.status]}</span>
  const prefix=(k:Key)=><span className="keyControl"><code>{k.prefix}…</code>
    <Button type="text" aria-label="复制 API Key 前缀" title="复制 API Key 前缀" icon={<Icon name="Copy" size={16}/>}
      onClick={async()=>{try{await navigator.clipboard.writeText(k.prefix);setFeedback('已复制 API Key 前缀')}catch{setFeedback('请手动复制前缀')}}}/></span>
  const name=(k:Key)=><Button type="link" className="keyName" onClick={e=>{trigger.current=e.currentTarget;setSelected(k.id)}}>{k.name}</Button>
  const actions=(k:Key)=><div className="tools keyActions">{mutable(k)&&
    <Button type="link" disabled={!app.enabled||busy} onClick={()=>open('resetKey',app,k)}>重置</Button>
    }<Button type="link" danger disabled={busy} onClick={()=>open('removeKey',app,k)}>删除</Button>
  </div>
  return <>
    <div className="filters directory-filters">
      <Input allowClear prefix={<Icon name="Search"/>} placeholder="搜索名称或前缀"
        aria-label="搜索名称或前缀" value={query} onChange={e=>{setQuery(e.target.value);setPage(1)}}/>
      <Select aria-label="密钥状态" value={status} onChange={value=>{setStatus(value);setPage(1)}}
        options={Object.entries({'':'全部状态',...states}).map(([value,label])=>({value,label}))}/>
      {(query||status)&&<Button type="link" onClick={reset}>清除筛选</Button>}
    </div>
    {feedback&&<small role="status">{feedback}</small>}
    {!items.length?<Empty description={query||status?'没有匹配的密钥':'尚未创建密钥'}/>:<>
      <div className="wide"><Table<Key> flat rowKey="id" dataSource={items} pagination={false} columns={[
        {title:'名称',render:(_,k)=>name(k)},
        {title:'API Key',render:(_,k)=>prefix(k)},
        {title:'状态',render:(_,k)=>badge(k)},
        {title:'到期日期',render:(_,k)=>expiry(k)},
        {title:'最近使用',render:(_,k)=>lastUsed(k)},
        {title:'操作',align:'left',render:(_,k)=>actions(k)}
      ]}/></div>
      <div className="narrow keyCards">{items.map(k=><article key={k.id}>
        <div className="title">{name(k)}{badge(k)}</div>
        <dl><dt>API Key</dt><dd>{prefix(k)}</dd>
          <dt>到期日期</dt><dd>{expiry(k)}</dd><dt>最近使用</dt><dd>{lastUsed(k)}</dd></dl>
        <div className="title"><small>操作</small>{actions(k)}</div>
      </article>)}</div>
      <div className="title"><small>共 {visible.length} 条</small><Pagination simple current={currentPage} total={visible.length} pageSize={pageSize} hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div>
    </>}
    <Drawer title="密钥权限与工具" returnFocus={trigger} open={!!detail} onClose={()=>setSelected(undefined)}>
      {detail&&<div className="appForm">
        <dl><dt>名称</dt><dd>{detail.name}</dd>
          <dt>API Key</dt><dd><code>{detail.prefix}…</code></dd>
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

function AppQuickAccess({app,own,wsUrl,llmBinding,ttsBinding,refresh,error}:{app:App;own:boolean;wsUrl:string;
  llmBinding:string;ttsBinding:string;refresh:()=>Promise<{isError:boolean}>;error:boolean}){
  const [status,setStatus]=useState<'idle'|'checking'|'checked'|'error'>('idle')
  const canConnect=canConnectApp(app)
  async function check(){
    setStatus('checking')
    try{setStatus((await refresh()).isError?'error':'checked')}
    catch{setStatus('error')}
  }
  const result=!app.enabled?'请先启用应用':!canConnect?'请检查推理模式与模型绑定':
    !app.active_keys?'请先创建有效密钥':'应用已启用，推理模式支持实时接入，且已有有效密钥。此检查不验证推理连接。'
  return <div className="appSplit appQuickAccess">
    <section className="panel appQuickConnection" aria-labelledby="app-quick-title">
      <div><h2 id="app-quick-title">快速接入</h2><small>连接地址与接入检查</small></div>
      {canConnect?<div className="appQuickEndpoint">
        <strong>Realtime WebSocket 地址</strong><code className="snippet">{wsUrl}</code>
      </div>:<Notice>实时网关暂未开放此推理模式。</Notice>}
      <div className="tools">
        {canConnect&&<CopyButton key={wsUrl} value={wsUrl} label="复制地址"/>}
        <Button icon={<Icon name="ShieldCheck" size={16}/>} type="default" loading={status==='checking'}
          onClick={()=>void check()}>检查接入配置</Button>
      </div>
      {status==='error'||error?<Alert type="error" message="无法读取配置"/>:
        status==='checked'?<div role="status"><Notice>{result}{own&&app.enabled&&canConnect&&!!app.active_keys&&' 可通过在线调试验证推理连接。'}</Notice></div>:null}
      <div className="tools appQuickLinks">
        {own&&<Button href={address(app.id)+'/keys'} icon={<Icon name="KeyRound"/>}>管理密钥</Button>}
        <Button href={'/guide/'+encodeURIComponent(app.id)} icon={<Icon name="BookOpen"/>}>查看接入文档</Button>
      </div>
    </section>
    <section className="panel appQuickInfo" aria-labelledby="app-quick-info">
      <h2 id="app-quick-info">应用信息</h2>
      <dl><dt>App ID</dt><dd><code>{app.id}</code></dd>
        <dt>推理模式</dt><dd>{appModes[app.model]}</dd><dt>调用标识</dt><dd><code>{app.model}</code></dd>
        {app.model==='cascade'&&<><dt>LLM 绑定</dt><dd>{llmBinding}</dd><dt>ASR 绑定</dt><dd>{app.asr_model_id||'本地 ASR'}</dd></>}
        {canConnect&&<><dt>TTS 绑定</dt><dd>{ttsBinding}</dd></>}
        <dt>云端工具</dt><dd>{app.mcp_tool_count??'—'} 个 <a href={address(app.id)+'/tools'} onClick={followLink}>管理授权</a></dd>
        <dt>有效密钥</dt><dd>{app.active_keys} 把</dd><dt>用途</dt><dd>{app.description||'未填写'}</dd>
      </dl>
    </section>
  </div>
}

export default function Apps({session,route}:{session:Session;route:string}){
  const [query,setQuery]=useState('')
  const [modeFilter,setModeFilter]=useState('')
  const [operation,setOperation]=useState<Operation>()
  const [target,setTarget]=useState<App>()
  const [key,setKey]=useState<Key>()
  const [issued,setIssued]=useState<Issued>()
  const [name,setName]=useState('')
  const [model,setModel]=useState<App['model']>('cascade')
  const [bound,setBound]=useState('')
  const models=useLlmCatalog(session.user.id,model==='cascade')
  const [asr,setAsr]=useState('')
  const asrs=useApiAsrModels(session,model==='cascade')
  const validBinding=model!=='cascade'||(!models.isPending&&(!bound||!!findLlmChoice(models.choices,bound))&&(!asr||!asrs.isError&&!!asrs.data?.some(m=>m.id===asr)))
  const [description,setDescription]=useState('')
  const [expiry,setExpiry]=useState('')
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const creating=route==='/apps/create'
  const id=creating?'':route.split('/')[2]||''
  const [managedId,setManagedId]=useState<string>()
  const tab=route.split('/')[3]||''
  const list=useQuery({queryKey:['apps',session.user.id],queryFn:()=>request<App[]>(root)})
  const current=list.data?.find(a=>a.id===id)
  const ttsCatalog=useTtsCatalog(session.user.id,tab===''&&Boolean(current?.tts_model_id),current?.tts_model_id?current.id:undefined)
  const owns=(app:App)=>app.owner_id==null||app.owner_id===session.user.id
  const own=!!current&&owns(current)
  const showKeys=own&&tab==='keys'
  const showLogs=!!current&&tab==='logs'
  const managed=list.data?.find(a=>a.id===managedId)
  const apiSpeech=!!(asr||target?.model===model&&operation==='edit'&&target?.tts_model_id)
  const keys=useQuery({queryKey:['keys',session.user.id,id],enabled:!!current&&showKeys,
    queryFn:()=>request<Key[]>(root+'/'+id+'/keys'),refetchInterval:60000})
  const mcpGrants=useQuery({queryKey:['app-mcp',session.user.id,id],enabled:!!current&&showKeys,
    queryFn:()=>request<ApiResponse<'/api/me/apps/{aid}/mcp'>>(root+'/'+id+'/mcp'),refetchInterval:30000})
  useEffect(()=>{
    setIssued(undefined);setOperation(undefined);setManagedId(undefined);setError('');setName('');setDescription('');setModel('cascade');setBound('');setAsr('')
  },[route])
  function open(op:Operation,a?:App,k?:Key){
    setOperation(op);setTarget(a);setKey(k);setError('')
    setName(k?.name ?? (a && op!=='issue' ? a.name : ''))
    setDescription(a?.description||'');setBound(a?.provider_model_id||'');setAsr(a?.asr_model_id||'');setModel(a?.model||'cascade')
    setExpiry('')
  }
  async function enable(k:Key){
    setBusy(true);setError('')
    try{await request(root+'/'+id+'/keys/'+k.id,session.csrf,{enabled:true},'PATCH')}
    catch(e){setError(e instanceof Error?e.message:'启用失败')}
    finally{setBusy(false);refresh()}
  }
  function refresh(){
    void queries.invalidateQueries({queryKey:['apps',session.user.id]})
    void queries.invalidateQueries({queryKey:['keys',session.user.id]})
    refreshProviderReferences()
  }
  async function submit(){
    if(busy||(!operation&&!creating)||(creating&&(!name.trim()||!validBinding))||(operation==='edit'&&!validBinding))return
    const csrf=session.csrf
    const url=root+'/'+target?.id
    const spec={name:name.trim(),description:description.trim(),model,...(creating&&model==='cascade'?{provider_model_id:bound||null,asr_model_id:asr||null}:{})} satisfies ApiBody<'/api/me/apps','post'>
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
          const bindings=operation==='edit'&&model==='cascade'?{
            ...(target.model!==model||bound!==(target.provider_model_id??'')?{provider_model_id:bound||null}:{}),
            ...(target.model!==model||asr!==(target.asr_model_id??'')?{asr_model_id:asr||null}:{})
          }:{}
          await request<App>(url,csrf,{...spec,...bindings,version:target.version,
            enabled:operation==='toggle'?!target.enabled:target.enabled},'PATCH')
          if('provider_model_id' in bindings)void queries.invalidateQueries({queryKey:['app-defaults',session.user.id,target.id]})
        }else if(operation==='delete'){
          await request(url+'?version='+target.version,csrf,undefined,'DELETE')
          navigate('/apps')
        }else if(operation==='removeKey'&&key){
          await request(url+'/keys/'+key.id,csrf,undefined,'DELETE')
        }else if(operation==='disableKey'){
          await request(url+'/keys/'+key?.id,csrf,{enabled:false},'PATCH')
        }else{
          const result=key?await request<Issued>(url+'/keys/'+key.id+'/reset',csrf,undefined,'POST'):
            await request<Issued>(url+'/keys',csrf,{name:name.trim(),
              expires_at:expiry?consoleDateTimeToIso(expiry,session.time_zone):null} satisfies ApiBody<'/api/me/apps/{app_id}/keys','post'>,'POST')
          setIssued(result)
        }
      }
      setOperation(undefined)
    }catch(e){setError(e instanceof Error?e.message:'操作失败，请重试。')}
    finally{setBusy(false);refresh()}
  }
  const visible=list.data?.filter(a=>(!modeFilter||a.model===modeFilter)&&(a.name+' '+a.id).toLowerCase().includes(query.trim().toLowerCase()))
  const editing=operation==='create'||operation==='edit'
  const issuing=operation==='issue'
  const title=operation==='toggle'&&!target?.enabled?'启用应用':operation?titles[operation]:''
  const toggle=(a:App)=><Button icon={<Icon name="Power"/>} disabled={busy} onClick={()=>open('toggle',a)}>{a.enabled?'停用':'启用'}</Button>
  const state=(a:App)=><span className={'state '+(a.enabled?'active':'')}>{a.enabled?'已启用':'已停用'}</span>
  const sample='Authorization: Bearer ${OMNIDUPLEX_API_KEY}'
  const endpoint=new URL(location.origin)
  endpoint.protocol=location.protocol==='https:'?'wss:':'ws:'
  const canConnect=current!==undefined&&canConnectApp(current)
  const ttsModel=ttsCatalog.data?.find(item=>item.id===current?.tts_model_id)
  const ttsBinding=ttsModel?ttsModel.provider_name+' / '+ttsModel.model_id:
    !current?.tts_model_id?'本地 TTS':ttsCatalog.isPending?'读取中…':ttsCatalog.isError?'无法读取绑定':'当前绑定不可用'
  const wsUrl=endpoint.origin+'/v1/realtime?model='+current?.model
  // Keep retry available after transient failures, but never display cached app details after a denial.
  const transientReadFailure=list.error instanceof TypeError||list.error instanceof ApiError&&list.error.status>=500
  const showQuickReadError=!!current&&tab===''&&transientReadFailure
  return <>
    {list.isPending?<Spin/>:list.error&&!showQuickReadError?<><h1>{id||creating?'应用':'我的应用'}</h1><section className="panel appListState" role="alert">
      <span className="appListStateIcon"><Icon name="CloudOff" size={24}/></span><h2>未能加载应用列表</h2>
      <p>读取应用列表失败。请检查网络后重试。</p>
      <Button type="primary" loading={list.isFetching} icon={<Icon name="RotateCcw"/>} onClick={()=>list.refetch()}>重新加载</Button>
    </section></>:
    creating?<><div className="title"><h1>创建应用</h1><Button href="/apps" icon={<Icon name="ArrowLeft"/>}>返回列表</Button></div>
      <div className="appSplit appCreateSplit"><section className="panel appCreateInfo"><h2>基本信息</h2><form className="appForm" onSubmit={e=>{e.preventDefault();if(name.trim())void submit()}}>
        <label>应用名称<Input required value={name} maxLength={24} placeholder="例如，智能客服" onChange={e=>setName(e.target.value)}/></label>
        <label>用途说明<Input value={description} maxLength={80} placeholder="选填" onChange={e=>setDescription(e.target.value)}/></label>
        <label>推理模式<Select aria-label="推理模式" value={model} onChange={setModel} options={Object.entries(appModes).map(([value,label])=>({value,label}))}/></label>
        {model==='cascade'?<><LlmChoice value={bound} onChange={setBound} models={models} apiSpeech={!!asr}/><AsrChoice value={asr} onChange={setAsr} models={asrs}/></>:<Notice>{model==='aura'?'AURA 2 连接已运行的 AURA Stage 服务，支持语音与文本。':'端到端模式由独立实例提供，实时网关暂未开放。'}</Notice>}
        {error&&<Alert type="error" message={error}/>}
        <div className="appFormActions"><Button type="primary" htmlType="submit" loading={busy} disabled={!name.trim()||!validBinding} icon={<Icon name="Check" size={16}/>}>创建应用</Button></div>
      </form></section><section className="panel"><h2>接入步骤</h2><div className="appSteps">{['绑定一种推理模式','配置会话和工具','在应用内创建密钥','通过 WebSocket 接入'].map((step,i)=><div key={step}>{'0'+(i+1)}　{step}</div>)}</div><Notice>创建应用不会启动新的推理实例。浏览器在线调试无需创建长期密钥。</Notice></section></div></>:
    !id?<>{!list.data?.length?<><h1>我的应用</h1><section className="panel appListState">
      <span className="appListStateIcon"><Icon name="Blocks" size={24}/></span><h2>创建第一个应用</h2>
      <p>选择推理服务后，就可以调试对话并创建应用密钥。</p>
      <Button type="primary" icon={<Icon name="Plus"/>} href="/apps/create">创建应用</Button>
    </section></>:<>
      <div className="title"><div><h1>应用</h1><p>所有已启用用户均可查看和编辑应用配置。保存后对所有用户生效。</p></div><Button type="primary" icon={<Icon name="Plus"/>} href="/apps/create">创建应用</Button></div>
      <div className="title appFiltersBar"><div className="filters appFilters"><Input allowClear prefix={<Icon name="Search"/>} placeholder="搜索应用名称或 App ID" aria-label="搜索应用" value={query} onChange={e=>setQuery(e.target.value)}/>
        <Select aria-label="推理模式筛选" value={modeFilter} onChange={setModeFilter} options={[{value:'',label:'全部模式'},...Object.entries(appModes).map(([value,label])=>({value,label}))]}/></div><small>共 {visible?.length||0} 个应用</small></div>
      {visible?.length?<div className="appGrid appTiles">{visible.map(a=>
        <article className="panel appCard od-card-entry" key={a.id}>
          <div className="title"><div className="identity"><i><Icon name="Blocks" size={24}/></i><h2><a className="od-card-link" href={address(a.id)} onClick={followLink}>{a.name}</a></h2></div>
            <Button type="text" aria-label={'管理应用 '+a.name} icon={<Icon name="Ellipsis"/>} onClick={()=>setManagedId(a.id)}/></div>
          <div className="title"><Tag>{appModes[a.model]}</Tag><small>创建者 · {owns(a)?'我':a.creator}</small>{state(a)}</div>
          <div className="appModel"><Icon name="BrainCircuit" size={16}/>{a.model}</div>
          <div className="appFacts"><div><small>今日会话</small><b title="尚未接入统计">—</b></div><div><small>云端工具</small><b title="已授权且目录可用的工具">{a.mcp_tool_count??"—"}</b></div><div><small>有效密钥</small><b>{a.active_keys}</b></div></div>
          <div className="title appCardActions"><Button type="link" href={address(a.id)} icon={<Icon name="ArrowUpRight" size={16}/>}>应用详情</Button><div className="tools">{owns(a)?toggle(a):<Button href={address(a.id)+'/model'}>编辑配置</Button>}{owns(a)&&a.enabled&&canConnectApp(a)&&<Button href={'/playground/'+a.id} icon={<Icon name="Mic"/>}>调试</Button>}</div></div>
        </article>)}</div>:<section className="panel"><Empty description="没有匹配的应用"/><Button onClick={()=>{setQuery('');setModeFilter('')}}>清除筛选</Button></section>}
      </>}</>:!current?(session.user.role==='admin'&&tab==='model'?<ReferencedApplication key={id} id={id} session={session}/>:<section className="panel"><Empty description={list.isFetching?'正在读取应用':'应用不存在或无权访问'}/><Button href="/apps">返回应用</Button></section>):
    <>
      <section className="panel appHead">
        <div className="title"><div className="identity appHeadIdentity"><i><Icon name="Blocks" size={24}/></i><div>
          <div className="tools"><Select aria-label="切换应用" variant="borderless" value={current.id} options={(list.data||[]).map(a=>({value:a.id,label:a.name}))} onChange={(value:string)=>{navigate(tabAddress(value,tab))}}/>{state(current)}</div>
          <small>{current.id}　·　{appModes[current.model]}　·　v{current.version}</small></div></div>
          <div className="tools"><Button icon={<Icon name="Settings2"/>} onClick={()=>setManagedId(current.id)}>管理</Button>
          {!own&&<Tag>创建者 · {current.creator}</Tag>}{own&&canConnect&&current.enabled&&<Button type="primary" href={'/playground/'+current.id} icon={<Icon name="Mic"/>}>在线调试</Button>}</div>
        </div>
        <nav className="appNav" aria-label="应用详情">{appTabs.filter(([value])=>own||value!=='keys').map(([value,label])=><a key={value} href={tabAddress(current.id,value)} onClick={followLink} aria-current={tab===value?'page':undefined}>{label}</a>)}</nav>
      </section>
      {!current.enabled&&<Alert type="warning" message="应用已停用，无法创建、启用或重置密钥。已有密钥仍可停用。"/>}
      <ConfigurationPanel key={current.id} session={session} app={current} tab={tab}/>
      {['model','defaults','tools'].includes(tab)?null:tab==='monitor'?<AppMonitor key={id} appId={id} session={session}/>:showLogs?<SessionLogs key={id} appId={id} userId={session.user.id} ownApp={own}/>:showKeys?<section className="panel">
        <div className="title"><h2>应用密钥</h2>
          <Button type="primary" icon={<Icon name="Plus"/>} disabled={!current.enabled||busy} onClick={()=>open('issue',current)}>创建密钥</Button></div>
        <Notice>仅能调用当前应用。完整密钥只在创建或重置时展示一次，列表只能复制前缀。请保存在服务端，勿写入浏览器代码。</Notice>
        {!canConnect&&<Alert type="warning" message="实时网关暂未开放此推理模式。"/>}
        {!operation&&error&&<Alert type="error" message={error}/>}
        {keys.isPending?<Spin/>:keys.error?<Alert type="error" message="读取密钥失败" action={<Button onClick={()=>keys.refetch()}>重试</Button>}/>:
          <KeyList enable={enable} key={id} rows={keys.data} app={current} busy={busy} open={open} tools={mcpGrants.data?.tools.filter(t=>t.selected&&t.available).map(t=>t.name)}/>}
      </section>:tab!==''?<section className="panel"><Empty description="找不到此页面"/><Button href={address(current.id)}>返回快速接入</Button></section>:<AppQuickAccess key={current.id} app={current} own={own} wsUrl={wsUrl}
        llmBinding={findLlmChoice(models.choices,current.provider_model_id??null,!!(current.asr_model_id||current.tts_model_id))?.label
          ??llmPlaceholder(models,current.provider_model_id)} ttsBinding={ttsBinding} refresh={()=>list.refetch()} error={list.isRefetchError}/>}
    </>}
    <Dialog open={!!managed} title={managed?'管理应用 · '+managed.name:'管理应用'} footer={null} onCancel={()=>setManagedId(undefined)}>
      {managed&&<div className="appForm"><Button icon={<Icon name="ArrowUpRight"/>} href={address(managed.id)} onClick={()=>setManagedId(undefined)}>应用详情</Button><Button onClick={()=>{setManagedId(undefined);open('edit',managed)}}>编辑应用</Button>{owns(managed)&&<><Button icon={<Icon name="Power"/>} onClick={()=>{setManagedId(undefined);open('toggle',managed)}}>{managed.enabled?'停用应用':'启用应用'}</Button><Button danger onClick={()=>{setManagedId(undefined);open('delete',managed)}}>删除应用</Button></>}</div>}
    </Dialog>
    <Dialog open={!!operation} title={title} danger={operation==='removeKey'||operation==='delete'||operation==='disableKey'||operation==='resetKey'||operation==='toggle'&&target?.enabled}
      okText={operation==='resetKey'?'确认重置':operation==='disableKey'?'确认停用':title} confirmLoading={busy} okButtonProps={{disabled:(editing||issuing)&&!name.trim()||editing&&!validBinding}}
      onOk={submit} onCancel={()=>{if(!busy)setOperation(undefined)}}>
      <div className="appForm">
        {(editing||issuing)&&<label>{editing?'应用名称':'名称'}<Input autoFocus value={name} maxLength={64} onChange={e=>setName(e.target.value)}/></label>}
        {editing&&<><label>应用用途<Input value={description} maxLength={256} onChange={e=>setDescription(e.target.value)}/></label>
          <label>推理模式<Select value={model} onChange={setModel} options={Object.entries(appModes).map(([value,label])=>({value,label}))}/></label>
          {model==='cascade'&&<><LlmChoice value={bound} onChange={setBound} models={models} apiSpeech={apiSpeech}/><AsrChoice value={asr} onChange={setAsr} models={asrs}/></>}
          <small>保存修改将断开当前应用的连接。切换模式前请先保存配置草稿。</small></>}
        {issuing&&<label>到期时间（{consoleZone(session.time_zone).label}，留空长期有效）<Input type="datetime-local" value={expiry} onChange={e=>setExpiry(e.target.value)}/></label>}
        {operation==='resetKey'&&<p>重置后立即吊销旧密钥 {key?.prefix}…，使用旧密钥的连接将断开。新密钥保留原名称、状态和到期时间，只显示一次。</p>}
        {operation==='delete'&&<p>永久删除「{target?.name}」及其全部密钥？此操作无法撤销。</p>}
        {operation==='toggle'&&<p>{target?.enabled?'停用后断开当前连接，暂停密钥使用，保留配置。':'启用后将恢复未停用、未到期且未吊销的密钥。'}</p>}
        {operation==='removeKey'&&<><p>永久删除「{key?.name}」的密钥 {key?.prefix}…？</p>
          {key?.status==='active'&&<p>删除后密钥立即失效，依赖此密钥的客户端需要更换凭据。</p>}<Notice>立即生效，无法撤销。历史会话与审计记录将保留。</Notice></>}
        {operation==='disableKey'&&<p>停用「{key?.name}」的密钥 {key?.prefix}…？使用此密钥的连接将断开。可在列表重新启用。</p>}
        {error&&<Alert type="error" message={error}/>}
      </div>
    </Dialog>
    <Dialog open={!!issued} title="保存应用密钥" footer={null} maskClosable={false} onCancel={()=>setIssued(undefined)}>
      {issued&&<div className="appForm">
        <Alert type="warning" message="请立即保存，关闭后无法再次查看完整密钥。"/>
        {issued.replaced&&<small>旧密钥 {issued.replaced.prefix}… 已于 {formatTime(issued.replaced.revoked_at)} 吊销。</small>}
        <code className="snippet">{issued.secret}</code>
        <CopyButton value={issued.secret} label="复制完整 API Key"/>
        <small>请求头示例</small><code className="snippet">{sample}</code>
        <Button type="primary" onClick={()=>setIssued(undefined)}>我已保存</Button>
      </div>}
    </Dialog>
  </>
}
