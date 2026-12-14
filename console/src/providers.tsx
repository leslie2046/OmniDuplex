import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Empty, Icon, Input, Notice, Pagination, Select, Spin, Table, Tag } from './ui'
import { queries, request, type Session } from './client'
import './providers.css'
import { pendingPreset, presetFor, suggestedConnection, withProviderPresets } from './provider-presets'

import type { ApiBody, ApiResponse } from './api-contract'

type Catalog=ApiResponse<'/api/admin/providers'>
type Provider=Catalog['providers'][number]
type Model=Provider['models'][number]
type Kind=Model['kind']
type Editor={type:'provider';provider?:Provider;preset?:NonNullable<ReturnType<typeof pendingPreset>>}|{type:'model';provider:Provider;model?:Model}|{type:'delete';provider:Provider;model?:Model}|{type:'import';provider:Provider}
const root='/api/admin/providers'
const kinds={llm:'LLM',asr:'ASR'}
const status=(p:Provider)=>!p.configured?'未配置':p.enabled?'已启用':'已停用'
const state=(enabled:boolean)=><span className={'state '+(enabled?'active':'')}>{enabled?'已启用':'已停用'}</span>

function ProviderLogo({name}:{name:string}){
  const logo=presetFor(name)?.logo
  const [failed,setFailed]=useState('')
  return <span className="providerLogo" aria-hidden="true">{logo&&failed!==logo?<img src={logo} alt="" onError={()=>setFailed(logo)}/>:<Icon name="Cloud"/>}</span>
}

