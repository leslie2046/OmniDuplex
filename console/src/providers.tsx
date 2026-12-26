import {ProviderImport,type Candidate} from './provider-import'
import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Empty, Icon, Input, Notice, Pagination, Popover, Select, Spin, Switch, Table, Tag } from './ui'
import { queries, request, type Session } from './client'
import { followLink } from './router'
import './providers.css'
import { containsMask, maskedApiKey } from './credential-preview'
import { pendingPreset, presetFor, supportsCustomTTSModels, supportsDiscovery, withProviderPresets } from './provider-presets'
import { TTSVoiceLibrary } from './tts-voice-library'
import type { ApiBody, ApiResponse, Schema } from './api-contract'

type Catalog=ApiResponse<'/api/admin/providers'>
type Provider=Catalog['providers'][number]
type Model=Provider['models'][number]
type Kind=Model['kind']
type Editor={type:'provider';provider?:Provider;preset?:NonNullable<ReturnType<typeof pendingPreset>>}
  |{type:'model';provider:Provider;kind?:Kind}|{type:'disable';provider:Provider;model?:Model}|{type:'import';provider:Provider}|{type:'remove';provider:Provider;items:Model[]}
const root='/api/admin/providers'
const kinds={llm:'LLM',asr:'ASR',tts:'TTS'}
const status=(p:Provider)=>!p.configured?'未配置':p.enabled?'已启用':'已停用'

function ProviderLogo({name}:{name:string}){
  const logo=presetFor(name)?.logo
  const [failed,setFailed]=useState('')
  return <span className="providerLogo" aria-hidden="true">{logo&&failed!==logo?<img src={logo} alt="" onError={()=>setFailed(logo)}/>:<Icon name="Cloud"/>}</span>
}

