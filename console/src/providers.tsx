import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Empty, Icon, Input, Notice, Pagination, Popover, Select, Spin, Switch, Table, Tag } from './ui'
import { queries, request, type Session } from './client'
import { followLink } from './router'
import './providers.css'
import { containsMask, maskedApiKey } from './credential-preview'
import { pendingPreset, presetFor, withProviderPresets } from './provider-presets'
import type { ApiBody, ApiResponse, Schema } from './api-contract'

type Catalog=ApiResponse<'/api/admin/providers'>
type Provider=Catalog['providers'][number]
type Model=Provider['models'][number]
type Kind=Model['kind']
type Editor={type:'provider';provider?:Provider;preset?:NonNullable<ReturnType<typeof pendingPreset>>}
  |{type:'model';provider:Provider}|{type:'disable';provider:Provider;model?:Model}|{type:'import';provider:Provider}
const root='/api/admin/providers'
const kinds={llm:'LLM',asr:'ASR'}
const status=(p:Provider)=>!p.configured?'未配置':p.enabled?'已启用':'已停用'

function ProviderLogo({name}:{name:string}){
  const logo=presetFor(name)?.logo
  const [failed,setFailed]=useState('')
  return <span className="providerLogo" aria-hidden="true">{logo&&failed!==logo?<img src={logo} alt="" onError={()=>setFailed(logo)}/>:<Icon name="Cloud"/>}</span>
}

function Balance({provider,session}:{provider:Provider;session:Session}){
  const supported=presetFor(provider.name)?.id==='deepseek'
  const configured=supported&&provider.configured&&!!provider.has_api_key&&!provider.connection_ref
  const balance=useQuery({
    queryKey:['provider-balance',session.user.id,provider.id,provider.version],
    queryFn:({signal})=>request<Schema['ProviderBalanceView']>(root+'/'+provider.id+'/balance',undefined,undefined,undefined,signal),
    enabled:configured,staleTime:Infinity,refetchOnWindowFocus:false,refetchOnReconnect:false
  })
  if(!supported||balance.data?.status==='unsupported')return null
  const amounts=balance.data?.status==='available'?balance.data.balances:[]
  const value=!configured?'未配置':balance.isFetching?'刷新中…':balance.isError||balance.data?.status==='error'?'查询失败':
    balance.data?.status==='stale'?'待刷新':balance.data?.status==='unconfigured'?'未配置':
    amounts.length?amounts.map(b=>(b.currency==='CNY'?'¥ ':'$ ')+b.total_balance).join(' / '):'未查询'
  return <div className="providerBalance" aria-busy={balance.isFetching}>
    <small>账户余额</small><strong className={amounts.length&&!balance.isFetching&&!balance.isError?'providerBalanceAmount':''} aria-live="polite">{value}</strong>
    <Button type="text" className="providerBalanceRefresh" aria-label="刷新账户余额" title="刷新账户余额" icon={<Icon name="RotateCcw" size={16}/>} loading={balance.isFetching} disabled={!configured||balance.isFetching} onClick={()=>void balance.refetch()}/>
  </div>
}

