import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Empty, Icon, Input, Notice, Select, Spin, Tag } from './ui'
import { queries, request, type Session } from './client'
import './mcp.css'

type Tool={id:string;name:string;enabled:boolean}
type Server={id:string;name:string;label:string;connection_ref:string;enabled:boolean;configured:boolean;version:number;tools:Tool[];app_count:number}
type Catalog={executor_enabled:boolean;servers:Server[];connections:string[]}
type AppTool={id:string;name:string;server:string;available:boolean;selected:boolean}
type Grants={executor_enabled:boolean;version:number;tools:AppTool[]}
const root='/api/admin/mcp'
const toggle=(values:string[],id:string)=>values.includes(id)?values.filter(v=>v!==id):[...values,id]

export default function McpPanel({session}:{session:Session}){
  const list=useQuery({queryKey:['mcp',session.user.id],queryFn:()=>request<Catalog>(root),enabled:session.user.role==='admin'})
  const [q,setQ]=useState('')
  const [filter,setFilter]=useState('')
  const [editor,setEditor]=useState<'new'|'edit'|'tools'|'delete'>()
  const [selected,setSelected]=useState<Server>()
  const [name,setName]=useState('')
  const [label,setLabel]=useState('')
  const [ref,setRef]=useState('')
  const [allowed,setAllowed]=useState<string[]>([])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const open=(mode:'new'|'edit'|'tools'|'delete',server?:Server)=>{
    setEditor(mode);setSelected(server);setName(server?.name||'');setLabel(server?.label||'')
    setRef(server?.connection_ref||'');setAllowed(server?.tools.filter(t=>t.enabled).map(t=>t.id)||[]);setError('')
  }
  async function run(work:()=>Promise<unknown>,close=true){
    if(busy)return
    setBusy(true);setError('')
    try{await work();if(close)setEditor(undefined);await queries.invalidateQueries({queryKey:['mcp',session.user.id]})}
    catch(e){setError(e instanceof Error?e.message:'操作失败')}
    finally{setBusy(false)}
  }
  function save(){
    if(editor==='new'||editor==='edit'){
      const spec={name:name.trim(),label:label.trim(),connection_ref:ref,enabled:selected?.enabled??true}
      void run(()=>request(selected?root+'/'+selected.id:root,session.csrf,selected?{...spec,version:selected.version}:spec,selected?'PATCH':'POST'))
    }else if(selected&&editor==='tools'){
      void run(()=>request(root+'/'+selected.id+'/tools',session.csrf,{version:selected.version,tool_ids:allowed},'PATCH'))
    }else if(selected&&editor==='delete'){
      void run(()=>request(root+'/'+selected.id+'?version='+selected.version,session.csrf,undefined,'DELETE'))
    }
  }
  const servers=(list.data?.servers||[]).filter(s=>(!filter||(filter==='enabled')===s.enabled)&&
    [s.name,s.label,...s.tools.map(t=>t.name)].join(' ').toLowerCase().includes(q.trim().toLowerCase()))
  if(session.user.role!=='admin')return <Alert type="error" message="无权管理 MCP"/>
  return <>
    <div className="title"><div><h1>MCP</h1><p>统一注册服务并开放工具。应用所有者在应用详情中按需授权。</p></div><Button type="primary" icon={<Icon name="Plus"/>} onClick={()=>open('new')}>注册 MCP 服务</Button></div>
    <div className="filters"><Input allowClear prefix={<Icon name="Search"/>} value={q} aria-label="搜索服务或工具" placeholder="搜索服务或工具" onChange={e=>setQ(e.target.value)}/><Select aria-label="服务状态" value={filter} options={[{value:'',label:'全部状态'},{value:'enabled',label:'已启用'},{value:'disabled',label:'已停用'}]} onChange={setFilter}/></div>
    {!editor&&error&&<Alert type="error" message={error}/>}
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="无法读取 MCP 目录" action={<Button onClick={()=>list.refetch()}>重试</Button>}/>:!servers.length?<section className="panel"><Empty description="暂无匹配的 MCP 服务"/></section>:<div className="inferenceGrid">{servers.map(s=><section className="panel" key={s.id}><div className="title"><div className="identity"><i><Icon name="Workflow" size={24}/></i><div><h2>{s.name}</h2><small>{s.label}</small></div></div><span className={'state '+(s.enabled&&s.configured?'active':'')}>{!s.configured?'连接缺失':s.enabled?'已启用':'已停用'}</span></div><small>服务端连接：{s.connection_ref}</small><div className="tools">{s.tools.some(t=>t.enabled)?s.tools.filter(t=>t.enabled).map(t=><Tag key={t.id}>{t.name}</Tag>):<small>未开放工具</small>}</div><div className="title appCardActions"><small>{s.tools.filter(t=>t.enabled).length} 个工具 · {s.app_count} 个应用</small><Button type="link" onClick={()=>open('edit',s)}>管理服务</Button></div><div className="tools"><Button disabled={busy||!s.enabled||!s.configured} onClick={()=>void run(()=>request(root+'/'+s.id+'/discover',session.csrf,undefined,'POST'))}>发现工具</Button><Button onClick={()=>open('tools',s)} disabled={busy}>工具白名单</Button><Button disabled={busy} onClick={()=>void run(()=>request(root+'/'+s.id,session.csrf,{name:s.name,label:s.label,connection_ref:s.connection_ref,enabled:!s.enabled,version:s.version},'PATCH'))}>{s.enabled?'停用':'启用'}</Button></div></section>)}</div>}
    <Notice>服务凭据仅在服务端配置；新发现工具默认不开放。{list.data?.executor_enabled?'网关执行器已启用，实际可用性取决于应用授权及推理服务。':'网关执行器未启用，当前仅管理目录和授权。'}</Notice>
    <Dialog open={!!editor} title={editor==='new'?'注册 MCP 服务':editor==='edit'?'管理服务':editor==='tools'?'工具白名单':'删除服务'} confirmLoading={busy} danger={editor==='delete'} okText={editor==='delete'?'删除':'保存'} okButtonProps={{disabled:(editor==='new'||editor==='edit')&&(!name.trim()||!label.trim()||!ref)}} onOk={save} onCancel={()=>{if(!busy)setEditor(undefined)}}>
      <div className="appForm">{(editor==='new'||editor==='edit')&&<><label>服务名称<Input autoFocus value={name} maxLength={64} onChange={e=>setName(e.target.value)}/></label><label>工具命名前缀<Input value={label} maxLength={32} onChange={e=>setLabel(e.target.value)} placeholder="例如 juhe"/></label><label>服务端连接<Select aria-label="服务端连接" value={ref||undefined} placeholder="选择部署配置" options={(list.data?.connections||[]).map(v=>({value:v,label:v}))} onChange={setRef}/></label><Notice>URL 和凭据由 OD_MCP_CONNECTIONS 配置，不向浏览器返回。更换连接或前缀会清除原工具目录和授权。</Notice>{editor==='edit'&&selected&&<Button danger onClick={()=>open('delete',selected)}>删除服务</Button>}</>}
      {editor==='tools'&&<><p>选择允许应用使用的工具。取消开放会清除关联应用的授权。</p>{selected?.tools.length?selected.tools.map(t=><label className="mcpCheck" key={t.id}><input type="checkbox" checked={allowed.includes(t.id)} onChange={()=>setAllowed(v=>toggle(v,t.id))}/>{t.name}</label>):<Empty description="请先发现工具"/>}</>}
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
    try{await request(url,session.csrf,{version:version??list.data.version,tool_ids:picked},'PATCH')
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