export default function ProvidersPanel({session}:{session:Session}){
  const list=useQuery({queryKey:['providers',session.user.id],queryFn:()=>request<Catalog>(root),enabled:session.user.role==='admin'})
  const choices=useQuery({queryKey:['available-api-models',session.user.id],queryFn:()=>request<ApiResponse<'/api/me/apps/available-api-models'>>('/api/me/apps/available-api-models'),enabled:session.user.role==='admin'})
  const selectable=new Set(choices.data?.map(m=>m.id))
  const routeState=(m:Model)=>m.kind!=='llm'?'—':!choices.data||choices.error?'未知':selectable.has(m.id)?'可绑定':'不可绑定'
  const [selected,setSelected]=useState('')
  const [q,setQ]=useState('')
  const [kind,setKind]=useState('')
  const [filter,setFilter]=useState('')
  const [page,setPage]=useState(1)
  const [editor,setEditor]=useState<Editor>()
  const [name,setName]=useState('')
  const [url,setUrl]=useState('')
  const [ref,setRef]=useState('')
  const [enabled,setEnabled]=useState(true)
  const [modelId,setModelId]=useState('')
  const [modelKind,setModelKind]=useState<Kind>('llm')
  const [discovered,setDiscovered]=useState<string[]>([])
  const [picked,setPicked]=useState<string[]>([])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const data=list.data
  const term=q.trim().toLowerCase()
  const matches=(p:Provider,m:Model)=>(!kind||kind===m.kind)&&(!term||[p.name,m.alias,m.model_id].join(' ').toLowerCase().includes(term))
  const visible=withProviderPresets(data?.providers||[]).filter(p=>(!filter||status(p)===filter)&&
    (p.models.some(m=>matches(p,m))||!kind&&[p.name,...(presetFor(p.name)?.aliases||[])].some(n=>n.toLowerCase().includes(term))))
  const current=visible.find(p=>p.id===selected)||visible[0]
  const preset=pendingPreset(current)
  const models=current?.models.filter(m=>matches(current,m))||[]
  const currentPage=Math.min(page,Math.max(1,Math.ceil(models.length/6)))
  const reset=()=>{setQ('');setKind('');setFilter('');setPage(1)}
  function open(next:Editor){
    setError('');setNotice('');setDiscovered([]);setPicked([]);setEditor(next)
    const p=next.provider
    const m='model' in next?next.model:undefined
    const template=next.type==='provider'?next.preset:undefined
    const connection=template?suggestedConnection(template,data?.connections||[]):undefined
    setName(next.type==='provider'?p?.name||template?.name||'':m?.alias||'')
    setUrl(p?.base_url||connection?.base_url||template?.baseUrl||'');setRef(p?.connection_ref||connection?.ref||'')
    setEnabled(next.type==='provider'?p?.enabled??true:m?.enabled??true)
    setModelId(m?.model_id||'');setModelKind(m?.kind||'llm')
  }
  async function run(work:()=>Promise<void>,close=true){
    if(busy)return
    setBusy(true);setError('');setNotice('')
    try{await work();if(close){setEditor(undefined);await Promise.all([queries.invalidateQueries({queryKey:['providers',session.user.id]}),queries.invalidateQueries({queryKey:['available-api-models']})])}}
    catch(e){setError(e instanceof Error?e.message:'操作失败')}
    finally{setBusy(false)}
  }
  const providerSpec=(p:Provider,enabled:boolean):ApiBody<'/api/admin/providers/{provider_id}','patch'>=>({name:p.name,base_url:p.base_url,connection_ref:p.connection_ref,enabled,version:p.version})
  const modelSpec=(m:Model,enabled:boolean):ApiBody<'/api/admin/providers/{provider_id}/models/{model_id}','patch'>=>({model_id:m.model_id,alias:m.alias,kind:m.kind,enabled,version:m.version})
  function save(){
    if(!editor)return
    void run(async()=>{
      const p=editor.provider
      if(editor.type==='provider'){
        const spec={name:name.trim(),base_url:url.trim(),connection_ref:ref||null,enabled} satisfies ApiBody<'/api/admin/providers','post'>
        const result=await request<Provider>(p?root+'/'+p.id:root,session.csrf,p?{...spec,version:p.version}:spec,p?'PATCH':'POST')
        setSelected(result.id);reset()
      }else if(editor.type==='model'){
        const m=editor.model
        const spec={model_id:modelId.trim(),alias:name.trim(),kind:modelKind,enabled} satisfies ApiBody<'/api/admin/providers/{provider_id}/models','post'>
        await request(root+'/'+editor.provider.id+'/models'+(m?'/'+m.id:''),session.csrf,m?{...spec,version:m.version}:spec,m?'PATCH':'POST')
        reset()
      }else if(editor.type==='delete'){
        const m=editor.model
        await request(root+'/'+editor.provider.id+(m?'/models/'+m.id:'')+'?version='+(m?.version??editor.provider.version),session.csrf,undefined,'DELETE')
      }else if(editor.type==='import'){
        await request(root+'/'+editor.provider.id+'/import',session.csrf,{model_ids:picked,kind:modelKind} satisfies ApiBody<'/api/admin/providers/{provider_id}/import','post'>,'POST')
        reset()
      }
    })
  }
  function discover(p:Provider){
    void run(async()=>{
      const result=await request<ApiResponse<'/api/admin/providers/{provider_id}/discover','post'>>(root+'/'+p.id+'/discover',session.csrf,undefined,'POST')
      setDiscovered(result.model_ids)
      setNotice('目录连接成功，返回 '+result.model_ids.length+' 个模型标识。未验证实际推理能力。')
    },false)
  }
  const actions=(m:Model)=><div className="tools"><Button type="link" onClick={()=>current&&open({type:'model',provider:current,model:m})}>编辑</Button><Button type="link" disabled={busy} onClick={()=>current&&void run(async()=>{await request(root+'/'+current.id+'/models/'+m.id,session.csrf,modelSpec(m,!m.enabled),'PATCH')})}>{m.enabled?'停用':'启用'}</Button></div>
  if(session.user.role!=='admin')return <Alert type="error" message="无权查看模型供应商"/>
  return <>
    <div className="title"><div><h1>模型供应商</h1><p>管理语言模型（LLM）和语音识别模型（ASR）。</p></div><Button type="primary" icon={<Icon name="Plus"/>} onClick={()=>open({type:'provider'})}>添加供应商</Button></div>
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="无法读取供应商" action={<Button onClick={()=>list.refetch()}>重试</Button>}/>:<>
      <div className="title"><div className="tools">{[['','全部'],['llm','LLM'],['asr','ASR']].map(([v,label])=><Button key={label} type={kind===v?'primary':'default'} aria-pressed={kind===v} onClick={()=>{setKind(v);setPage(1)}}>{label}</Button>)}</div><div className="filters"><Input allowClear prefix={<Icon name="Search"/>} aria-label="搜索供应商、模型或别名" placeholder="搜索供应商、模型或别名" value={q} onChange={e=>{setQ(e.target.value);setPage(1)}}/><Select aria-label="供应商状态" value={filter} options={['','已启用','未配置','已停用'].map(v=>({value:v,label:v||'全部状态'}))} onChange={v=>{setFilter(v);setPage(1)}}/></div></div>
      {!editor&&error&&<Alert type="error" message={error}/>}
      {!current?<section className="panel"><h2>供应商</h2><Empty description="没有匹配的供应商或模型"><Button onClick={reset}>重置筛选</Button></Empty></section>:<div className="providerLayout">
        <section className="panel providerRail"><div className="title"><h2>供应商</h2><Tag>{visible.length}</Tag></div>{visible.map(p=><Button key={p.id} className="providerPick" type={current.id===p.id?'primary':'text'} aria-pressed={current.id===p.id} icon={<ProviderLogo name={p.name}/>} onClick={()=>{setSelected(p.id);setPage(1)}}><span>{p.name}<small>{p.models.length} 个模型 · {status(p)}</small></span></Button>)}</section>
        <div className="providerMain"><section className="panel"><div className="title"><div className="identity"><i><ProviderLogo name={current.name}/></i><div><h2>{current.name}</h2><span className={'state '+(current.enabled&&current.configured?'active':'')}>{status(current)}</span></div></div><div className="tools"><Button icon={<Icon name="Settings2"/>} onClick={()=>open(preset?{type:'provider',preset}:{type:'provider',provider:current})}>连接配置</Button>{!preset&&<Button disabled={busy} onClick={()=>void run(async()=>{await request(root+'/'+current.id,session.csrf,providerSpec(current,!current.enabled),'PATCH')})}>{current.enabled?'停用':'启用'}</Button>}</div></div>
          <div className="providerFacts"><div><small>连接地址</small><code>{current.base_url}</code></div><div><small>可选 LLM</small><b>{choices.data&&!choices.error?current.models.filter(m=>selectable.has(m.id)).length:'—'}</b></div><div><small>引用应用</small><b>—</b></div></div></section>
          <section className="panel"><div className="title"><h2>模型目录</h2><div className="tools"><Button disabled={!current.configured||!current.enabled} onClick={()=>open({type:'import',provider:current})}>批量导入</Button><Button type="primary" disabled={!!preset} icon={<Icon name="Plus"/>} onClick={()=>open({type:'model',provider:current})}>添加模型</Button></div></div>
            {!models.length?<Empty description={preset?"内置供应商，保存连接配置后可添加或导入模型。":"尚无匹配模型，可手动添加或批量导入。"}/>:<><div className="wide"><Table<Model> flat rowKey="id" dataSource={models.slice((currentPage-1)*6,currentPage*6)} pagination={false} columns={[{title:'别名 / 模型 ID',render:(_,m)=><div><Button type="link" onClick={()=>open({type:'model',provider:current,model:m})}>{m.alias}</Button><small><code>{m.model_id}</code></small></div>},{title:'类型',render:(_,m)=><Tag>{kinds[m.kind]}</Tag>},{title:'应用绑定',render:(_,m)=>routeState(m)},{title:'状态',render:(_,m)=>state(m.enabled)},{title:'操作',render:(_,m)=>actions(m)}]}/></div><div className="narrow">{models.slice((currentPage-1)*6,currentPage*6).map(m=><article key={m.id}><div className="title"><b>{m.alias}</b>{state(m.enabled)}</div><code>{m.model_id}</code><Tag>{kinds[m.kind]}</Tag><small>{routeState(m)}</small>{actions(m)}</article>)}</div><div className="title"><small>共 {models.length} 个模型</small><Pagination simple current={currentPage} total={models.length} pageSize={6} hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div></>}
          </section><Notice>已启用的 LLM 须有服务端路由才可绑定应用。启用托管 API 级联后，登记模型即可供应用选择，无需逐模型修改 Worker 环境变量。可绑定不代表实际推理测试通过；凭据仍由服务器管理。</Notice>
        </div></div>}
    </>}
    <Dialog open={!!editor} title={editor?.type==='provider'?(editor.provider||editor.preset?'连接配置':'添加供应商'):editor?.type==='model'?(editor.model?'编辑模型':'添加模型'):editor?.type==='import'?'批量导入':'确认删除'} confirmLoading={busy} danger={editor?.type==='delete'} okText={editor?.type==='import'?'导入所选模型':editor?.type==='delete'?'删除':'保存'} okButtonProps={{disabled:editor?.type==='provider'?(!name.trim()||!url.trim()):editor?.type==='model'?!modelId.trim():editor?.type==='import'?!picked.length:false}} onOk={save} onCancel={()=>{if(!busy)setEditor(undefined)}}>
      {editor&&<div className="appForm">
        {editor.type==='provider'&&<><label>供应商名称<Input autoFocus readOnly={!!editor.preset} maxLength={64} value={name} onChange={e=>setName(e.target.value)}/></label><label>服务器 URL<Input maxLength={1024} value={url} onChange={e=>{setUrl(e.target.value);setRef('')}} placeholder="https://gateway.example.com/v1"/></label><label>服务端连接<Select aria-label="服务端连接" value={ref} options={[{value:'',label:'暂不绑定'},...(data?.connections||[]).map(c=>({value:c.ref,label:c.ref+(c.has_key?' · 已配置凭据':' · 无密钥')}))]} onChange={v=>{setRef(v);const c=data?.connections.find(c=>c.ref===v);if(c)setUrl(c.base_url)}}/></label><Notice>API Key 仅由服务器环境变量管理；不从浏览器录入或返回。绑定服务端连接后可发现模型目录。{editor.preset?.local&&'自托管地址必须从 Console API 容器可达，请按实际部署修改示例地址。'}</Notice>{editor.provider&&<Button danger onClick={()=>editor.provider&&open({type:'delete',provider:editor.provider})}>删除供应商</Button>}</>}
        {editor.type==='model'&&<><label>模型类型<Select aria-label="模型类型" value={modelKind} options={[{value:'llm',label:'LLM'},{value:'asr',label:'ASR'}]} onChange={setModelKind}/></label><label>上游模型 ID<Input autoFocus maxLength={120} value={modelId} onChange={e=>setModelId(e.target.value)}/></label><label>模型别名<Input maxLength={120} value={name} onChange={e=>setName(e.target.value)} placeholder="默认与模型 ID 相同"/></label><Notice>使用供应商的服务端连接。</Notice>{editor.model&&<Button danger onClick={()=>open({type:'delete',provider:editor.provider,model:editor.model})}>移除模型</Button>}</>}
        {editor.type==='import'&&<><Button loading={busy} onClick={()=>discover(editor.provider)}>获取模型目录 / 验证连接</Button>{notice&&<Alert type="success" message={notice}/>}<label>导入类型<Select aria-label="导入类型" value={modelKind} options={[{value:'llm',label:'LLM'},{value:'asr',label:'ASR'}]} onChange={setModelKind}/></label><label>选择模型（最多 100 个）<Select mode="multiple" aria-label="选择模型" value={picked} maxCount={100} options={discovered.map(id=>({value:id,label:id}))} onChange={setPicked}/></label><Notice>目录不保证模型能力，类型由管理员确认。已登记的模型标识或别名会跳过。</Notice></>}
        {editor.type==='delete'&&<p>确认移除「{editor.model?.alias||editor.provider.name}」？{!editor.model&&'同时删除本地模型目录。'}不会删除上游模型或服务端凭据。</p>}
        {error&&<Alert type="error" message={error}/>}
      </div>}
    </Dialog>
  </>
}
