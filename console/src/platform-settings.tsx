import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Input, Notice, PageHeading, Spin } from './ui'
import { queries, request, type Session } from './client'
import './platform.css'

type View={version:number;site_name:string;auto_approve:boolean;session_hours:number;secure:boolean;cascade_configured:boolean;aura_configured:boolean;mcp_executor_enabled:boolean;provider_connections:number;mcp_connections:number;max_sessions:number;retention_days:number;active_sessions:number}
const endpoint='/api/admin/settings'
export default function PlatformSettingsPanel({session}:{session:Session}){
  const key=['platform-settings',session.user.id]
  const query=useQuery({queryKey:key,queryFn:()=>request<View>(endpoint),enabled:session.user.role==='admin'})
  const [saved,setSaved]=useState(false)
  if(session.user.role!=='admin')return <Alert type="warning" message="需要管理员权限"/>
  return <><PageHeading title="系统设置" description="站点品牌、默认准入、运行时策略与部署配置。"/>
    {query.isPending?<Spin/>:query.error||!query.data?<Alert type="error" message="无法读取系统设置" action={<Button onClick={()=>query.refetch()}>重试</Button>}/>:<Editor key={query.data.version} session={session} value={query.data} saved={saved} setSaved={setSaved} reload={()=>{setSaved(false);void query.refetch()}}/>}
  </>
}
function Editor({session,value,saved,setSaved,reload}:{session:Session;value:View;saved:boolean;setSaved:(v:boolean)=>void;reload:()=>void}){
  const [name,setName]=useState(value.site_name)
  const [approval,setApproval]=useState(value.auto_approve)
  const [maximum,setMaximum]=useState(String(value.max_sessions??0))
  const [retention,setRetention]=useState(String(value.retention_days??0))
  const [confirm,setConfirm]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const max=Number(maximum),days=Number(retention)
  const oldMax=value.max_sessions??0,oldDays=value.retention_days??0
  const retentionRisk=days>0&&(oldDays===0||days<oldDays)
  const approvalRisk=approval&&!value.auto_approve
  const dirty=name.trim()!==value.site_name||approval!==value.auto_approve||max!==oldMax||days!==oldDays
  const valid=Boolean(name.trim()&&maximum.trim()&&retention.trim())&&Number.isInteger(max)&&max>=0&&max<=10000&&Number.isInteger(days)&&days>=0&&days<=3650
  async function save(){
    if(!valid||!dirty||busy)return
    setBusy(true);setError('');setSaved(false)
    try{
      const next=await request<View>(endpoint,session.csrf,{version:value.version,site_name:name.trim(),auto_approve:approval,max_sessions:max,retention_days:days,confirm_retention:retentionRisk},'PATCH')
      queries.setQueryData(['platform-settings',session.user.id],next)
      queries.setQueryData(['branding'],{site_name:next.site_name})
      await queries.invalidateQueries({queryKey:['me']})
      await queries.invalidateQueries({queryKey:['global-audit']})
      setSaved(true);setConfirm(false)
    }catch(e){setError(e instanceof Error?e.message:'保存失败');setConfirm(false)}
    finally{setBusy(false)}
  }
  return <div className="appSplit"><section className="panel"><h2>站点与准入</h2>
    <form className="appForm" onSubmit={e=>{e.preventDefault();if(approvalRisk||retentionRisk)setConfirm(true);else void save()}}>
      <label>站点名称<Input aria-label="站点名称" maxLength={48} value={name} disabled={busy} onChange={e=>{setName(e.target.value);setSaved(false)}}/></label>
      <div className="platformPreview"><b>{name.trim()||'OmniDuplex'}</b><small>使用平台默认图标，站点名称应用于登录页及工作区。</small></div>
      <fieldset className="platformChoice"><legend>默认准入策略</legend>
        <label><input type="radio" name="admission" checked={!approval} disabled={busy} onChange={()=>{setApproval(false);setSaved(false)}}/>管理员审批后启用</label>
        <label><input type="radio" name="admission" checked={approval} disabled={busy} onChange={()=>{setApproval(true);setSaved(false)}}/>自动启用新用户</label>
      </fieldset>
      <Notice>仅影响此后首次通过 OIDC 登录的新账号，不改变现有待审批、已禁用或已启用账号。开启自动准入后，新用户将直接获得普通用户权限。</Notice>
      <h2>运行时策略</h2>
      <label>全局并发上限（路）<Input type="number" aria-label="全局并发上限" min={0} max={10000} step={1} value={maximum} disabled={busy} onChange={e=>{setMaximum(e.target.value);setSaved(false)}}/></label>
      <small>0 表示不限；当前有效网关连接 {value.active_sessions??0} 路（配置读取时）。两种模式、浏览器及 SDK 共享，降低上限不主动断开旧连接。</small>
      <label>会话日志保留（天）<Input type="number" aria-label="会话日志保留天数" min={0} max={3650} step={1} value={retention} disabled={busy} onChange={e=>{setRetention(e.target.value);setSaved(false)}}/></label>
      <Notice>0 表示不自动删除。启用后定期分批清理超过期限的已结束会话及性能、MCP 调用记录，删除不可恢复；审计日志、未知状态旧会话及正在通话的连接不删除。</Notice>
      {error&&<Alert type="error" message={error} action={<Button onClick={reload}>刷新配置</Button>}/>}
      {saved&&<Alert type="success" message="系统设置已保存"/>}
      <div className="appFormActions tools"><Button disabled={!dirty||busy} onClick={()=>{setName(value.site_name);setApproval(value.auto_approve);setMaximum(String(oldMax));setRetention(String(oldDays));setError('');setSaved(false)}}>撤销修改</Button><Button type="primary" htmlType="submit" loading={busy} disabled={!dirty||!valid}>保存设置</Button></div>
    </form>
    <Dialog open={confirm} title={retentionRisk?'确认日志保留策略？':'开启自动准入？'} okText={retentionRisk?'确认保存':'确认开启'} confirmLoading={busy} onCancel={()=>{if(!busy)setConfirm(false)}} onOk={()=>void save()}>{approvalRisk&&<p>所有首次通过当前 OIDC 身份域认证的新用户将直接启用为普通用户，无需管理员审批。</p>}{retentionRisk&&<p>超过 {days} 天的已结束会话及响应性能、MCP 调用记录将被自动永久删除。延长保留时间也无法恢复已删除数据，请先确认备份。</p>}</Dialog>
    </section><div className="platformStack"><section className="panel"><h2>部署配置（只读）</h2>
      <dl><dt>会话有效期</dt><dd>{value.session_hours} 小时</dd><dt>HTTPS 安全 Cookie</dt><dd>{value.secure?'已启用':'未启用'}</dd>
      <dt>本地级联上游</dt><dd>{value.cascade_configured?'已配置':'未配置'}</dd><dt>AURA 上游</dt><dd>{value.aura_configured?'已配置':'未配置'}</dd>
      <dt>MCP Executor</dt><dd>{value.mcp_executor_enabled?'已启用':'未启用'}</dd><dt>供应商连接</dt><dd>{value.provider_connections}</dd><dt>MCP 连接</dt><dd>{value.mcp_connections}</dd></dl>
      <Notice>这些状态来自服务端部署环境，不表示推理服务健康。OIDC、数据库、上游地址和凭据由部署者管理，不在浏览器展示。</Notice>
      <small>配置版本：{value.version} · {value.version?'数据库配置':'部署默认值'}</small>
    </section><section className="panel"><h2>运行边界</h2><dl><dt>并发统计</dt><dd>当前身份域的网关租约</dd><dt>过期租约</dt><dd>30 秒无续约后释放</dd><dt>日志清理</dt><dd>每 Worker 每分钟尝试，单批最多 200 条</dd><dt>自定义品牌图标</dt><dd>待开发</dd></dl><Notice>并发上限不是 GPU 容量，直连推理服务不计入；旧版本网关不参与租约控制，请统一升级。</Notice></section></div></div>
}