function AppReferences({provider,model,session}:{provider:Provider;model:Model;session:Session}){
  const [open,setOpen]=useState(false)
  const [page,setPage]=useState(1)
  const trigger=useRef<HTMLSpanElement>(null)
  const content=useRef<HTMLDivElement>(null)
  const count=model.app_count
  const list=useQuery({
    queryKey:['provider-app-references',session.user.id,provider.id,model.id,page],
    queryFn:({signal})=>request<Schema['ProviderAppReferences']>(root+'/'+provider.id+'/models/'+model.id+'/apps?page='+page,undefined,undefined,undefined,signal),
    enabled:open&&!!count,staleTime:0
  })
  function close(restore=false){
    setOpen(false)
    if(restore)trigger.current?.querySelector('button')?.focus()
  }
  useEffect(()=>{
    if(!open)return
    function escape(e:KeyboardEvent){
      if(e.key==='Escape'){e.preventDefault();close(true)}
    }
    document.addEventListener('keydown',escape)
    return ()=>document.removeEventListener('keydown',escape)
  },[open])
  useEffect(()=>{
    if(open)content.current?.focus({preventScroll:true})
  },[open])
  if(count==null)return <span>—</span>
  if(count===0)return <span className="providerRefZero">0</span>
  const popover=<div ref={content} className="providerRefPopover" tabIndex={-1} role="dialog" aria-label="引用应用">
    <div className="title"><b>引用应用</b><small>{list.data?.total??count} 个应用</small></div>
    {list.isPending?<Spin size="small"/>:list.isError?<Alert type="error" message="读取引用应用失败" action={<Button type="link" onClick={()=>void list.refetch()}>重试</Button>}/>:!list.data?.items.length?<Empty description="当前没有引用应用"/>:
      <div className="providerRefList">{list.data.items.map(a=><a key={a.id} href={'/apps/'+a.id+'/model'} onClick={e=>{close();followLink(e)}} className="providerRefApp">
        <span className="providerRefIcon"><Icon name="Blocks" size={16}/></span><span className="providerRefName">{a.name}</span>
        <small>{a.enabled?'API 级联':'已停用'}</small><Icon name="ChevronRight" size={16}/>
      </a>)}</div>}
    {list.data&&list.data.total>20&&<Pagination simple current={page} total={list.data.total} pageSize={20} showSizeChanger={false} onChange={setPage}/>}
  </div>
  return <Popover content={popover} open={open} trigger="click" placement="bottomRight" destroyOnHidden
    onOpenChange={value=>{if(value){setPage(1);setOpen(true)}else close()}}>
    <span ref={trigger}><Button type="link" className="providerRefTrigger" aria-haspopup="dialog" aria-expanded={open} aria-label={'查看 '+model.model_id+' 引用的 '+count+' 个应用'}>{count}</Button></span>
  </Popover>
}

