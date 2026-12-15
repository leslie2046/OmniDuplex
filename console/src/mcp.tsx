import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Empty, Icon, Input, Notice, Select, Spin, Tag } from './ui'
import { queries, request, type Session } from './client'
import './mcp.css'

import type { ApiBody, ApiResponse } from './api-contract'

type Catalog=ApiResponse<'/api/admin/mcp'>
type Server=Catalog['servers'][number]
type Grants=ApiResponse<'/api/me/apps/{aid}/mcp'>
const root='/api/admin/mcp'
const toggle=(values:string[],id:string)=>values.includes(id)?values.filter(v=>v!==id):[...values,id]

export default function McpPanel({session}:{session:Session}){
  const list=useQuery({queryKey:['mcp',session.user.id],queryFn:()=>request<Catalog>(root),enabled:session.user.role==='admin'})
  const [q,setQ]=useState('')
  const [filter,setFilter]=useState('')
  const [editor,setEditor]=useState<'new'|'edit'|'tools'|'delete'|'inspect'>()
  const [selected,setSelected]=useState<Server>()
  const [name,setName]=useState('')
  const [label,setLabel]=useState('')
  const [endpoint,setEndpoint]=useState('')
  const [authorization,setAuthorization]=useState('')
  const [clearAuth,setClearAuth]=useState(false)
  const [owner,setOwner]=useState('')
  const [ownerSearch,setOwnerSearch]=useState('')
  const owners=useQuery({queryKey:['mcp-owners',session.user.id,ownerSearch],enabled:session.user.role==='admin'&&(editor==='new'||editor==='edit'),queryFn:()=>request<ApiResponse<'/api/admin/users'>>('/api/admin/users?status=active&q='+encodeURIComponent(ownerSearch))})
  const [toolId,setToolId]=useState('')
  const [args,setArgs]=useState('{}')
  const [confirmTest,setConfirmTest]=useState(false)
  const [inspection,setInspection]=useState<ApiResponse<'/api/admin/mcp/{sid}/tools/{tid}/inspect','post'>>()
  const [allowed,setAllowed]=useState<string[]>([])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const open=(mode:'new'|'edit'|'tools'|'delete'|'inspect',server?:Server)=>{
    setEditor(mode);setSelected(server);setName(server?.name||'');setLabel(server?.label||'')
    setEndpoint('');setAuthorization('');setClearAuth(false);setOwner(server?.owner_id?.toString()||'');setOwnerSearch('');setToolId(server?.tools[0]?.id||'');setArgs('{}');setConfirmTest(false);setInspection(undefined);setAllowed(server?.tools.filter(t=>t.enabled).map(t=>t.id)||[]);setError('')
  }
  async function run(work:()=>Promise<unknown>,close=true){
    if(busy)return
    setBusy(true);setError('')
    try{await work();if(close){setEditor(undefined);setEndpoint('');setAuthorization('')}await queries.invalidateQueries({queryKey:['mcp',session.user.id]});await queries.invalidateQueries({queryKey:['apps']});await queries.invalidateQueries({queryKey:['app-mcp']})}
    catch(e){setError(e instanceof Error?e.message:'操作失败')}
    finally{setBusy(false)}
  }
  function save(){
    if(editor==='new'||editor==='edit'){
      const common={name:name.trim(),label:label.trim(),enabled:selected?.enabled??true,owner_id:owner.trim()?Number(owner):null}
      if(selected){
        const spec={...common,version:selected.version,...(endpoint.trim()?{endpoint:endpoint.trim()}:{}),
          ...(clearAuth?{authorization:''}:authorization?{authorization}: {})} satisfies ApiBody<'/api/admin/mcp/{sid}','patch'>
        void run(()=>request(root+'/'+selected.id,session.csrf,spec,'PATCH'))
      }else{
        const spec={...common,endpoint:endpoint.trim(),authorization} satisfies ApiBody<'/api/admin/mcp','post'>
        void run(()=>request(root,session.csrf,spec,'POST'))
      }
    }else if(selected&&editor==='tools'){
      void run(()=>request(root+'/'+selected.id+'/tools',session.csrf,{version:selected.version,tool_ids:allowed} satisfies ApiBody<'/api/admin/mcp/{sid}/tools','patch'>,'PATCH'))
    }else if(selected&&editor==='delete'){
      void run(()=>request(root+'/'+selected.id+'?version='+selected.version,session.csrf,undefined,'DELETE'))
    }
  }
  async function inspectTool(execute:boolean){
    if(!selected||!toolId||busy||(execute&&!confirmTest))return
    setBusy(true);setError('');setInspection(undefined)
    try{const spec={version:selected.version,...(execute?{arguments_json:args,confirm:true}:{confirm:false})} satisfies ApiBody<'/api/admin/mcp/{sid}/tools/{tid}/inspect','post'>
      setInspection(await request<ApiResponse<'/api/admin/mcp/{sid}/tools/{tid}/inspect','post'>>(root+'/'+selected.id+'/tools/'+toolId+'/inspect',session.csrf,spec,'POST'))
    }catch(e){setError(e instanceof Error?e.message:'工具测试失败')}
    finally{setBusy(false);setConfirmTest(false)}
  }
  const servers=(list.data?.servers||[]).filter(s=>(!filter||(filter==='enabled')===s.enabled)&&
    [s.name,s.label,...s.tools.map(t=>t.name)].join(' ').toLowerCase().includes(q.trim().toLowerCase()))
  if(session.user.role!=='admin')return <Alert type="error" message="无权管理 MCP"/>
  return <>
    <div className="title"><div><h1>MCP</h1><p>统一注册服务并开放工具。应用所有者在应用详情中按需授权。</p></div><Button type="primary" icon={<Icon name="Plus"/>} onClick={()=>open('new')}>注册 MCP 服务</Button></div>
    <div className="filters"><Input allowClear prefix={<Icon name="Search"/>} value={q} aria-label="搜索服务或工具" placeholder="搜索服务或工具" onChange={e=>setQ(e.target.value)}/><Select aria-label="服务状态" value={filter} options={[{value:'',label:'全部状态'},{value:'enabled',label:'已启用'},{value:'disabled',label:'已停用'}]} onChange={setFilter}/></div>
    {!editor&&error&&<Alert type="error" message={error}/>}
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="无法读取 MCP 目录" action={<Button onClick={()=>list.refetch()}>重试</Button>}/>:!servers.length?<section className="panel"><Empty description="暂无匹配的 MCP 服务"/></section>:<div className="inferenceGrid">{servers.map(s=><section className="panel" key={s.id}><div className="title"><div className="identity"><i><Icon name="Workflow" size={24}/></i><div><h2>{s.name}</h2><small>{s.label}</small></div></div><span className={'state '+(s.enabled&&s.configured?'active':'')}>{!s.configured?'连接缺失':s.enabled?'已启用':'已停用'}</span></div><small>{s.owner_id?'私有 · 用户 #'+s.owner_id:'全局共享'}</small><small>服务端连接：{s.endpoint_host||'未配置'} · {s.has_authorization?'已配置 Authorization':'未配置 Authorization'}</small><div className="tools">{s.tools.some(t=>t.enabled)?s.tools.filter(t=>t.enabled).map(t=><Tag key={t.id}>{t.name} · {t.app_count??"—"} 个应用</Tag>):<small>未开放工具</small>}</div><div className="title appCardActions"><small>{s.tools.filter(t=>t.enabled).length} 个工具 · {s.app_count} 个应用</small><Button type="link" onClick={()=>open('edit',s)}>管理服务</Button></div><div className="tools"><Button disabled={busy||!s.enabled||!s.configured} onClick={()=>void run(()=>request(root+'/'+s.id+'/discover',session.csrf,undefined,'POST'))}>发现工具</Button><Button onClick={()=>open('tools',s)} disabled={busy}>工具白名单</Button><Button onClick={()=>open('inspect',s)} disabled={busy||!s.enabled||!s.configured||!s.tools.length}>Schema / 测试</Button><Button disabled={busy||(!s.enabled&&!s.configured)} onClick={()=>void run(()=>request(root+'/'+s.id,session.csrf,{name:s.name,label:s.label,enabled:!s.enabled,version:s.version},'PATCH'))}>{s.enabled?'停用':'启用'}</Button></div></section>)}</div>}
    <Notice>服务连接及凭据加密保存在数据库，凭据不会回显；新发现工具默认不开放。{list.data?.executor_enabled?'网关执行器已启用，实际可用性取决于应用授权及推理服务。':'网关执行器未启用，当前仅管理目录和授权。'}</Notice>
    <Dialog open={!!editor} title={editor==='new'?'注册 MCP 服务':editor==='edit'?'管理服务':editor==='tools'?'工具白名单':editor==='inspect'?'工具 Schema 与测试':'删除服务'} footer={editor==='inspect'?null:undefined} confirmLoading={busy} danger={editor==='delete'} okText={editor==='delete'?'删除':'保存'} okButtonProps={{disabled:(editor==='new'||editor==='edit')&&(!name.trim()||!label.trim()||(!endpoint.trim()&&!selected?.configured)||(!!owner.trim()&&(!/^[1-9][0-9]*$/.test(owner.trim())||!Number.isSafeInteger(Number(owner)))))}} onOk={save} onCancel={()=>{if(!busy){setEditor(undefined);setEndpoint('');setAuthorization('');setArgs('{}');setInspection(undefined)}}}>
      <div className="appForm">{(editor==='new'||editor==='edit')&&<><label>服务名称<Input autoFocus value={name} maxLength={64} onChange={e=>setName(e.target.value)}/></label><label>工具命名前缀<Input value={label} maxLength={32} onChange={e=>setLabel(e.target.value)} placeholder="例如 juhe"/></label><label>共享范围<Select aria-label="共享范围" showSearch filterOption={false} onSearch={setOwnerSearch} loading={owners.isFetching} value={owner} onChange={v=>{setOwner(v);setOwnerSearch('')}} options={[{value:'',label:'全局共享'},...(owner&&!owners.data?.items.some(u=>String(u.id)===owner)?[{value:owner,label:'私有 · 用户 #'+owner}]:[]),...(owners.data?.items||[]).map(u=>({value:String(u.id),label:'私有 · '+u.name+' (#'+u.id+')'}))]}/></label>{owners.error&&<Alert type="warning" message="用户列表读取失败" action={<Button onClick={()=>owners.refetch()}>重试</Button>}/>}<small>搜索已启用用户的姓名或邮箱；私有服务仅该用户的应用可授权。</small><label>Endpoint<Input type="password" autoComplete="off" value={endpoint} maxLength={4096} onChange={e=>setEndpoint(e.target.value)} placeholder={selected?.configured?'已配置：'+selected.endpoint_host+'（留空保留）':'https://mcp.example.com/mcp'}/></label><label>Authorization（可选）<Input type="password" autoComplete="new-password" value={authorization} disabled={clearAuth} maxLength={8192} onChange={e=>setAuthorization(e.target.value)} placeholder={selected?.has_authorization?'已配置（留空保留）':'Bearer token'}/></label>{selected?.has_authorization&&<label className="mcpCheck"><input type="checkbox" checked={clearAuth} onChange={e=>setClearAuth(e.target.checked)}/>清除原 Authorization</label>}<Notice>支持 Streamable HTTP，URL 可包含 query token。连接及凭据加密入库，不会回显完整 URL 或凭据。更换 Endpoint 时必须重新填写或清除旧 Authorization；更换连接或前缀会清除工具目录及授权。改变共享范围需重新授权。</Notice>{editor==='edit'&&selected&&<Button danger onClick={()=>open('delete',selected)}>删除服务</Button>}</>}
      {editor==='tools'&&<><p>选择允许应用使用的工具。取消开放会清除关联应用的授权。</p>{selected?.tools.length?selected.tools.map(t=><label className="mcpCheck" key={t.id}><input type="checkbox" checked={allowed.includes(t.id)} onChange={()=>setAllowed(v=>toggle(v,t.id))}/>{t.name} · {t.app_count??"—"} 个应用</label>):<Empty description="请先发现工具"/>}</>}
      {editor==='inspect'&&selected&&<><label>工具<Select value={toolId} options={selected.tools.map(t=>({value:t.id,label:t.name}))} disabled={busy} onChange={v=>{setToolId(v);setInspection(undefined);setConfirmTest(false);setArgs('{}')}}/></label><Button disabled={busy||!toolId} onClick={()=>void inspectTool(false)}>读取 Schema</Button>
      {inspection&&<><p>{inspection.description}</p><pre className="snippet">{inspection.schema_json}</pre></>}
      <label>测试参数 JSON<Input.TextArea rows={5} value={args} maxLength={16384} disabled={busy} onChange={e=>{setArgs(e.target.value);setConfirmTest(false)}}/></label><label className="mcpCheck"><input type="checkbox" checked={confirmTest} disabled={busy} onChange={e=>setConfirmTest(e.target.checked)}/>我确认将实际调用远程工具，可能产生外部操作。</label><Button type="primary" disabled={!confirmTest||busy||!toolId} loading={busy} onClick={()=>void inspectTool(true)}>执行测试</Button>{inspection?.result_json!=null&&<><p>{inspection.status==='completed'?'调用完成':'工具返回错误'} · {inspection.elapsed_ms} ms</p><pre className="snippet">{inspection.result_json}</pre></>}<Notice>测试结果仅显示在本次窗口，不记录参数或结果。请勿使用生产敏感数据。</Notice></>}
      {editor==='delete'&&<p>确认删除「{selected?.name}」及其工具目录和所有应用授权？不会删除上游服务。</p>}
      {error&&<Alert type="error" message={error}/>}</div>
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
