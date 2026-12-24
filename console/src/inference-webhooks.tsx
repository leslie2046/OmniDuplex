import {useRef,useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Dialog,Drawer,Empty,Input,Notice,Select,Spin,Tag} from './ui'
import {request,type Session} from './client'
import type {ApiResponse} from './api-contract'
import {appModes} from './app-modes'
import './alert-settings-list.css'

type History=ApiResponse<'/api/admin/inference/webhook-deliveries'>
type Channel=History['channels'][number]
export const labels={pending:'等待发送',sending:'发送中',sent:'已送达',failed:'发送失败'}
const formats={generic:'通用 Webhook',wecom:'企业微信',dingtalk:'钉钉',feishu:'飞书'}
const managed='/api/admin/inference/webhook-managed-channels'
const deployment='/api/admin/inference/webhook-channels'
const sessionKey=(session:Session)=>['inference-webhooks',session.user.id]
const isManaged=(c:Channel)=>c.source==='console'&&!!c.managed_id
const route=(c:Channel)=>isManaged(c)?managed+'/'+encodeURIComponent(c.managed_id!):deployment+'/'+encodeURIComponent(c.name)
const common=(c:Channel,enabled=c.enabled)=>({version:c.version,enabled,services:c.services,critical_only:c.critical_only})
const managedBody=(c:Channel,enabled=c.enabled)=>({...common(c,enabled),name:c.name,format:c.format})
export function useWebhookHistory(session:Session,enabled=true){
  return useQuery({queryKey:sessionKey(session),queryFn:()=>request<History>('/api/admin/inference/webhook-deliveries'),refetchInterval:30000,enabled:enabled&&session.user.role==='admin'})
}

function ChannelEditor({channel,session,busy,setBusy,cancel,done,stale}:{channel?:Channel;session:Session;busy:boolean;setBusy:(v:boolean)=>void;cancel:()=>void;done:(c:Channel)=>void;stale:boolean}){
  const initial=useRef(channel).current
  const editable=!initial||isManaged(initial)
  const [enabled,setEnabled]=useState(initial?.enabled??false)
  const [services,setServices]=useState<Channel['services']>(()=>initial?.services.length?initial.services:Object.keys(appModes) as Channel['services'])
  const [critical,setCritical]=useState(initial?.critical_only??false)
  const [name,setName]=useState(initial?.name??'')
  const [format,setFormat]=useState<Channel['format']>(initial?.format??'generic')
  const [endpoint,setEndpoint]=useState('')
  const [secret,setSecret]=useState('')
  const [clearSecret,setClearSecret]=useState(false)
  const [error,setError]=useState('')
  const modes=Object.keys(appModes) as Channel['services']
  const needDecision=format!=='wecom'&&initial?.signed&&(endpoint.trim()!==''||format!==initial.format)
  const valid=services.length>0&&(!editable||(name.trim()!==''&&(initial&&!endpoint.trim()||endpoint.trim().startsWith('https://'))&&(!needDecision||secret.length>0||clearSecret)))
  async function save(){
    if(busy||stale||!valid)return
    setBusy(true);setError('')
    try{
      const fields={version:initial?.version??0,enabled,services:services.length===modes.length?[]:services,critical_only:critical}
      const body=editable?{...fields,name:name.trim(),format,...(endpoint.trim()?{endpoint:endpoint.trim()}:{}),...(format!=='wecom'&&(clearSecret||secret)?{signing_secret:clearSecret?'':secret}:{})}:fields
      const result=await request<Channel>(initial?route(initial):managed,session.csrf,body,initial?'PATCH':'POST')
      setEndpoint('');setSecret('');setClearSecret(false);done(result)
    }catch(e){setError(e instanceof Error?e.message:'保存失败')}
    finally{setBusy(false)}
  }
  return <div className="alertSettingsEditor">
    <label>渠道名称<Input value={name} disabled={!editable||busy} maxLength={64} onChange={e=>setName(e.target.value)} placeholder="例如：推理运维"/></label>
    <label>渠道类型<Select aria-label="渠道类型" disabled={!editable||busy} value={format} onChange={setFormat} options={Object.entries(formats).map(([value,label])=>({value,label}))}/></label>
    {editable?<><label>Webhook 地址（HTTPS）<Input.Password value={endpoint} autoComplete="new-password" disabled={busy} onChange={e=>setEndpoint(e.target.value)} placeholder={initial?'已配置 · 留空保持不变':'https://alerts.example.com/webhook'}/></label>
      {format!=='wecom'&&<><label>签名密钥（可选）<Input.Password value={secret} autoComplete="new-password" disabled={busy||clearSecret} onChange={e=>setSecret(e.target.value)} placeholder={initial?.signed?'已配置 · 留空保持不变':'留空不使用签名'}/></label>
      {initial?.signed&&<label><input type="checkbox" checked={clearSecret} disabled={busy} onChange={e=>{setClearSecret(e.target.checked);if(e.target.checked)setSecret('')}}/>清除签名密钥（不使用签名）</label>}
      {needDecision&&<Notice>更换已签名的目标或渠道类型时，请重新填写签名密钥，或明确清除签名密钥。</Notice>}</>}
      <small>{format==='generic'?'通用 Webhook：签名可选；如启用 HMAC-SHA256，密钥至少32字节。':format==='wecom'?'企业微信使用机器人 URL 鉴权。':'签名可选，若接收端要求签名则需填写对应密钥。'}</small></>:<Notice>发送目标与签名密钥由部署配置管理，不在控制台修改。</Notice>}
    {initial&&<label><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)} disabled={busy}/>启用渠道</label>}
    <strong>推理服务</strong>
    {modes.map(mode=><label key={mode}><input type="checkbox" disabled={busy} checked={services.includes(mode)} onChange={e=>setServices(e.target.checked?[...services,mode]:services.filter(s=>s!==mode))}/>{appModes[mode]}</label>)}
    {!services.length&&<Alert type="warning" message="请至少选择一个推理服务"/>}
    <label><input type="checkbox" checked={critical} onChange={e=>setCritical(e.target.checked)} disabled={busy}/>仅严重告警</label>
    <Notice>告警触发、恢复均发送。新渠道以及更换发送目标或签名密钥后默认停用，请测试后再启用。停用不再创建新任务，已发请求无法撤回。</Notice>
    {stale&&<Alert type="warning" message="渠道配置已更新，请关闭后重新打开"/>}
    {error&&<Alert type="error" message={error}/>}
    <div className="tools"><Button disabled={busy} onClick={cancel}>取消</Button><Button type="primary" disabled={!valid||stale} loading={busy} onClick={()=>void save()}>保存渠道</Button></div>
  </div>
}

