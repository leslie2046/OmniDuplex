import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Icon, Input, Notice, PageHeading, PageTabs, SearchChoice, Select, Spin } from './ui'
import { queries, request, type Session } from './client'
import { browserZone, defaultConsoleZone, isLegacyConsoleZone } from './console-time'
import AlertPolicies,{useAlertPolicies} from './inference-alert-policies'
import WebhookSettings from './inference-webhooks'
import wave from '../.generated/wave.svg?raw'
import './platform.css'

import type { ApiBody, ApiResponse } from './api-contract'
type View=ApiResponse<'/api/admin/settings'>
const endpoint='/api/admin/settings'
export const settingsTabs=[
  {id:'brand',label:'系统设置',href:'/settings'},
  {id:'limits',label:'准入与并发',href:'/settings/limits'},
  {id:'retention',label:'日志保留',href:'/settings/retention'},
  {id:'alerts',label:'告警通知',href:'/settings/alerts'}
] as const
type SettingsTab=typeof settingsTabs[number]['id']
export function settingsTab(route:string){
  return settingsTabs.find(item=>item.href===route)??settingsTabs[0]
}

export default function PlatformSettingsPanel({session,route}:{session:Session;route:string}){
  const tab=settingsTab(route).id
  const key=['platform-settings',session.user.id]
  const query=useQuery({queryKey:key,queryFn:()=>request<View>(endpoint),enabled:session.user.role==='admin'&&tab!=='alerts'})
  const [saved,setSaved]=useState<SettingsTab|null>(null)
  useEffect(()=>{
    if(saved===null)return
    const timer=window.setTimeout(()=>setSaved(null),2700)
    return ()=>window.clearTimeout(timer)
  },[saved])
  if(session.user.role!=='admin')return <Alert type="warning" message="需要管理员权限"/>
  return <>
    <PageHeading title="系统设置"/>
    <PageTabs label="系统设置" items={settingsTabs} current={tab}/>
    {tab==='alerts'?<AlertSettings session={session}/>:query.isPending?<section className="panel"><Spin/></section>:query.error||!query.data?<section className="panel"><Alert type="error" message="无法读取系统设置" action={<Button onClick={()=>query.refetch()}>重试</Button>}/></section>:
      <Editor key={tab+':'+query.data.version} tab={tab} session={session} value={query.data} onSaved={()=>setSaved(tab)} clearSaved={()=>setSaved(null)} reload={()=>{setSaved(null);void query.refetch()}}/>}
    {saved===tab&&<div className="platformToast" role="status"><Icon name="Check" size={16}/>系统设置已保存</div>}
  </>
}

