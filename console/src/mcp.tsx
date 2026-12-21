import { useLayoutEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Drawer, Empty, Icon, Input, Notice, Select, Spin, Switch, Tag } from './ui'
import { formatTime, queries, request, type Session } from './client'
import { containsMask, maskedAuthorization, maskedEndpoint } from './credential-preview'
import './mcp.css'

import type { ApiBody, ApiResponse } from './api-contract'

type Catalog=ApiResponse<'/api/admin/mcp'>
type Server=Catalog['servers'][number]
type Tool=Server['tools'][number]
type Inspection=ApiResponse<'/api/admin/mcp/{sid}/tools/{tid}/inspect','post'>
const root='/api/admin/mcp'
const toggle=(values:string[],id:string)=>values.includes(id)?values.filter(v=>v!==id):[...values,id]

function ServiceLogo({server}:{server?:Server}){
  const source=server?.icon_data||''
  const [failed,setFailed]=useState<string>()
  const valid=/^data:image\/(?:png|jpeg|gif|webp|x-icon);base64,[A-Za-z0-9+/=]+$/.test(source)
  return <span className="mcpLogo" aria-hidden="true">{valid&&failed!==source?<img alt="" src={source} onError={()=>setFailed(source)}/>:<Icon name="Mcp" size={24}/>}</span>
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
  return '更新于 '+formatTime(value)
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
    enabled:session.user.role==='admin'&&missing&&server.enabled&&server.configured,refetchOnWindowFocus:false,retry:false})
  const schema=tool.schema_json||inspection.data?.schema_json
  return <div className="appForm mcpDetails">
    <div className="tools"><h2 className="mcpMono">{tool.name}</h2><Tag>{server.name}</Tag></div>
    <p>{tool.description||inspection.data?.description||'暂无工具说明'}</p>
    {schema?<SchemaDetails json={schema}/>:inspection.isFetching?<Spin/>:inspection.isError?<Alert type="error" message="读取工具声明失败" action={<Button onClick={()=>void inspection.refetch()}>重试</Button>}/>:<Notice>尚未保存工具声明，请启用服务后更新目录。</Notice>}
  </div>
}

