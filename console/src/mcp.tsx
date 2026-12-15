import { useLayoutEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Drawer, Empty, Icon, Input, Notice, Select, Spin, Tag } from './ui'
import { queries, request, type Session } from './client'
import { containsMask, maskedAuthorization, maskedEndpoint } from './credential-preview'
import './mcp.css'

import type { ApiBody, ApiResponse } from './api-contract'

type Catalog=ApiResponse<'/api/admin/mcp'>
type Server=Catalog['servers'][number]
type Tool=Server['tools'][number]
type Grants=ApiResponse<'/api/me/apps/{aid}/mcp'>
type Inspection=ApiResponse<'/api/admin/mcp/{sid}/tools/{tid}/inspect','post'>
const root='/api/admin/mcp'
const toggle=(values:string[],id:string)=>values.includes(id)?values.filter(v=>v!==id):[...values,id]

// Trusted, bundled brand fallback for the known public endpoint. No credential
// or upstream URL is sent to a browser-side favicon service.
const juheLogo=new URL('../../docs/design/console/ui/mcp-logos/juhe.svg',import.meta.url).href
function ServiceLogo({server}:{server?:Server}){
  const remote=server?.icon_data||''
  const [failed,setFailed]=useState<string[]>([])
  const valid=/^data:image\/(?:png|jpeg|gif|webp|x-icon);base64,[A-Za-z0-9+/=]+$/.test(remote)
  const fallback=server?.endpoint_host.toLowerCase()==='mcp.juhe.cn'?juheLogo:''
  const source=[valid?remote:'',fallback].find(value=>value&&!failed.includes(value))
  return <span className="mcpLogo" aria-hidden="true">{source?<img alt="" src={source} onError={()=>setFailed(previous=>[...previous,source])}/>:<Icon name="Workflow" size={24}/>}</span>
}
function Status({server}:{server:Server}){
  return <span className={'state '+(server.enabled&&server.configured?'active':'')}>{!server.configured?'连接缺失':server.enabled?'已启用':'已停用'}</span>
}
function updatedAt(value?:string|null){
  if(!value)return '尚未更新'
  const date=new Date(value), minutes=Math.floor((Date.now()-date.getTime())/60000)
  if(!Number.isFinite(minutes))return '尚未更新'
  if(minutes<1)return '更新于 刚刚'
  if(minutes<60)return '更新于 '+minutes+' 分钟前'
  if(minutes<1440)return '更新于 '+Math.floor(minutes/60)+' 小时前'
  if(minutes<10080)return '更新于 '+Math.floor(minutes/1440)+' 天前'
  return '更新于 '+date.toLocaleDateString('zh-CN')
}
function object(value:unknown):Record<string,unknown>{
  return value&&typeof value==='object'&&!Array.isArray(value)?value as Record<string,unknown>:{}
}
function SchemaDetails({json}:{json:string}){
  let schema:Record<string,unknown>
  try{schema=object(JSON.parse(json))}catch{return <Alert type="warning" message="工具 Schema 无法解析，请更新目录。"/>}
  const properties=Object.entries(object(schema.properties))
  const required=new Set(Array.isArray(schema.required)?schema.required:[])
  return <>
    <div className="title mcpParameterTitle"><h2>参数</h2><small>{properties.length} 个</small></div>
    {properties.length?properties.map(([name,value])=>{
      const p=object(value)
      const type=typeof p.type==='string'?p.type:Array.isArray(p.type)?p.type.join(' / '):'—'
      return <div className="mcpParameter" key={name}><div className="tools"><b className="mcpMono">{name}</b><Tag>{type}</Tag>{required.has(name)?<span className="mcpRequired">必填</span>:<small>可选</small>}</div>
        {typeof p.description==='string'&&<p>{p.description}</p>}</div>
    }):<p>未声明具名参数。</p>}
    <details className="mcpSchema"><summary>查看原始 Schema</summary><pre className="snippet">{JSON.stringify(schema,null,2)}</pre></details>
  </>
}
function ToolDetails({server,tool,session}:{server:Server;tool:Tool;session:Session}){
  // Old catalogs have no cached schema. The read-only legacy inspection route
  // obtains the declaration without executing tools/call.
  const missing=!tool.schema_json
  const inspection=useQuery({queryKey:['mcp-schema',session.user.id,server.id,server.version,tool.id],
    queryFn:({signal})=>request<Inspection>(root+'/'+server.id+'/tools/'+tool.id+'/inspect',session.csrf,{version:server.version,confirm:false},'POST',signal),
    enabled:missing&&server.enabled&&server.configured,refetchOnWindowFocus:false,retry:false})
  const schema=tool.schema_json||inspection.data?.schema_json
  return <div className="appForm mcpDetails">
    <div className="tools"><h2 className="mcpMono">{tool.name}</h2><Tag>{server.name}</Tag></div>
    <p>{tool.description||inspection.data?.description||'暂无工具说明'}</p>
    {schema?<SchemaDetails json={schema}/>:inspection.isFetching?<Spin/>:inspection.isError?<Alert type="error" message="读取工具声明失败" action={<Button onClick={()=>void inspection.refetch()}>重试</Button>}/>:<Notice>尚未保存工具声明，请启用服务后更新目录。</Notice>}
  </div>
}