function Balance({provider,session}:{provider:Provider;session:Session}){
  const preset=presetFor(provider.name)?.id
  const supported=preset==='deepseek'||preset==='minimax'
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
        <small>{a.enabled?'全级联':'已停用'}</small><Icon name="ChevronRight" size={16}/>
      </a>)}</div>}
    {list.data&&list.data.total>20&&<Pagination simple current={page} total={list.data.total} pageSize={20} showSizeChanger={false} onChange={setPage}/>}
  </div>
  return <Popover content={popover} open={open} trigger="click" placement={window.matchMedia('(max-width: 700px)').matches?'bottom':'bottomRight'} destroyOnHidden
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
  const [keyVisible,setKeyVisible]=useState(false)
  const [appId,setAppId]=useState('')
  const [apiSecret,setApiSecret]=useState('')
  const [secretVisible,setSecretVisible]=useState(false)
  const [authMode,setAuthMode]=useState<'api_key'|'app_access'>('api_key')
  const [checkCredentials,setCheckCredentials]=useState(false)
  const [clearKey,setClearKey]=useState(false)
  const [catalogAK,setCatalogAK]=useState('')
  const [catalogSK,setCatalogSK]=useState('')
  const [catalogProject,setCatalogProject]=useState('')
  const [clearCatalog,setClearCatalog]=useState(false)
  const [enabled,setEnabled]=useState(true)
  const [modelId,setModelId]=useState('')
  const [modelKind,setModelKind]=useState<Kind>('llm')
  const [candidates,setCandidates]=useState<Candidate[]>([])
  const picked=candidates.filter(x=>x.selected)
  const [removal,setRemoval]=useState<string[]>()
  const [voiceLibrary,setVoiceLibrary]=useState<{providerId:string;modelId:string}>()
  const restoreVoiceFocus=useRef<string>(undefined)

  const [busy,setBusy]=useState(false)
  const guard=useRef(false)
  const [error,setError]=useState('')

  const term=q.trim().toLowerCase()
  const matches=(p:Provider,m:Model)=>(!kind||kind===m.kind)&&(!term||[p.name,m.model_id].join(' ').toLowerCase().includes(term))
  const providers=withProviderPresets(list.data)
  const visible=providers.filter(p=>(!filter||status(p)===filter)&&
    (p.models.some(m=>matches(p,m))||(!kind||kind==='llm'&&presetFor(p.name)?.id==='minimax'&&supportsDiscovery(p))&&
      [p.name,...(presetFor(p.name)?.aliases||[])].some(n=>n.toLowerCase().includes(term))))
  const current=visible.find(p=>p.id===selected)||visible[0]
  const preset=pendingPreset(current)
  const matching=current?.models.filter(m=>matches(current,m))||[]
  const ttsPresets=matching.filter(m=>m.tts_inventory?.preset)
  const asrPresets=matching.filter(m=>m.asr_streaming)
  const models=matching.filter(m=>!m.tts_inventory?.preset&&!m.asr_streaming)
  const currentPreset=presetFor(current?.name??'')?.id
  const credentialSummary=currentPreset==='xfyun'?'APPID · APIKey · APISecret':
    current?.credential_mode==='app_access'?'App ID · Access Key':'API Key'
  const discoverModels=!!current&&kind!=='tts'&&(!!kind||presetFor(current.name)?.id!=='minimax')&&supportsDiscovery(current)
  const addTTSModel=!!current&&(!kind||kind==='tts')&&supportsCustomTTSModels(current)
  const removing=removal!==undefined
  const eligible=models.filter(m=>m.app_count===0)
  const chosen=eligible.filter(m=>removal?.includes(m.id))
  useEffect(()=>setRemoval(undefined),[current?.id,q,kind,filter])
  useEffect(()=>{
    if(voiceLibrary||!restoreVoiceFocus.current)return
    const buttons=document.querySelectorAll<HTMLButtonElement>('[data-voice-model="'+CSS.escape(restoreVoiceFocus.current)+'"]')
    Array.from(buttons).find(button=>button.getClientRects().length)?.focus()
    restoreVoiceFocus.current=undefined
  },[voiceLibrary])
  const currentPage=Math.min(page,Math.max(1,Math.ceil(models.length/6)))
  const displayed=models.slice((currentPage-1)*6,currentPage*6)
  const reset=()=>{setQ('');setKind('');setFilter('');setPage(1)}
  const editorPreset=editor?.type==='provider'?(editor.preset??presetFor(editor.provider?.name??'')):undefined
  const isXfyun=editorPreset?.id==='xfyun'
  const isVolcengine=editorPreset?.id==='volcengine'
  const structured=isXfyun||isVolcengine&&authMode==='app_access'
  const keyLabel=isXfyun?'APIKey':structured?'Access Key':'API Key'
  const savedAuth=editor?.provider?.credential_mode??'api_key'
  const changingAuth=isVolcengine&&authMode!==savedAuth
  const activeCredential=!!editor?.provider?.has_api_key&&!changingAuth
  function open(next:Editor){
    setError('');setCandidates([]);setEditor(next)
    if(next.type==='import')discover(next.provider)
    const template=next.type==='provider'?next.preset:undefined
    const id=template?.id??presetFor(next.provider?.name??'')?.id
    setUrl(next.provider?.base_url||template?.baseUrl||'')
    setApiKey(id==='xfyun'||id==='volcengine'?'':maskedApiKey(next.provider))
    setAuthMode(next.provider?.credential_mode??'api_key')
    setAppId('');setApiSecret('');setKeyVisible(false);setSecretVisible(false);setClearKey(false);setCheckCredentials(false)
    setCatalogAK('');setCatalogSK('');setCatalogProject(next.provider?.voice_catalog_project??'');setClearCatalog(false)
    setEnabled(true);setModelId('');setModelKind(next.type==='model'?next.kind??'llm':'llm')
  }
  async function refresh(){
    await Promise.all([queries.invalidateQueries({queryKey:['providers',session.user.id]}),
      queries.invalidateQueries({queryKey:['available-api-models']}),
      queries.invalidateQueries({queryKey:['available-api-asr-models']}),
      queries.invalidateQueries({queryKey:['available-api-tts-models']}),
      queries.invalidateQueries({queryKey:['provider-app-references',session.user.id]}),
      queries.invalidateQueries({queryKey:['referenced-app',session.user.id]})])
  }
  async function run(work:()=>Promise<void>,close=true){
    if(guard.current)return
    guard.current=true;setBusy(true);setError('')
    try{await work();if(close){setEditor(undefined);await refresh()}}
    catch(e){setError(e instanceof Error?e.message:'操作失败');if(close)await refresh()}
    finally{guard.current=false;setBusy(false)}
  }
  const providerSpec=(p:Provider,enabled:boolean):ApiBody<'/api/admin/providers/{provider_id}','patch'>=>({name:p.name,base_url:p.base_url,enabled,version:p.version})
  const modelSpec=(m:Model,enabled:boolean):ApiBody<'/api/admin/providers/{provider_id}/models/{model_id}','patch'>=>({model_id:m.model_id,alias:m.alias,kind:m.kind,enabled,version:m.version})
  async function setModelEnabled(p:Provider,m:Model){
    if(m.version===0&&m.asr_streaming){
      await request(root+'/'+p.id+'/models',session.csrf,{model_id:m.model_id,alias:m.alias,kind:"asr",enabled:true},"POST");return
    }
    await request(root+'/'+p.id+'/models/'+m.id,session.csrf,modelSpec(m,!m.enabled),'PATCH')
  }
  function toggle(p:Provider,m:Model){
    if(m.enabled&&(m.app_count==null||m.app_count>0))open({type:'disable',provider:p,model:m})
    else void run(()=>setModelEnabled(p,m))
  }
  function save(){
    if(!editor)return
    if(editor.type==='provider'&&!clearKey&&(isXfyun||isVolcengine)){
      const changed=!!(apiKey.trim()||appId.trim()||apiSecret.trim())||changingAuth
      if((changed||!activeCredential||url.trim()!==editor.provider?.base_url)&&
        (!apiKey.trim()||structured&&!appId.trim()||isXfyun&&!apiSecret.trim())){
        setCheckCredentials(true)
        document.getElementById(structured&&!appId.trim()?'provider-app-id':!apiKey.trim()?'provider-key':'provider-secret')?.focus()
        return
      }
    }
    if(editor.type==='provider'&&isVolcengine&&!clearCatalog){
      const savedProject=editor.provider?.voice_catalog_project
      const ak=catalogAK.trim(),sk=catalogSK.trim(),project=catalogProject.trim()
      if(Boolean(ak)!==Boolean(sk)||((ak||sk||project||savedProject)&&(!project||(!savedProject&&!ak)))){
        setError('音色目录配置需要项目名称及完整 AK/SK；已保存的密钥留空可保留。')
        return
      }
    }
    void run(async()=>{
      if(editor.type==='provider'){
        const p=editor.provider
        const changed=clearKey||!!apiKey&&(isXfyun||isVolcengine||apiKey!==maskedApiKey(p))
        if(changed&&!clearKey&&[apiKey,appId,apiSecret].some(containsMask))throw Error('请输入完整的新凭据，不要保留脱敏占位符。')
        const credential=clearKey?'':structured?JSON.stringify({app_id:appId.trim(),key:apiKey.trim(),...(isXfyun?{secret:apiSecret.trim()}:{})}):apiKey.trim()
        const catalogChanged=isVolcengine&&(clearCatalog||!!catalogAK.trim()||catalogProject.trim()!==(p?.voice_catalog_project??''))
        const catalogValue=clearCatalog?null:{project:catalogProject.trim(),...(catalogAK.trim()?{access_key_id:catalogAK.trim(),secret_access_key:catalogSK.trim()}:{})}
        const spec={name:p?.name||editor.preset?.name||'',base_url:url.trim(),enabled:p?.enabled??true,...(changed?{api_key:credential}:{}),
          ...(catalogChanged?{voice_catalog:catalogValue}:{})} satisfies ApiBody<'/api/admin/providers','post'>
        const result=await request<Provider>(p?root+'/'+p.id:root,session.csrf,p?{...spec,version:p.version}:spec,p?'PATCH':'POST')
        setApiKey('');setAppId('');setApiSecret('');setCatalogAK('');setCatalogSK('');setSelected(result.id);reset()
      }else if(editor.type==='model'){
        const spec={model_id:modelId.trim(),alias:modelId.trim(),kind:modelKind,enabled} satisfies ApiBody<'/api/admin/providers/{provider_id}/models','post'>
        await request(root+'/'+editor.provider.id+'/models',session.csrf,spec,'POST')
        reset()
      }else if(editor.type==='disable'){
        if(editor.model)await setModelEnabled(editor.provider,editor.model)
        else await request(root+'/'+editor.provider.id,session.csrf,providerSpec(editor.provider,false),'PATCH')
      }else if(editor.type==='import'){
        const models=picked.map(x=>({model_id:x.id,kind:x.kind}))
        if(!models.length)return
        await request(root+'/'+editor.provider.id+'/import',session.csrf,{models} satisfies ApiBody<'/api/admin/providers/{provider_id}/import','post'>,'POST')
        reset()
      }else if(editor.type==='remove'){
        const path=root+'/'+editor.provider.id+'/models/'
        const models=editor.items.map(({id,version})=>({id,version}))
        if(models.length===1){
          await request(path+models[0].id+'?version='+models[0].version,session.csrf,undefined,'DELETE')
        }else{
          await request(path+'remove-batch',session.csrf,{models} satisfies ApiBody<'/api/admin/providers/{provider_id}/models/remove-batch','post'>,'POST')
        }
        setRemoval(undefined)
      }
    })
  }
  function discover(p:Provider){
    void run(async()=>{
      const result=await request<ApiResponse<'/api/admin/providers/{provider_id}/discover','post'>>(root+'/'+p.id+'/discover',session.csrf,undefined,'POST')
      setCandidates(previous=>{
        const prior=new Map(previous.map(x=>[x.id,x]))
        const existing=new Set(p.models.map(m=>m.kind+':'+m.model_id))
        return result.model_ids.flatMap(id=>{
          const old=prior.get(id)
          const detected=result.kinds&&Object.hasOwn(result.kinds,id)?result.kinds[id]:undefined
          if(detected!=='llm'&&detected!=='asr')return []
          const known=existing.has(detected+':'+id)
          return [{id,kind:detected,existing:known,selected:!known&&old?.kind===detected&&!!old.selected}]
        })
      })
    },false)
  }
  const switchFor=(p:Provider,m:Model)=><Switch size="small" className="providerModelSwitch" checked={m.enabled} disabled={busy||removing}
    aria-label={m.model_id+' 启用'} title={m.enabled?'停用模型':'启用模型'} onChange={()=>toggle(p,m)}/>
  const refsFor=(p:Provider,m:Model)=><AppReferences key={p.id+':'+m.id} provider={p} model={m} session={session}/>
  if(session.user.role!=='admin')return <Alert type="error" message="无权查看模型供应商"/>
  const modelLabel=(m:Model)=><label className="catalogLabel">
    {removing&&<input type="checkbox" disabled={m.app_count!==0} checked={!!removal?.includes(m.id)}
      onChange={e=>setRemoval(e.target.checked?[...removal,m.id]:removal.filter(id=>id!==m.id))}/>}
    <code className="providerModelId" title={m.model_id}>{m.model_id}</code><Tag>{m.asr_streaming?"STREAM-ASR":kinds[m.kind]}</Tag>
  </label>
  const connected=(p:Provider,m:Model)=>m.version>0&&!p.connection_ref&&(p.configured||m.credential_source==='model')
  const manageVoices=(p:Provider,m:Model)=><Button type="text" size="small" data-voice-model={m.id}
    onClick={()=>setVoiceLibrary({providerId:p.id,modelId:m.id})}>{connected(p,m)?'管理音色':'查看音色'}</Button>
  const actionFor=(p:Provider,m:Model)=><div className="catalogStatus">
    {m.kind==='tts'&&!removing&&manageVoices(p,m)}
    {m.app_count!==0?<small>{m.app_count?'引用中':'引用未知'}</small>:removing?<small>可移除</small>:
      <Button danger type="text" size="small" disabled={busy} onClick={()=>open({type:'remove',provider:p,items:[m]})}>移除</Button>}
  </div>
  const voiceProvider=providers.find(p=>p.id===voiceLibrary?.providerId)
  const voiceModel=voiceProvider?.models.find(m=>m.id===voiceLibrary?.modelId)
  if(voiceProvider&&voiceModel)return <TTSVoiceLibrary key={voiceModel.id} session={session}
    providerId={voiceProvider.id} providerName={voiceProvider.name} providerLogo={<ProviderLogo name={voiceProvider.name}/>}
    presetId={presetFor(voiceProvider.name)?.id} connected={connected(voiceProvider,voiceModel)}
    providerEnabled={voiceProvider.enabled} voiceCatalogConfigured={!!voiceProvider.voice_catalog_project} model={voiceModel} onConfigure={()=>{
      setVoiceLibrary(undefined)
      open({type:'provider',provider:voiceProvider,preset:pendingPreset(voiceProvider)})
    }} onClose={()=>{restoreVoiceFocus.current=voiceModel.id;setVoiceLibrary(undefined)}}/>
  const presetStatus=(p:Provider,m:Model)=>{
    if(!connected(p,m))return '待配置连接'
    if(!p.enabled||!m.enabled)return '已停用'
    return (m.tts_inventory?.official_voices||m.tts_inventory?.custom_voices)?'已启用':'待添加音色'
  }
  const credentialPlaceholder=clearKey?'保存后清除':activeCredential?structured?'已保存':'已保存，留空保留':undefined
  function credentialField(id:string,label:string,value:string,setValue:(value:string)=>void,visibility?:{shown:boolean;toggle:()=>void}){
    const missing=checkCredentials&&!value.trim()&&!clearKey
    return <label>{label}<Input id={id} aria-label={label} aria-invalid={missing||undefined}
      type={visibility&&!visibility.shown?'password':'text'} autoComplete={visibility?'new-password':'off'} spellCheck={false}
      maxLength={8192} value={value} disabled={clearKey}
      onChange={e=>setValue(e.target.value)} placeholder={credentialPlaceholder??'填写 '+label}
      suffix={visibility&&<Button type="text" disabled={clearKey} aria-label={(visibility.shown?'隐藏 ':'显示 ')+label}
        icon={<Icon name={visibility.shown?'EyeOff':'Eye'}/>} onClick={visibility.toggle}/>}/>
      {missing&&<small role="alert">请填写 {label}</small>}</label>
  }
  const voiceCount=(m:Model)=>m.tts_inventory?.voice_sync?<span className="providerPresetDetails">
    {m.tts_inventory.voice_catalog_adapter==='minimax'?'系统、复刻':m.tts_inventory.official_voices?'系统预置、账号音色':'账号音色'}
  </span>:<span className="providerPresetDetails">{m.tts_inventory?.official_voices?m.tts_inventory.official_voices+' 个官方预置':'使用账号音色'}
    {!!m.tts_inventory?.custom_voices&&<small>{m.tts_inventory.custom_voices} 个自定义</small>}</span>
  const presetLabel=(m:Model)=><div className="providerPresetDetails"><span className="catalogLabel"><code className="providerModelId">{m.model_id}</code><Tag>TTS</Tag></span>
    {m.tts_inventory?.description&&<small>{m.tts_inventory.description}</small>}</div>
  const title=editor?.type==='remove'?'移除 '+editor.items.length+' 个模型？':editor?.type==='provider'?'连接配置 · '+(editor.provider?.name||editor.preset?.name):editor?.type==='model'?'添加模型':
    editor?.type==='import'?'批量添加模型 · '+editor.provider.name:editor?.type==='disable'?(editor.model?'停用模型':'停用供应商'):''
  return <>
    <div className="title"><div><h1>模型供应商</h1><p>管理供应商连接、账户余额及模型目录。</p></div></div>
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="无法读取供应商" action={<Button onClick={()=>list.refetch()}>重试</Button>}/>:<>
      <div className="title providerToolbar"><div className="tools">{[['','全部'],['llm','LLM'],['asr','ASR'],['tts','TTS']].map(([v,label])=><Button key={label} type={kind===v?'primary':'default'} aria-pressed={kind===v} onClick={()=>{setKind(v);setPage(1)}}>{label}</Button>)}</div>
        <div className="filters"><Input allowClear prefix={<Icon name="Search"/>} aria-label="搜索供应商、模型 ID" placeholder="搜索供应商、模型 ID" value={q} onChange={e=>{setQ(e.target.value);setPage(1)}}/>
          <Select aria-label="供应商状态" value={filter} options={['','已启用','未配置','已停用'].map(v=>({value:v,label:v||'全部状态'}))} onChange={v=>{setFilter(v);setPage(1)}}/><Button onClick={reset}>重置</Button></div></div>
      {!editor&&error&&<Alert type="error" message={error}/>}
      {!current?<section className="panel"><h2>供应商</h2><Empty description="没有匹配的供应商或模型"><Button onClick={reset}>重置筛选</Button></Empty></section>:<div className="providerLayout">
        <section className="panel providerRail"><div className="title"><h2>供应商</h2><Tag>{visible.length} 个</Tag></div>{visible.map(p=><Button key={p.id} className="providerPick" type="text" aria-pressed={current.id===p.id} icon={<ProviderLogo name={p.name}/>} onClick={()=>{setSelected(p.id);setPage(1)}}>
          <span className="providerPickText"><b>{p.name}</b><small>{p.models.length?p.models.length+' 个模型 · '+status(p):status(p)}</small></span><span className={'providerDot '+(p.enabled&&p.configured?'active':'')}/></Button>)}</section>
        <div className="providerMain"><section className="panel providerSummary"><div className="title"><div className="identity"><i><ProviderLogo name={current.name}/></i><div><h2>{current.name}</h2><span className={'state '+(current.enabled&&current.configured?'active':'')}>{status(current)}</span></div></div>
          <div className="tools providerActions"><Balance key={current.id} provider={current} session={session}/><Button icon={<Icon name="Settings2"/>} onClick={()=>open(preset?{type:'provider',preset}:{type:'provider',provider:current})}>连接配置</Button>
          {!preset&&current.configured&&!current.connection_ref&&<Button size="small" disabled={busy} onClick={()=>current.enabled?open({type:'disable',provider:current}):void run(async()=>{await request(root+'/'+current.id,session.csrf,providerSpec(current,true),'PATCH')})}>{current.enabled?'停用供应商':'启用供应商'}</Button>}</div></div><div className="providerConnectionFacts"><div><small>服务器 URL</small><code>{current.base_url}</code></div><div><small>{credentialSummary}</small><code>{credentialSummary==='API Key'?maskedApiKey(current)||(current.has_api_key?'已配置':'未配置'):current.has_api_key?'已配置':'未配置'}</code></div></div></section>
          {!!asrPresets.length&&<section className="panel providerCatalog" aria-label="预置 ASR 模型"><div className="title"><h2>预置 ASR 模型</h2></div><Notice>采用官方 WebSocket Realtime 语音识别接口，启用仅保存模型配置。</Notice><div className="wide"><Table<Model> flat rowKey="id" className="providerModels" dataSource={asrPresets} pagination={false} columns={[{title:"模型 ID",render:(_,m)=>modelLabel(m)},{title:"启用",render:(_,m)=><Switch aria-label={m.model_id+" 启用"} checked={m.enabled} disabled={busy||!current.configured||!current.enabled||current.credential_mode==="app_access"} onChange={()=>toggle(current,m)}/>},{title:"引用应用",render:(_,m)=>m.version?refsFor(current,m):0},{title:"操作",render:()=>"—"}]}/></div><div className="narrow providerMobileModels">{asrPresets.map(m=><article key={m.id}>{modelLabel(m)}<div className="title"><Switch aria-label={m.model_id+" 启用"} checked={m.enabled} disabled={busy||!current.configured||!current.enabled||current.credential_mode==="app_access"} onChange={()=>toggle(current,m)}/><span>引用应用 {m.app_count??0}</span></div></article>)}</div></section>}
          {!!ttsPresets.length&&<section className="panel providerCatalog" aria-label="预置 TTS 模型">
            <div className="title"><h2>预置 TTS 模型</h2></div>
            <div className="wide"><Table<Model> flat rowKey="id" className="providerModels" dataSource={ttsPresets} pagination={false} columns={[
              {title:'模型 ID',render:(_,m)=>presetLabel(m)},
              {title:ttsPresets.some(m=>m.tts_inventory?.voice_sync)?'音色来源':'官方音色',render:(_,m)=>voiceCount(m)},
              {title:'状态',render:(_,m)=><div className="tools"><small>{presetStatus(current,m)}</small>{connected(current,m)&&switchFor(current,m)}</div>},
              {title:'操作',align:'right',render:(_,m)=>manageVoices(current,m)}
            ]}/></div>
            <div className="narrow providerMobileModels">{ttsPresets.map(m=><article key={m.id}>
              {presetLabel(m)}
              <div className="title">{voiceCount(m)}<small>{presetStatus(current,m)}</small></div>
              <div className="title">{manageVoices(current,m)}{connected(current,m)&&switchFor(current,m)}</div>
            </article>)}</div>
          </section>}
          {(!ttsPresets.length||!!models.length||discoverModels||addTTSModel)&&<section className="panel providerCatalog"><div className="title"><h2>{ttsPresets.length?'其他模型':'模型目录'}</h2><div className="tools">{removing?<><Button onClick={()=>setRemoval(undefined)}>取消</Button>
            <Button type="primary" danger disabled={!chosen.length||busy} onClick={()=>open({type:'remove',provider:current,items:chosen})}>移除所选（{chosen.length}）</Button></>:<>
            <Button disabled={!models.length||busy} onClick={()=>setRemoval([])}>批量移除</Button>
            {addTTSModel&&<Button type={discoverModels?'default':'primary'} disabled={!current.configured||!current.enabled}
              icon={<Icon name="Plus"/>} onClick={()=>open({type:'model',provider:current,kind:'tts'})}>添加 TTS 模型</Button>}
            {discoverModels&&<Button type="primary" disabled={!current.configured||!current.enabled} icon={<Icon name="ScanSearch"/>} onClick={()=>open({type:'import',provider:current})}>批量添加</Button>}</>}</div></div>
            {removing&&<div className="catalogRemoval"><label className="catalogLabel"><input type="checkbox"
              ref={el=>{if(el)el.indeterminate=chosen.length>0&&chosen.length<eligible.length}}
              disabled={!eligible.length} checked={!!eligible.length&&chosen.length===eligible.length}
              onChange={e=>setRemoval(e.target.checked?eligible.map(x=>x.id):[])}/>全选可移除项（{eligible.length}）</label>
              <small>引用中的模型需先在应用里更换</small></div>}
            {!models.length?<Empty description={!current.configured?'保存供应商连接配置后可添加模型。':'没有匹配模型。'}/>:<>
              <div className="wide"><Table<Model> flat rowKey="id" className="providerModels" dataSource={displayed} pagination={false} columns={[
                {title:'模型 ID',render:(_,m)=>modelLabel(m)},

                {title:'启用',width:80,align:'center',render:(_,m)=>switchFor(current,m)},
                {title:'引用应用',width:96,align:'center',render:(_,m)=>refsFor(current,m)},
                {title:removing?'状态':'操作',width:models.some(m=>m.kind==='tts')?152:80,align:'center',render:(_,m)=>actionFor(current,m)}
              ]}/></div>
              <div className="narrow providerMobileModels">{displayed.map(m=><article key={m.id}>{modelLabel(m)}<div className="title">
                <span><small>启用</small>{switchFor(current,m)}</span><span><small>引用应用</small>{refsFor(current,m)}</span>{actionFor(current,m)}
              </div></article>)}</div>
              <div className="title"><small>共 {models.length} 个模型</small><Pagination simple current={currentPage} total={models.length} pageSize={6} hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div></>}
          </section>}
        </div></div>}
    </>}
    <Dialog {...(editor?.type==='import'?{width:940}:{})} open={!!editor} title={title} confirmLoading={busy} danger={editor?.type==='disable'||editor?.type==='remove'} okText={editor?.type==='remove'?'确认移除':editor?.type==='import'?'添加所选模型':editor?.type==='model'?'添加模型':editor?.type==='disable'?'确认停用':'保存配置'}
      okButtonProps={{disabled:busy|| (editor?.type==='provider'?!url.trim():editor?.type==='model'?!modelId.trim():editor?.type==='import'?!picked.length||!!error:false)}} onOk={save}
      onCancel={()=>{if(!busy){setApiKey('');setAppId('');setApiSecret('');setCatalogAK('');setCatalogSK('');setEditor(undefined)}}}>
      {editor&&<div className="appForm">
        {editor.type==='provider'&&<><label>服务器 URL<Input autoFocus maxLength={1024} value={url} onChange={e=>setUrl(e.target.value)} placeholder="https://gateway.example.com/v1"/></label>
          <small>{(editor.preset||presetFor(editor.provider?.name||''))?.local?'自托管地址须从生产 Worker 可达。':'仅允许官方 API 地址。'}</small>
          {isVolcengine&&<label>鉴权方式<Select aria-label="鉴权方式" virtual={false} value={authMode} disabled={clearKey} options={[
            {value:'api_key',label:'API Key（新版）'},{value:'app_access',label:'App ID + Access Key（旧版）'},
          ]} onChange={value=>{setAuthMode(value);setApiKey('');setAppId('');setKeyVisible(false);setCheckCredentials(false)}}/></label>}
          {structured&&credentialField('provider-app-id',isXfyun?'APPID':'App ID',appId,setAppId)}
          {credentialField('provider-key',keyLabel,apiKey,setApiKey,{shown:keyVisible,toggle:()=>setKeyVisible(v=>!v)})}
          {isXfyun&&credentialField('provider-secret','APISecret',apiSecret,setApiSecret,{shown:secretVisible,toggle:()=>setSecretVisible(v=>!v)})}
          {structured&&activeCredential&&!clearKey&&<small>全部留空可保留原凭据。替换时请填齐全部字段。</small>}
          {editor.provider?.has_api_key&&<div className="catalogLine"><small>{clearKey?'保存后移除已存密钥':'已保存密钥'}</small>
            <Button type="link" danger={!clearKey} onClick={()=>{
              setClearKey(v=>!v);setApiKey(clearKey&&!isXfyun&&!isVolcengine?maskedApiKey(editor.provider):'')
              setAppId('');setApiSecret('');setKeyVisible(false);setSecretVisible(false);setCheckCredentials(false)
            }}>{clearKey?'撤销清除':isXfyun||isVolcengine?'清除凭据':'清除 API Key'}</Button></div>}
          {isVolcengine&&<>
            <small>音色目录 · 仅使用具备指定项目音色查询权限的 IAM 凭据，不用于合成。</small>
            <label>Access Key ID<Input aria-label="音色目录 Access Key ID" type="password" autoComplete="new-password"
              value={catalogAK} maxLength={256} disabled={clearCatalog} onChange={e=>setCatalogAK(e.target.value)}
              placeholder={editor.provider?.voice_catalog_project?'已保存，留空保留':'填写 Access Key ID'}/></label>
            <label>Secret Access Key<Input aria-label="音色目录 Secret Access Key" type="password" autoComplete="new-password"
              value={catalogSK} maxLength={256} disabled={clearCatalog} onChange={e=>setCatalogSK(e.target.value)}
              placeholder={editor.provider?.voice_catalog_project?'已保存，留空保留':'填写 Secret Access Key'}/></label>
            <label>项目名称<Input aria-label="音色目录项目名称" value={catalogProject} maxLength={128} disabled={clearCatalog}
              onChange={e=>setCatalogProject(e.target.value)} placeholder="填写火山引擎项目名称"/></label>
            {!!editor.provider?.voice_catalog_project&&<div className="catalogLine"><small>{clearCatalog?'保存后清除音色目录凭据':'目录凭据已保存'}</small>
              <Button type="link" danger={!clearCatalog} onClick={()=>{setClearCatalog(v=>!v);setCatalogAK('');setCatalogSK('');setCatalogProject(editor.provider?.voice_catalog_project??'')}}>
                {clearCatalog?'撤销清除':'清除目录凭据'}</Button></div>}
          </>}
          {editor.provider?.connection_ref&&<Notice>保存后将由静态连接迁移到数据库凭据，请确认托管 Head 已配置。</Notice>}</>}
        {editor.type==='model'&&<><label>模型类型<Select aria-label="模型类型" value={modelKind} options={editor.kind==='tts'
          ?[{value:'tts',label:'TTS'}]:[{value:'llm',label:'LLM'},{value:'asr',label:'ASR'}]} onChange={setModelKind}/></label>
          <label>上游模型 ID<Input autoFocus maxLength={120} value={modelId} placeholder="填写实际模型标识" onChange={e=>setModelId(e.target.value)}/></label>
          <label className="providerCheck"><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)}/> 启用模型</label></>}
        {editor.type==='import'&&<ProviderImport rows={candidates} update={setCandidates} busy={busy} reload={()=>discover(editor.provider)}/>}
        {editor.type==='remove'&&<>
          <p>以下模型将从「{editor.provider.name}」的本地目录移除。供应商连接和上游模型不受影响，可重新添加。</p>
          <div className="catalogConfirm">{editor.items.map(m=><div className="catalogLine" key={m.id}><b>{m.model_id}</b><Tag>{kinds[m.kind]}</Tag></div>)}</div>
        </>}
        {editor.type==='disable'&&<p>确认停用「{editor.model?.model_id||editor.provider.name}」？{editor.model?.app_count!=null?'当前有 '+editor.model.app_count+' 个引用应用。':''}停用后关联应用可能无法建立连接，已有会话也可能失效。</p>}
        {error&&<Alert type="error" message={error}/>}
      </div>}
    </Dialog>
  </>
}