function AlertSettings({session}:{session:Session}){
  const [toast,notify]=useState<{message:string}>()
  useEffect(()=>{
    if(!toast)return
    const timer=window.setTimeout(()=>notify(undefined),2700)
    return ()=>window.clearTimeout(timer)
  },[toast])
  const onSaved=(message:string)=>notify({message})
  const policies=useAlertPolicies(session.user.id,session.user.role==='admin')
  return <><div className="title"><div><h2>告警通知</h2><small>统一配置告警规则和通知渠道，运行记录在告警中心查看。</small></div><Button type="link" href="/alerts">前往告警中心</Button></div><AlertPolicies onSaved={onSaved} session={session} policies={policies.data??[]} pending={policies.isPending} error={policies.isError}/><WebhookSettings session={session} onSaved={onSaved}/>{toast&&<div role="status" className="platformToast alertSettingsToast">{toast.message}</div>}</>
}
function Editor({tab,session,value,onSaved,clearSaved,reload}:{tab:SettingsTab;session:Session;value:View;onSaved:()=>void;clearSaved:()=>void;reload:()=>void}){
  const [name,setName]=useState(value.site_name)
  const currentZone=value.time_zone??defaultConsoleZone
  const [zone,setZone]=useState<string>()
  const catalog=value.time_zones??[]
  const zoneLabel=(option:View['time_zones'][number])=>option.offset+' '+option.label
  const selected=catalog.find(option=>option.id===(zone??currentZone))
  const mins=(offset:string)=>(offset.startsWith('-')?-1:1)*(Number(offset.slice(1,3))*60+Number(offset.slice(4)))
  const timeOptions=tab!=='brand'?[]:catalog.filter(option=>!isLegacyConsoleZone(option.id)&&browserZone(option.id))
    .sort((a,b)=>mins(a.offset)-mins(b.offset)||a.label.localeCompare(b.label,'zh-CN'))
    .map(option=>({value:option.id,label:zoneLabel(option),keywords:option.id+' '+option.aliases+' UTC'+option.offset}))
  const [approval,setApproval]=useState(value.auto_approve)
  const oldMax=value.max_sessions??0,oldDays=value.retention_days??0
  const [maximum,setMaximum]=useState(String(oldMax))
  const [retention,setRetention]=useState(String(oldDays))
  const [confirm,setConfirm]=useState(false)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const nextName=tab==='brand'?name.trim():value.site_name
  const nextZone=tab==='brand'&&zone!==undefined?zone:currentZone
  const nextApproval=tab==='limits'?approval:value.auto_approve
  const max=tab==='limits'?Number(maximum):oldMax
  const days=tab==='retention'?Number(retention):oldDays
  const retentionRisk=tab==='retention'&&days>0&&(oldDays===0||days<oldDays)
  const approvalRisk=tab==='limits'&&approval&&!value.auto_approve
  const dirty=nextName!==value.site_name||nextZone!==currentZone||nextApproval!==value.auto_approve||max!==oldMax||days!==oldDays
  const valid=tab==='brand'?Boolean(nextName):tab==='limits'?Boolean(maximum.trim())&&Number.isInteger(max)&&max>=0&&max<=10000:
    Boolean(retention.trim())&&Number.isInteger(days)&&days>=0&&days<=3650
  async function save(){
    if(!valid||!dirty||busy)return
    setBusy(true);setError('');clearSaved()
    try{
      // Only the current tab contributes edits. The remaining values are the last server snapshot.
      const next=await request<View>(endpoint,session.csrf,{version:value.version,site_name:nextName,auto_approve:nextApproval,max_sessions:max,retention_days:days,confirm_retention:retentionRisk,
        ...(tab==='brand'&&nextZone!==currentZone?{time_zone:nextZone}:{})} satisfies ApiBody<'/api/admin/settings','patch'>,'PATCH')
      queries.setQueryData(['platform-settings',session.user.id],next)
      queries.setQueryData(['branding'],{site_name:next.site_name})
      await queries.invalidateQueries({queryKey:['me']})
      await queries.invalidateQueries({queryKey:['global-audit']})
      onSaved();setConfirm(false)
    }catch(e){setError(e instanceof Error?e.message:'保存失败');setConfirm(false)}
    finally{setBusy(false)}
  }
  const editor=<section className="panel platformPanel" aria-labelledby="settings-panel-title">
    <h2 id="settings-panel-title">{tab==='brand'?'站点与品牌':tab==='limits'?'默认访问策略':'数据生命周期'}</h2>
    <form className="appForm platformForm" onSubmit={e=>{e.preventDefault();if(!valid||!dirty||busy)return;if(approvalRisk||retentionRisk)setConfirm(true);else void save()}}>
      {tab==='brand'?<>
        <label>站点名称<Input aria-label="站点名称" maxLength={48} required value={name} disabled={busy} onChange={e=>{setName(e.target.value);clearSaved()}}/></label>
        <label>品牌图标<Select aria-label="品牌图标" value="voice" disabled options={[{value:'voice',label:'声纹'}]}/></label>
        <SearchChoice label="时区" placeholder="选择时区" searchLabel="搜索城市或时区" disabled={busy}
          options={timeOptions} selected={selected?.id} selectedLabel={selected&&zoneLabel(selected)}
          onChange={value=>{setZone(value);clearSaved()}}/>
      </>:tab==='limits'?<>
        <label>新用户首次登录<Select aria-label="新用户首次登录" value={approval?'auto':'manual'} disabled={busy} virtual={false}
          options={[{value:'manual',label:'等待管理员审批'},{value:'auto',label:'自动启用为普通用户'}]} onChange={(v:string)=>{setApproval(v==='auto');clearSaved()}}/></label>
        <label>全局并发会话上限<Input type="number" aria-label="全局并发会话上限" min={0} max={10000} step={1} required value={maximum} disabled={busy} onChange={e=>{setMaximum(e.target.value);clearSaved()}}/></label>
        <Notice>全局并发由所有用户共享。达到全局上限后，仅拒绝新连接。0 表示不限；当前有效网关连接 {value.active_sessions??0} 路。准入策略只影响此后首次通过 OIDC 登录的新账号。</Notice>
      </>:<>
        <label>会话元数据保留天数<Input type="number" aria-label="会话元数据保留天数" min={0} max={3650} step={1} required value={retention} disabled={busy} onChange={e=>{setRetention(e.target.value);clearSaved()}}/></label>
        <label>审计日志保留天数<Input aria-label="审计日志保留天数" value="永久保留" readOnly disabled/></label>
        <Notice>0 表示不自动删除。系统定期分批清理超过期限的已结束会话及性能、MCP 调用记录，缩短期限可能导致历史记录被永久删除。当前版本审计日志不参与清理。</Notice>
      </>}
      {error&&<Alert type="error" message={error} action={<Button onClick={reload}>刷新配置</Button>}/>}
      <div className="appFormActions"><Button type="primary" htmlType="submit" icon={<Icon name="Check" size={16}/>} loading={busy} disabled={!dirty||!valid}>保存设置</Button></div>
    </form>
    <Dialog open={confirm} title={retentionRisk?'确认日志保留策略？':'开启自动准入？'} okText={retentionRisk?'确认保存':'确认开启'} danger={retentionRisk} confirmLoading={busy} onCancel={()=>{if(!busy)setConfirm(false)}} onOk={()=>void save()}>
      {approvalRisk&&<p>所有首次通过当前 OIDC 身份域认证的新用户将直接启用为普通用户，无需管理员审批。</p>}
      {retentionRisk&&<p>超过 {days} 天的已结束会话及响应性能、MCP 调用记录将被自动永久删除。延长保留时间也无法恢复已删除数据，请先确认备份。</p>}
    </Dialog>
  </section>
  return tab==='brand'?<div className="appSplit platformLayout">{editor}<section className="panel platformPanel platformAppearance">
    <h2>当前外观</h2>
    <div className="identity"><i><Icon name="AudioLines" size={24}/></i><div><strong>{value.site_name}</strong><small>管理员 · 控制台</small></div></div>
    <div className="platformWave" aria-hidden="true" dangerouslySetInnerHTML={{__html:wave}}/>
  </section></div>:editor
}