export default function WebhookSettings({session,onSaved}:{session:Session;onSaved:(message:string)=>void}){
  const query=useWebhookHistory(session),client=useQueryClient(),data=query.data
  const trigger=useRef<HTMLElement|null>(null)
  const [editor,setEditor]=useState<Channel|null|undefined>(undefined)
  const [detail,setDetail]=useState<Channel|null>(null)
  const [confirm,setConfirm]=useState<{kind:'toggle'|'delete'|'test';channel:Channel}|null>(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const channels=data?.channels??[]
  const current=(c:Channel)=>channels.find(x=>isManaged(c)?x.managed_id===c.managed_id:x.name===c.name&&!isManaged(x))
  const stale=!!editor&&current(editor)?.version!==editor.version
  const open=(e:React.MouseEvent<HTMLElement>,fn:()=>void)=>{trigger.current=e.currentTarget;setError('');fn()}
  const refresh=()=>void client.invalidateQueries({queryKey:sessionKey(session)})
  const saved=async(c:Channel)=>{
    await client.cancelQueries({queryKey:sessionKey(session)})
    client.setQueryData<History>(sessionKey(session),old=>old&&({...old,channels:old.channels.some(x=>isManaged(c)?x.managed_id===c.managed_id:x.name===c.name)?old.channels.map(x=>(isManaged(c)?x.managed_id===c.managed_id:x.name===c.name)?c:x):[...old.channels,c]}))
    setEditor(undefined);onSaved(c.name+' · 通知渠道已保存');refresh()
  }
  async function execute(){
    if(!confirm||busy)return
    const {channel:c,kind}=confirm
    setBusy(true);setError('')
    try{
      if(kind==='test'){
        await request<History['deliveries'][number]>(deployment+'/'+encodeURIComponent(c.name)+'/test',session.csrf,{version:c.version,...(isManaged(c)?{managed_id:c.managed_id}:{})},'POST')
        onSaved('测试通知已排队，请在通知记录查看实际结果')
      }else if(kind==='delete'){
        await request(route(c),session.csrf,{version:c.version},'DELETE')
        onSaved(c.name+' · 渠道已删除')
      }else{
        await request<Channel>(route(c),session.csrf,isManaged(c)?managedBody(c,!c.enabled):common(c,!c.enabled),'PATCH')
        onSaved(c.name+' · 渠道状态已更新')
      }
      setConfirm(null);setDetail(null);refresh()
    }catch(e){setError(e instanceof Error?e.message:'操作失败')}
    finally{setBusy(false)}
  }
  const source=(c:Channel)=>isManaged(c)?'控制台配置':'部署配置'
  return <section className="panel" aria-label="Webhook 通知">
    <div className="title"><div><h2>通知渠道</h2><small>配置外部告警接收目标；原有部署渠道保留。</small></div><div className="tools"><Button type="link" href="/alerts/notifications">通知记录</Button><Button type="primary" disabled={!data||channels.length>=8} onClick={e=>open(e,()=>setEditor(null))}>添加渠道</Button></div></div>
    {query.isPending?<Spin/>:!data?<Alert type="error" message="无法读取通知渠道" action={<Button onClick={()=>query.refetch()}>重试</Button>}/>:<>
      {query.error&&<Alert type="warning" message="刷新失败，当前显示上次读取的渠道"/>}
      {!channels.length?<Empty description="尚未配置通知渠道"/>:<div className="alertSettingsList webhookSettingsList">
        <div className="alertSettingsRow" aria-hidden="true">{['名称 / 类型','发送目标','状态','推理服务','通知级别','来源','操作'].map(t=><span key={t}>{t}</span>)}</div>
        {channels.map(c=><div className="alertSettingsRow" key={c.managed_id??c.name} onClick={e=>{if(!(e.target as HTMLElement).closest("button")){trigger.current=e.currentTarget.querySelector("button");setEditor(c)}}}>
          <span>{c.name+' · '+formats[c.format]}</span><span data-label="发送目标">{c.host?c.host+' / ••••':'部署配置 · 已隐藏'}</span><span data-label="状态"><Tag>{c.enabled?'已启用':'已停用'}</Tag></span><span data-label="推理服务">{c.services.length?c.services.map(s=>appModes[s]).join('、'):'全部推理服务'}</span><span data-label="通知级别">{c.critical_only?'仅严重告警':'全部级别'}</span><span data-label="来源">{source(c)}</span><div className="webhookActions">
            <Button type="link" aria-label={'编辑'+c.name} onClick={e=>open(e,()=>setEditor(c))}>编辑</Button><Button type="link" aria-label={'测试'+c.name} onClick={e=>open(e,()=>setConfirm({kind:'test',channel:c}))}>测试</Button><Button type="link" danger={c.enabled} aria-label={(c.enabled?'停用':'启用')+c.name} onClick={e=>open(e,()=>setConfirm({kind:'toggle',channel:c}))}>{c.enabled?'停用':'启用'}</Button><Button type="link" aria-label={'详情'+c.name} onClick={e=>open(e,()=>setDetail(c))}>详情</Button></div></div>)}</div>}
      <small>告警触发和恢复均通知，自动重试最多5次；通知记录保留30天。部署配置与控制台渠道不能重名。</small></>}
    <Drawer title={editor?'编辑通知渠道':'添加通知渠道'} open={editor!==undefined} returnFocus={trigger} onClose={()=>{if(!busy)setEditor(undefined)}} closable={!busy} keyboard={!busy} maskClosable={!busy}>
      {editor!==undefined&&<ChannelEditor channel={editor??undefined} session={session} busy={busy} setBusy={setBusy} stale={stale} cancel={()=>setEditor(undefined)} done={c=>void saved(c)}/>}
    </Drawer>
    <Drawer title="通知渠道详情" open={detail!==null} returnFocus={trigger} onClose={()=>setDetail(null)}>
      {detail&&<div className="appForm"><dl><dt>渠道名称</dt><dd>{detail.name}</dd><dt>类型</dt><dd>{formats[detail.format]}</dd><dt>发送目标</dt><dd>{detail.host?detail.host+' / ••••':'部署配置 · 已隐藏'}</dd><dt>签名</dt><dd>{detail.signed===true?'已配置 · 不回显':detail.format==='wecom'?'机器人地址鉴权':isManaged(detail)?'未启用签名':'部署配置 · 已隐藏'}</dd><dt>来源</dt><dd>{source(detail)}</dd><dt>告警通知</dt><dd>触发与恢复</dd></dl><div className="tools">{isManaged(detail)&&<Button danger onClick={()=>{setError('');setConfirm({kind:'delete',channel:detail})}}>删除</Button>}</div></div>}
    </Drawer>
    <Dialog title={confirm?.kind==='test'?'测试通知':confirm?.kind==='delete'?'删除渠道':confirm?.channel.enabled?'停用渠道':'启用渠道'} open={confirm!==null} danger={confirm?.kind==='delete'||confirm?.kind==='toggle'&&!!confirm.channel.enabled} onCancel={()=>{if(!busy)setConfirm(null)}} onOk={()=>void execute()} confirmLoading={busy} okText={confirm?.kind==='test'?'发送测试通知':'确认'} >
      {confirm&&<><p>{confirm.channel.name} · {formats[confirm.channel.format]}</p><p>{confirm.kind==='test'?'发送一条专用测试通知到已保存的目标，不触发或恢复真实告警。':confirm.kind==='delete'?'删除控制台配置，不删除既有通知记录。':confirm.channel.enabled?'停用后不再创建新通知，旧排队任务不再投递，已发请求无法撤回。':'启用后，后续符合规则的告警将发送通知。'}</p>{error&&<Alert type="error" message={error}/>}</>}
    </Dialog>
  </section>
}