export default function McpPanel({session}:{session:Session}){
  const list=useQuery({queryKey:['mcp',session.user.id],queryFn:()=>request<Catalog>(root),enabled:session.user.role==='admin'})
  const [q,setQ]=useState('')
  const [filter,setFilter]=useState('')
  const [selectedId,setSelectedId]=useState<string>()
  const [editor,setEditor]=useState<'new'|'edit'|'delete'|'tool'>()
  const [editing,setEditing]=useState<Server>()
  const [toolId,setToolId]=useState<string>()
  const [name,setName]=useState('')
  const [label,setLabel]=useState('')
  const [endpoint,setEndpoint]=useState('')
  const [authorization,setAuthorization]=useState('')
  const [busy,setBusy]=useState(false)
  const guard=useRef(false)
  const returnFocus=useRef<HTMLElement|null>(null)
  const drawerBody=useRef<HTMLDivElement|null>(null)
  const pendingDrawerFocus=useRef<HTMLElement|null>(null)
  const [error,setError]=useState('')
  const [notice,setNotice]=useState('')
  const selected=list.data?.servers.find(s=>s.id===selectedId)
  const detailTool=selected?.tools.find(t=>t.id===toolId)
  const oldEndpoint=maskedEndpoint(editing)
  const oldAuth=maskedAuthorization(editing)
  // A native button loses focus when disabled during an async operation.
  // Restore focus after React has re-enabled the action, so the Drawer
  // receives keyboard events (including Escape) instead of the page body.
  useLayoutEffect(()=>{
    if(busy||editor||!selectedId)return
    const target=pendingDrawerFocus.current
    if(!target)return
    pendingDrawerFocus.current=null
    if(drawerBody.current?.contains(target)&&!target.matches(':disabled,[aria-disabled="true"]')){
      target.focus({preventScroll:true})
    }else{
      drawerBody.current?.focus({preventScroll:true})
    }
  },[busy,editor,selectedId])
  function open(mode:'new'|'edit'|'delete'|'tool',server?:Server,tool?:Tool){
    setEditor(mode);setEditing(server);setToolId(tool?.id)
    setName(server?.name||'');setLabel(server?.label||'')
    setEndpoint(maskedEndpoint(server));setAuthorization(maskedAuthorization(server));setError('');setNotice('')
  }
  function closeEditor(){
    if(guard.current)return
    setEditor(undefined);setEditing(undefined);setEndpoint('');setAuthorization('');setError('')
  }
  function openDrawer(server:Server,trigger:HTMLElement){
    returnFocus.current=trigger;pendingDrawerFocus.current=null;setSelectedId(server.id);setError('');setNotice('')
  }
  function closeDrawer(){
    if(guard.current||editor)return
    pendingDrawerFocus.current=null;setSelectedId(undefined);setError('');setNotice('')
  }
  async function refresh(){
    await Promise.all([queries.invalidateQueries({queryKey:['mcp',session.user.id]}),
      queries.invalidateQueries({queryKey:['apps']}),queries.invalidateQueries({queryKey:['app-mcp']}),
      queries.invalidateQueries({queryKey:['mcp-schema',session.user.id]})])
  }
  async function run(work:()=>Promise<void>){
    if(guard.current)return
    guard.current=true;setBusy(true);setError('');setNotice('')
    try{await work()}
    catch(e){setError(e instanceof Error?e.message:'操作失败')}
    finally{guard.current=false;setBusy(false)}
  }
  async function discover(server:Server){
    await request<Server>(root+'/'+server.id+'/discover',session.csrf,undefined,'POST')
    await refresh()
  }
  function save(){
    if(editor==='delete'&&editing){
      void run(async()=>{
        await request(root+'/'+editing.id+'?version='+editing.version,session.csrf,undefined,'DELETE')
        setEditor(undefined);setEditing(undefined);setSelectedId(undefined);setEndpoint('');setAuthorization('')
        await refresh()
      })
      return
    }
    if(editor!=='new'&&editor!=='edit')return
    const value=endpoint.trim(),auth=authorization.trim()
    if(!name.trim()||!/^[-_a-zA-Z0-9]+$/.test(label.trim())||!value){setError('请填写服务名称、有效的工具前缀和 Endpoint。');return}
    const endpointChanged=value!==oldEndpoint,authChanged=auth!==oldAuth
    if((endpointChanged&&containsMask(value))||(authChanged&&containsMask(auth))){setError('请输入完整的新凭据，不要保留脱敏占位符。');return}
    if(editing&&endpointChanged&&editing.has_authorization&&!authChanged){setError('更改 Endpoint 时，请重新填写 Authorization 或清空。');return}
    void run(async()=>{
      const common={name:name.trim(),label:label.trim(),enabled:editing?.enabled??true}
      const changed=endpointChanged||authChanged||label.trim()!==editing?.label
      let saved:Server
      if(editing){
        const spec={...common,version:editing.version,...(endpointChanged?{endpoint:value}:{}),...(authChanged?{authorization:auth}:{})} satisfies ApiBody<'/api/admin/mcp/{sid}','patch'>
        saved=await request<Server>(root+'/'+editing.id,session.csrf,spec,'PATCH')
      }else{
        const spec={...common,endpoint:value,authorization:auth} satisfies ApiBody<'/api/admin/mcp','post'>
        saved=await request<Server>(root,session.csrf,spec,'POST')
      }
      setEditor(undefined);setEditing(undefined);setEndpoint('');setAuthorization('')
      await refresh()
      // Registration and connection changes discover the directory automatically.
      // Saving is committed even if the upstream is temporarily unreachable.
      if(changed&&saved.enabled){
        try{await discover(saved)}
        catch{setNotice('服务已保存，但未能更新工具目录。请打开服务详情重试。')}
      }
    })
  }
  function setEnabled(server:Server){
    void run(async()=>{
      await request(root+'/'+server.id,session.csrf,{name:server.name,label:server.label,enabled:!server.enabled,version:server.version},'PATCH')
      await refresh()
    })
  }
  const servers=(list.data?.servers||[]).filter(s=>(!filter||(filter==='enabled')===s.enabled)&&
    [s.name,s.label,...s.tools.map(t=>t.name)].join(' ').toLowerCase().includes(q.trim().toLowerCase()))
  const feedback=<>{error&&<Alert type="error" message={error}/>}
    {notice&&<Alert type="warning" message={notice}/>}</>
  if(session.user.role!=='admin')return <Alert type="error" message="无权管理 MCP"/>
  return <>
    <div className="title"><div><h1>MCP</h1><p>统一注册 MCP 服务，管理工具目录。</p></div><Button type="primary" icon={<Icon name="Plus"/>} disabled={busy} onClick={()=>open('new')}>注册 MCP 服务</Button></div>
    <div className="filters mcpFilters"><Input allowClear prefix={<Icon name="Search"/>} value={q} aria-label="搜索服务或工具" placeholder="搜索服务或工具" onChange={e=>setQ(e.target.value)}/><Select aria-label="服务状态" value={filter} options={[{value:'',label:'全部状态'},{value:'enabled',label:'已启用'},{value:'disabled',label:'已停用'}]} onChange={setFilter}/></div>
    {!editor&&!selected&&feedback}
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="无法读取 MCP 目录" action={<Button onClick={()=>void list.refetch()}>重试</Button>}/>:!servers.length?<section className="panel"><Empty description="暂无匹配的 MCP 服务">{(q||filter)&&<Button onClick={()=>{setQ('');setFilter('')}}>清除筛选</Button>}</Empty></section>:<div className="mcpCards">{servers.map(s=>
      <button className="panel mcpCard" type="button" key={s.id} aria-haspopup="dialog" onClick={e=>openDrawer(s,e.currentTarget)}>
        <span className="mcpIdentity"><ServiceLogo server={s}/><span><strong>{s.name}</strong><small>{s.label}</small></span></span>
        <span className="mcpCardFoot"><span><span>{s.tools.length} 个工具 · 引用 {s.app_count} 个应用</span><small title={s.discovered_at?new Date(s.discovered_at).toLocaleString():undefined}>{updatedAt(s.discovered_at)}</small></span><Status server={s}/></span>
      </button>)}</div>}
    <Drawer open={!!selected} returnFocus={returnFocus} title={selected&&<span className="mcpIdentity"><ServiceLogo server={selected}/><span><strong>{selected.name}</strong><small>{selected.label}</small></span></span>}
      onClose={closeDrawer} maskClosable={!busy&&!editor} keyboard={!busy&&!editor} closable={!busy&&!editor}>
      {selected&&<div className="mcpDrawer" ref={drawerBody} tabIndex={-1}>
        <div className="mcpConnection"><div className="title"><small>Endpoint</small><Status server={selected}/></div><code>{maskedEndpoint(selected)||'未配置'}</code>
          {selected.has_authorization&&<div><small>Authorization</small><code>{maskedAuthorization(selected)}</code></div>}</div>
        <div className="title"><small>引用 {selected.app_count} 个应用</small><div className="tools"><Button icon={<Icon name="Settings2"/>} disabled={busy} onClick={()=>open('edit',selected)}>管理服务</Button><Button disabled={busy||(!selected.enabled&&!selected.configured)} onClick={e=>{pendingDrawerFocus.current=e.currentTarget;setEnabled(selected)}}>{selected.enabled?'停用':'启用'}</Button></div></div>
        {!editor&&feedback}
        <div className="title mcpCatalogHeading"><div className="tools"><h2>工具目录</h2><small>{selected.tools.length} 个工具</small></div><Button size="small" icon={<Icon name="RotateCcw" size={16}/>} disabled={busy||!selected.enabled||!selected.configured} loading={busy&&!editor} onClick={e=>{pendingDrawerFocus.current=e.currentTarget;void run(async()=>{await discover(selected)})}}>更新</Button></div>
        {selected.tools.length?<div className="mcpToolList">{selected.tools.map(t=><button className="mcpTool" type="button" key={t.id} aria-haspopup="dialog" disabled={busy} onClick={()=>open('tool',selected,t)}>
          <span><b className="mcpMono">{t.name}</b><small>{t.description||'点击查看工具说明和参数'}</small></span><Icon name="ChevronRight" size={16}/></button>)}</div>:<Empty description="尚未发现工具"><p>更新目录以获取工具说明和参数。</p></Empty>}
      </div>}
    </Drawer>
    <Dialog open={!!editor} title={editor==='new'?'注册 MCP 服务':editor==='edit'?'管理服务':editor==='delete'?'删除服务':'工具详情'} footer={editor==='tool'?null:undefined}
      confirmLoading={busy} danger={editor==='delete'} okText={editor==='delete'?'删除':'保存'}
      okButtonProps={{disabled:busy||((editor==='new'||editor==='edit')&&(!name.trim()||!label.trim()||!endpoint.trim()))}}
      onOk={save} onCancel={closeEditor} maskClosable={!busy&&editor!=='delete'} keyboard={!busy}>
      {editor==='tool'&&selected&&detailTool?<ToolDetails key={selected.id+':'+selected.version+':'+detailTool.id} session={session} server={selected} tool={detailTool}/>:<div className="appForm mcpEditor">
        {(editor==='new'||editor==='edit')&&<>
          <div className="mcpNameField"><label>服务名称<Input autoFocus value={name} maxLength={64} onChange={e=>setName(e.target.value)} placeholder="例如：聚合数据"/></label><ServiceLogo server={editing}/></div>
          <label>工具命名前缀<Input value={label} maxLength={32} onChange={e=>setLabel(e.target.value)} placeholder="例如 juhe"/></label>
          <label>Endpoint<Input value={endpoint} autoComplete="off" spellCheck={false} maxLength={4096} onChange={e=>setEndpoint(e.target.value)} placeholder="https://mcp.example.com/mcp"/></label>
          <label>Authorization（可选）<Input value={authorization} autoComplete="off" spellCheck={false} maxLength={8192} onChange={e=>setAuthorization(e.target.value)} placeholder="Bearer token"/></label>
          <Notice>支持 Streamable HTTP。配置和凭据加密存储，修改连接后需重新更新工具目录。</Notice>
          {editor==='edit'&&editing&&<div className="mcpDangerZone"><Button danger onClick={()=>open('delete',editing)}>删除服务</Button></div>}
        </>}
        {editor==='delete'&&<p>确认删除「{editing?.name}」及其工具目录和所有应用授权？不会删除上游服务。</p>}
        {error&&<Alert type="error" message={error}/>}
      </div>}
    </Dialog>
  </>
}