export default function ProvidersPanel({session}:{session:Session}){
  const list=useQuery({queryKey:['providers',session.user.id],queryFn:()=>request<Catalog>(root),enabled:session.user.role==='admin'})
  const [selected,setSelected]=useState('')
  const [q,setQ]=useState('')
  const [kind,setKind]=useState('')
  const [filter,setFilter]=useState('')
  const [page,setPage]=useState(1)
  const [editor,setEditor]=useState<Editor>()
  const [url,setUrl]=useState('')
  const [apiKey,setApiKey]=useState('')
  const [enabled,setEnabled]=useState(true)
  const [modelId,setModelId]=useState('')
  const [modelKind,setModelKind]=useState<Kind>('llm')
  const [discovered,setDiscovered]=useState<string[]>([])
  const [picked,setPicked]=useState<string[]>([])
  const [busy,setBusy]=useState(false)
  const guard=useRef(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const term=q.trim().toLowerCase()
  const matches=(p:Provider,m:Model)=>(!kind||kind===m.kind)&&(!term||[p.name,m.model_id].join(' ').toLowerCase().includes(term))
  const visible=withProviderPresets(list.data?.providers||[]).filter(p=>(!filter||status(p)===filter)&&
    (p.models.some(m=>matches(p,m))||!kind&&[p.name,...(presetFor(p.name)?.aliases||[])].some(n=>n.toLowerCase().includes(term))))
  const current=visible.find(p=>p.id===selected)||visible[0]
  const preset=pendingPreset(current)
  const models=current?.models.filter(m=>matches(current,m))||[]
  const currentPage=Math.min(page,Math.max(1,Math.ceil(models.length/6)))
  const displayed=models.slice((currentPage-1)*6,currentPage*6)
  const reset=()=>{setQ('');setKind('');setFilter('');setPage(1)}
  function open(next:Editor){
    setError('');setNotice('');setDiscovered([]);setPicked([]);setEditor(next)
    const template=next.type==='provider'?next.preset:undefined
    setUrl(next.provider?.base_url||template?.baseUrl||'');setApiKey(maskedApiKey(next.provider))
    setEnabled(true);setModelId('');setModelKind('llm')
  }
  async function refresh(){
    await Promise.all([queries.invalidateQueries({queryKey:['providers',session.user.id]}),
      queries.invalidateQueries({queryKey:['available-api-models']}),
      queries.invalidateQueries({queryKey:['available-api-asr-models']}),
      queries.invalidateQueries({queryKey:['provider-app-references',session.user.id]}),
      queries.invalidateQueries({queryKey:['referenced-app',session.user.id]})])
  }
  async function run(work:()=>Promise<void>,close=true){
    if(guard.current)return
    guard.current=true;setBusy(true);setError('');setNotice('')
    try{await work();if(close){setEditor(undefined);await refresh()}}
    catch(e){setError(e instanceof Error?e.message:'操作失败');if(close)await refresh()}
    finally{guard.current=false;setBusy(false)}
  }
  const providerSpec=(p:Provider,enabled:boolean):ApiBody<'/api/admin/providers/{provider_id}','patch'>=>({name:p.name,base_url:p.base_url,enabled,version:p.version})
  const modelSpec=(m:Model,enabled:boolean):ApiBody<'/api/admin/providers/{provider_id}/models/{model_id}','patch'>=>({model_id:m.model_id,alias:m.alias,kind:m.kind,enabled,version:m.version})
  async function setModelEnabled(p:Provider,m:Model){
    await request(root+'/'+p.id+'/models/'+m.id,session.csrf,modelSpec(m,!m.enabled),'PATCH')
  }
  function toggle(p:Provider,m:Model){
    if(m.enabled&&(m.app_count==null||m.app_count>0))open({type:'disable',provider:p,model:m})
    else void run(()=>setModelEnabled(p,m))
  }
  function save(){
    if(!editor)return
    void run(async()=>{
      if(editor.type==='provider'){
        const p=editor.provider
        const changed=apiKey!==maskedApiKey(p)
        if(changed&&containsMask(apiKey))throw Error('请输入完整的新 API Key，不要保留脱敏占位符。')
        const spec={name:p?.name||editor.preset?.name||'',base_url:url.trim(),enabled:p?.enabled??true,...(changed?{api_key:apiKey}:{})} satisfies ApiBody<'/api/admin/providers','post'>
        const result=await request<Provider>(p?root+'/'+p.id:root,session.csrf,p?{...spec,version:p.version}:spec,p?'PATCH':'POST')
        setApiKey('');setSelected(result.id);reset()
      }else if(editor.type==='model'){
        const spec={model_id:modelId.trim(),alias:modelId.trim(),kind:modelKind,enabled} satisfies ApiBody<'/api/admin/providers/{provider_id}/models','post'>
        await request(root+'/'+editor.provider.id+'/models',session.csrf,spec,'POST')
        reset()
      }else if(editor.type==='disable'){
        if(editor.model)await setModelEnabled(editor.provider,editor.model)
        else await request(root+'/'+editor.provider.id,session.csrf,providerSpec(editor.provider,false),'PATCH')
      }else if(editor.type==='import'){
        await request(root+'/'+editor.provider.id+'/import',session.csrf,{model_ids:picked,kind:modelKind} satisfies ApiBody<'/api/admin/providers/{provider_id}/import','post'>,'POST')
        reset()
      }
    })
  }
  function discover(p:Provider){
    void run(async()=>{
      const result=await request<ApiResponse<'/api/admin/providers/{provider_id}/discover','post'>>(root+'/'+p.id+'/discover',session.csrf,undefined,'POST')
      setDiscovered(result.model_ids);setPicked([])
      setNotice('已获取 '+result.model_ids.length+' 个模型标识。')
    },false)
  }
  const switchFor=(p:Provider,m:Model)=><Switch size="small" className="providerModelSwitch" checked={m.enabled} disabled={busy}
    aria-label={m.model_id+' 启用'} title={m.enabled?'停用模型':'启用模型'} onChange={()=>toggle(p,m)}/>
  const refsFor=(p:Provider,m:Model)=><AppReferences key={p.id+':'+m.id} provider={p} model={m} session={session}/>
  if(session.user.role!=='admin')return <Alert type="error" message="无权查看模型供应商"/>
  const title=editor?.type==='provider'?'连接配置 · '+(editor.provider?.name||editor.preset?.name):editor?.type==='model'?'添加模型':
    editor?.type==='import'?'批量添加 · '+editor.provider.name:editor?.type==='disable'?(editor.model?'停用模型':'停用供应商'):''
  return <>
    <div className="title"><div><h1>模型供应商</h1><p>管理供应商连接、账户余额及模型目录。</p></div></div>
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="无法读取供应商" action={<Button onClick={()=>list.refetch()}>重试</Button>}/>:<>
      <div className="title providerToolbar"><div className="tools">{[['','全部'],['llm','LLM'],['asr','ASR']].map(([v,label])=><Button key={label} type={kind===v?'primary':'default'} aria-pressed={kind===v} onClick={()=>{setKind(v);setPage(1)}}>{label}</Button>)}</div>
        <div className="filters"><Input allowClear prefix={<Icon name="Search"/>} aria-label="搜索供应商、模型 ID" placeholder="搜索供应商、模型 ID" value={q} onChange={e=>{setQ(e.target.value);setPage(1)}}/>
          <Select aria-label="供应商状态" value={filter} options={['','已启用','未配置','已停用'].map(v=>({value:v,label:v||'全部状态'}))} onChange={v=>{setFilter(v);setPage(1)}}/><Button onClick={reset}>重置</Button></div></div>
      {!editor&&error&&<Alert type="error" message={error}/>}
      {!current?<section className="panel"><h2>供应商</h2><Empty description="没有匹配的供应商或模型"><Button onClick={reset}>重置筛选</Button></Empty></section>:<div className="providerLayout">
        <section className="panel providerRail"><div className="title"><h2>供应商</h2><Tag>{visible.length} 个</Tag></div>{visible.map(p=><Button key={p.id} className="providerPick" type="text" aria-pressed={current.id===p.id} icon={<ProviderLogo name={p.name}/>} onClick={()=>{setSelected(p.id);setPage(1)}}>
          <span className="providerPickText"><b>{p.name}</b><small>{p.configured?p.models.length+' 个模型 · '+status(p):'未配置'}</small></span><span className={'providerDot '+(p.enabled&&p.configured?'active':'')}/></Button>)}</section>
        <div className="providerMain"><section className="panel providerSummary"><div className="title"><div className="identity"><i><ProviderLogo name={current.name}/></i><div><h2>{current.name}</h2><span className={'state '+(current.enabled&&current.configured?'active':'')}>{status(current)}</span></div></div>
          <div className="tools providerActions"><Balance key={current.id} provider={current} session={session}/><Button icon={<Icon name="Settings2"/>} onClick={()=>open(preset?{type:'provider',preset}:{type:'provider',provider:current})}>连接配置</Button>
          {!preset&&current.configured&&!current.connection_ref&&<Button size="small" disabled={busy} onClick={()=>current.enabled?open({type:'disable',provider:current}):void run(async()=>{await request(root+'/'+current.id,session.csrf,providerSpec(current,true),'PATCH')})}>{current.enabled?'停用供应商':'启用供应商'}</Button>}</div></div><div className="providerConnectionFacts"><div><small>服务器 URL</small><code>{current.base_url}</code></div><div><small>API Key</small><code>{maskedApiKey(current)||'未配置'}</code></div></div></section>
          <section className="panel providerCatalog"><div className="title"><h2>模型目录</h2><div className="tools"><Button disabled={!current.configured||!current.enabled} icon={<Icon name="ScanSearch"/>} onClick={()=>open({type:'import',provider:current})}>批量添加</Button><Button type="primary" disabled={!!preset||!current.configured} icon={<Icon name="Plus"/>} onClick={()=>open({type:'model',provider:current})}>添加模型</Button></div></div>
            {!models.length?<Empty description={!current.configured?'保存供应商连接配置后可添加模型。':'没有匹配模型。'}/>:<>
              <div className="wide"><Table<Model> flat rowKey="id" className="providerModels" dataSource={displayed} pagination={false} columns={[
                {title:'模型 ID',render:(_,m)=><code className="providerModelId" title={m.model_id}>{m.model_id}</code>},
                {title:'类型',width:84,render:(_,m)=><Tag>{kinds[m.kind]}</Tag>},
                {title:'启用',width:80,align:'center',render:(_,m)=>switchFor(current,m)},
                {title:'引用应用',width:96,align:'center',render:(_,m)=>refsFor(current,m)}
              ]}/></div>
              <div className="narrow providerMobileModels">{displayed.map(m=><article key={m.id}><code className="providerModelId">{m.model_id}</code><div className="title">
                <span><small>类型</small><Tag>{kinds[m.kind]}</Tag></span><span><small>启用</small>{switchFor(current,m)}</span><span><small>引用应用</small>{refsFor(current,m)}</span>
              </div></article>)}</div>
              <div className="title"><small>共 {models.length} 个模型</small><Pagination simple current={currentPage} total={models.length} pageSize={6} hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div></>}
          </section>
        </div></div>}
    </>}
    <Dialog open={!!editor} title={title} confirmLoading={busy} danger={editor?.type==='disable'} okText={editor?.type==='import'?'添加所选模型':editor?.type==='model'?'添加模型':editor?.type==='disable'?'确认停用':'保存配置'}
      okButtonProps={{disabled:editor?.type==='provider'?!url.trim():editor?.type==='model'?!modelId.trim():editor?.type==='import'?!picked.length:false}} onOk={save}
      onCancel={()=>{if(!busy){setApiKey('');setEditor(undefined)}}}>
      {editor&&<div className="appForm">
        {editor.type==='provider'&&<><label>服务器 URL<Input autoFocus maxLength={1024} value={url} onChange={e=>setUrl(e.target.value)} placeholder="https://gateway.example.com/v1"/></label>
          <small>{(editor.preset||presetFor(editor.provider?.name||''))?.local?'自托管地址须从生产 Worker 可达。':'仅允许官方 API 地址。'}</small>
          <label>API Key<Input aria-label="API Key" autoComplete="off" spellCheck={false} maxLength={8192} value={apiKey} onChange={e=>setApiKey(e.target.value)} placeholder="填写 API Key"/></label>
          <Notice>供应商凭据加密存储。保持脱敏值不变将保留原密钥，输入新密钥可替换，清空后保存将移除密钥。</Notice>
          {editor.provider?.connection_ref&&<Notice>保存后将由静态连接迁移到数据库凭据，请确认托管 Head 已配置。</Notice>}</>}
        {editor.type==='model'&&<><label>模型类型<Select aria-label="模型类型" value={modelKind} options={[{value:'llm',label:'LLM'},{value:'asr',label:'ASR'}]} onChange={setModelKind}/></label>
          <label>上游模型 ID<Input autoFocus maxLength={120} value={modelId} placeholder="填写实际模型标识" onChange={e=>setModelId(e.target.value)}/></label>
          <label className="providerCheck"><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/> 启用模型</label></>}
        {editor.type==='import'&&<><Notice>获取供应商模型目录，勾选需要添加的模型。目录读取成功不代表模型推理已通过。</Notice><Button loading={busy} icon={<Icon name="ScanSearch"/>} onClick={()=>discover(editor.provider)}>获取模型列表</Button>
          {notice&&<Alert type="success" message={notice}/>}<label>模型类型<Select aria-label="模型类型" value={modelKind} options={[{value:'llm',label:'LLM'},{value:'asr',label:'ASR'}]} onChange={v=>{setModelKind(v);setPicked([])}}/></label>
          {discovered.length?<label>选择模型（最多 100 个）<Select mode="multiple" aria-label="选择模型" value={picked} maxCount={100} options={discovered.filter(id=>!editor.provider.models.some(m=>m.model_id===id&&m.kind===modelKind)).map(id=>({value:id,label:id}))} onChange={setPicked}/></label>:<Empty description={notice?'没有可添加的模型':'尚未获取模型列表'}/>}
          <small>已有模型 ID 将跳过。</small></>}
        {editor.type==='disable'&&<p>确认停用「{editor.model?.model_id||editor.provider.name}」？{editor.model?.app_count!=null?'当前有 '+editor.model.app_count+' 个引用应用。':''}停用后关联应用可能无法建立连接，已有会话也可能失效。</p>}
        {error&&<Alert type="error" message={error}/>}
      </div>}
    </Dialog>
  </>
}