export default function McpPanel({session}:{session:Session}){
  const admin=session.user.role==='admin'
  const catalogUrl=admin?root:'/api/me/mcp'
  const list=useQuery({queryKey:['mcp',session.user.id,session.user.role],queryFn:()=>request<Catalog>(catalogUrl)})
  const [allowlist,setAllowlist]=useState<{version:number;ids:string[]}>()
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
  const allowedIds=allowlist?.ids??selected?.tools.filter(tool=>tool.enabled).map(tool=>tool.id)??[]
  const detailTool=selected?.tools.find(t=>t.id===toolId)
  const legacy=editing&&editing.label===label&&!/^[a-z0-9_-]{1,24}$/.test(label)
  const labelError=legacy||!label?'':!/^[a-z0-9_-]{1,24}$/.test(label)?'服务标识格式不正确。':
    list.data?.servers.some(s=>s.id!==editing?.id&&s.label===label)?'该服务标识已被使用。':''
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
    setAllowlist(undefined);returnFocus.current=trigger;pendingDrawerFocus.current=null;setSelectedId(server.id);setError('');setNotice('')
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
  function saveTools(server:Server){
    if(!allowlist)return
    void run(async()=>{
      await request(catalogUrl+'/'+server.id+'/tools',session.csrf,
        {version:allowlist.version,tool_ids:allowlist.ids},'PATCH')
      setAllowlist(undefined)
      await refresh()
    })
  }
  function save(){
    if(!admin&&editing&&editor==='edit'){
      void run(async()=>{
        await request(catalogUrl+'/'+editing.id,session.csrf,{name:name.trim(),version:editing.version},'PATCH')
        setEditor(undefined)
        setEditing(undefined)
        await refresh()
      })
      return
    }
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
    if(!name.trim()||!label||labelError||!value){setError('请填写服务名称、有效的服务标识和 Endpoint。');return}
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
  return <>
    <div className="title"><div><h1>MCP</h1><p>所有已启用用户均可编辑服务名称和开放工具。更改会影响引用此服务的应用。</p></div>{admin&&<Button type="primary" icon={<Icon name="Plus"/>} disabled={busy} onClick={()=>open('new')}>注册 MCP 服务</Button>}</div>
    <div className="filters mcpFilters"><Input allowClear prefix={<Icon name="Search"/>} value={q} aria-label="搜索服务或工具" placeholder="搜索服务或工具" onChange={e=>setQ(e.target.value)}/><Select aria-label="服务状态" value={filter} options={[{value:'',label:'全部状态'},{value:'enabled',label:'已启用'},{value:'disabled',label:'已停用'}]} onChange={setFilter}/></div>
    {!editor&&!selected&&feedback}
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="无法读取 MCP 目录" action={<Button onClick={()=>void list.refetch()}>重试</Button>}/>:!servers.length?<section className="panel"><Empty description="暂无匹配的 MCP 服务">{(q||filter)&&<Button onClick={()=>{setQ('');setFilter('')}}>清除筛选</Button>}</Empty></section>:<div className="mcpCards">{servers.map(s=>
      <button className="panel mcpCard" type="button" key={s.id} aria-haspopup="dialog" onClick={e=>openDrawer(s,e.currentTarget)}>
        <span className="mcpIdentity"><ServiceLogo server={s}/><span><strong>{s.name}</strong><small>{s.label}</small></span></span>
        <span className="mcpCardFoot"><span><span>{s.tools.length} 个工具 · 引用 {s.app_count} 个应用</span><small title={s.discovered_at?formatTime(s.discovered_at):undefined}>{updatedAt(s.discovered_at)}</small></span><Status server={s}/></span>
      </button>)}</div>}
    <Drawer open={!!selected} returnFocus={returnFocus} title={selected&&<span className="mcpIdentity"><ServiceLogo server={selected}/><span><strong>{selected.name}</strong><small>{selected.label}</small></span></span>}
      onClose={closeDrawer} maskClosable={!busy&&!editor} keyboard={!busy&&!editor} closable={!busy&&!editor}>
      {selected&&<div className="mcpDrawer" ref={drawerBody} tabIndex={-1}>
        {admin&&<div className="mcpConnection"><div className="title"><small>Endpoint</small><Status server={selected}/></div><code>{maskedEndpoint(selected)||'未配置'}</code>
          {selected.has_authorization&&<div><small>Authorization</small><code>{maskedAuthorization(selected)}</code></div>}</div>}
        <div className="title"><small>引用 {selected.app_count} 个应用</small><div className="tools"><Button icon={<Icon name="Settings2"/>} disabled={busy||!!allowlist} onClick={()=>open('edit',selected)}>管理服务</Button>{admin&&<Button disabled={busy||(!selected.enabled&&!selected.configured)} onClick={e=>{pendingDrawerFocus.current=e.currentTarget;setEnabled(selected)}}>{selected.enabled?'停用':'启用'}</Button>}</div></div>
        {!editor&&feedback}
        <div className="title mcpCatalogHeading"><div className="tools"><h2>工具目录</h2><small>{selected.tools.length} 个工具</small></div>{admin&&<Button size="small" icon={<Icon name="RotateCcw" size={16}/>} disabled={busy||!!allowlist||!selected.enabled||!selected.configured} loading={busy&&!editor} onClick={e=>{pendingDrawerFocus.current=e.currentTarget;void run(async()=>{await discover(selected)})}}>更新</Button>}</div>
        {selected.tools.length?<div className="mcpToolList">{selected.tools.map(t=>
          <div className="mcpToolRow" key={t.id}><button className="mcpTool" type="button" aria-haspopup="dialog" disabled={busy} onClick={()=>open('tool',selected,t)}>
          <span><b className="mcpMono">{t.name}</b><small>{t.description||'点击查看工具说明和参数'}</small></span><Icon name="ChevronRight" size={16}/></button>
          <Switch aria-label={'开放 '+t.name} disabled={busy} checked={allowedIds.includes(t.id)}
            onChange={on=>setAllowlist({version:allowlist?.version??selected.version,ids:on?[...allowedIds,t.id]:allowedIds.filter(id=>id!==t.id)})}/>
          </div>)}
          {allowlist&&<><Notice>关闭工具将移除所有应用对它的授权。</Notice><div className="tools">
            <Button disabled={busy} onClick={()=>setAllowlist(undefined)}>取消</Button>
            <Button type="primary" loading={busy} onClick={()=>saveTools(selected)}>保存白名单</Button>
          </div></>}
          </div>:<Empty description="尚未发现工具"><p>更新目录以获取工具说明和参数。</p></Empty>}
      </div>}
    </Drawer>
    <Dialog open={!!editor} title={editor==='new'?'注册 MCP 服务':editor==='edit'?'管理服务':editor==='delete'?'删除服务':'工具详情'} footer={editor==='tool'?null:undefined}
      confirmLoading={busy} danger={editor==='delete'} okText={editor==='delete'?'删除':'保存'}
      okButtonProps={{disabled:busy||((editor==='new'||editor==='edit')&&(!name.trim()||admin&&(!!labelError||!label.trim()||!endpoint.trim())))}}
      onOk={save} onCancel={closeEditor} maskClosable={!busy&&editor!=='delete'} keyboard={!busy}>
      {editor==='tool'&&selected&&detailTool?<ToolDetails key={selected.id+':'+selected.version+':'+detailTool.id} session={session} server={selected} tool={detailTool}/>:<div className="appForm mcpEditor">
        {(editor==='new'||editor==='edit')&&<>
          <div className="mcpNameField"><label>服务名称<Input autoFocus value={name} maxLength={64} onChange={e=>setName(e.target.value)} placeholder="例如：聚合数据"/></label><ServiceLogo server={editing}/></div>
          {admin?<><label>服务标识<Input aria-describedby="service-id-help" aria-invalid={!!labelError} value={label} maxLength={Math.max(24,editing?.label.length??0)} onChange={e=>setLabel(e.target.value)} placeholder="例如 juhe"/></label>
          <small id="service-id-help">MCP 服务器的唯一标识。支持小写字母、数字、下划线和连字符，最多 24 个字符。
            {legacy&&'保留原标识时可继续保存。更换标识时请使用上方格式。'}</small>
          {labelError&&<Alert type="error" message={labelError}/>}
          <label>Endpoint<Input value={endpoint} autoComplete="off" spellCheck={false} maxLength={4096} onChange={e=>setEndpoint(e.target.value)} placeholder="https://mcp.example.com/mcp"/></label>
          <label>Authorization（可选）<Input value={authorization} autoComplete="off" spellCheck={false} maxLength={8192} onChange={e=>setAuthorization(e.target.value)} placeholder="Bearer token"/></label>
          <Notice>支持 Streamable HTTP。配置和凭据加密存储，修改连接后需重新更新工具目录。</Notice>
          {editor==='edit'&&editing&&<div className="mcpDangerZone"><Button danger onClick={()=>open('delete',editing)}>删除服务</Button></div>}</>:<Notice>连接地址和访问凭证由管理员维护。</Notice>}
        </>}
        {editor==='delete'&&<p>确认删除「{editing?.name}」及其工具目录和所有应用授权？不会删除上游服务。</p>}
        {error&&<Alert type="error" message={error}/>}
      </div>}
    </Dialog>
  </>
}