export function AppMcpPanel({session,appId,model}:{session:Session;appId:string;model:string}){
  const url='/api/me/apps/'+appId+'/mcp'
  const list=useQuery({queryKey:['app-mcp',session.user.id,appId],queryFn:()=>request<Grants>(url)})
  const [draft,setDraft]=useState<string[]>()
  const [version,setVersion]=useState<number>()
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [saved,setSaved]=useState(false)
  const picked=draft??list.data?.tools.filter(t=>t.selected).map(t=>t.id)??[]
  async function save(){
    if(!list.data||busy||!draft)return
    setBusy(true);setError('');setSaved(false)
    try{await request(url,session.csrf,{version:version??list.data.version,tool_ids:picked} satisfies ApiBody<'/api/me/apps/{aid}/mcp','patch'>,'PATCH')
      await list.refetch();await queries.invalidateQueries({queryKey:['apps',session.user.id]});setDraft(undefined);setVersion(undefined);setSaved(true)
    }catch(e){setError(e instanceof Error?e.message:'保存失败')}
    finally{setBusy(false)}
  }
  return <div className="appSplit"><section className="panel"><h2>云端 MCP 工具</h2><p>同一应用的所有密钥共享授权。新应用默认未授权。</p>
    {model==='minicpm-o'?<Notice>当前端到端模式未开放工具。</Notice>:list.isPending?<Spin/>:list.error?<Alert type="error" message="读取授权失败" action={<Button onClick={()=>list.refetch()}>重试</Button>}/>:!list.data?.tools.length?<Empty description="暂无可选云端工具"/>:<>
      {list.data.tools.map(t=><label className="mcpCheck" key={t.id}><input type="checkbox" checked={picked.includes(t.id)} disabled={busy||(!t.available&&!picked.includes(t.id))} onChange={()=>{if(!draft)setVersion(list.data?.version);setDraft(toggle(picked,t.id));setSaved(false)}}/><span>{t.name}<small>{t.server}{!t.available?' · 暂不可用':''}</small></span></label>)}
      <div className="tools"><Button disabled={!draft||busy} onClick={()=>{setDraft(undefined);setVersion(undefined);setError('');void list.refetch()}}>重置</Button><Button type="primary" loading={busy} disabled={!draft||picked.length>32} onClick={()=>void save()}>保存授权（{picked.length}/32）</Button></div></>}
    {error&&<Alert type="error" message={error}/>}
    {saved&&<Alert type="success" message="授权配置已保存"/>}
    <Notice>{list.data?.executor_enabled?'新连接将按当前授权加载工具，运行时重新复核权限。':'当前推理模式或部署尚未启用网关执行器，仅保存授权配置。'}</Notice></section><section className="panel"><h2>客户端 Function</h2><p>客户端可按会话注册 Function，由客户端执行并回传结果。无需在全局 MCP 中创建。</p><Notice>启用网关执行器时，云端和客户端 Function 名称不能重复。</Notice></section></div>
}
