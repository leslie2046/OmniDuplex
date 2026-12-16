import {useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Empty,Notice,Spin,Tag} from './ui'
import {formatTime,request,type Session} from './client'
import type {ApiResponse} from './api-contract'

import {appModes} from './app-modes'
import {AlertSettingsList,type EditActions} from './alert-settings-list'
type History=ApiResponse<'/api/admin/inference/webhook-deliveries'>
export const labels={pending:'等待发送',sending:'发送中',sent:'已送达',failed:'发送失败'}
type Channel=History['channels'][number]
const formats={generic:'通用 Webhook',wecom:'企业微信',dingtalk:'钉钉',feishu:'飞书'}
function ChannelEditor({channel,session,busy,setBusy,cancel,done}:EditActions & {channel:Channel;session:Session}){
  const client=useQueryClient()
  const [initial]=useState(channel)
  const [enabled,setEnabled]=useState(initial.enabled)
  const [services,setServices]=useState(()=>initial.services.length?initial.services:Object.keys(appModes) as Channel['services'])
  const [critical,setCritical]=useState(initial.critical_only)
  const [error,setError]=useState('')
  const stale=initial.version!==channel.version
  const modes=Object.keys(appModes) as Channel['services']
  async function save(){
    if(busy||stale||!services.length)return
    const queryKey=['inference-webhooks',session.user.id]
    setBusy(true);setError('')
    try{
      const updated=await request<Channel>('/api/admin/inference/webhook-channels/'+encodeURIComponent(channel.name),session.csrf,{
        version:initial.version,enabled,services:services.length===modes.length?[]:services,critical_only:critical
      },'PATCH')
      await client.cancelQueries({queryKey})
      client.setQueryData<History>(queryKey,old=>old&&({...old,channels:old.channels.map(c=>c.name===updated.name?updated:c)}))
      done()
    }catch(e){setError(e instanceof Error?e.message:'保存失败')}
    finally{setBusy(false);void client.invalidateQueries({queryKey})}
  }
  return <>
    <label><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)} disabled={busy}/>启用渠道</label>
    <strong>推理服务</strong>
    {modes.map(mode=><label key={mode}><input type="checkbox" disabled={busy} checked={services.includes(mode)}
      onChange={e=>setServices(e.target.checked?[...services,mode]:services.filter(s=>s!==mode))}/>{appModes[mode]}</label>)}
    {!services.length&&<Alert type="warning" message="请至少选择一个推理服务"/>}
    <label><input type="checkbox" checked={critical} onChange={e=>setCritical(e.target.checked)} disabled={busy}/>仅严重告警</label>
    <Notice>发送目标与签名密钥仅在服务端配置。停用后不再创建新任务，已在途请求无法撤回。</Notice>
    {stale&&<Alert type="warning" message="渠道配置已更新，请关闭后重新打开"/>}
    {error&&<Alert type="error" message={error}/>}
    <div className="tools"><Button disabled={busy} onClick={cancel}>取消</Button>
      <Button type="primary" disabled={!services.length||stale} loading={busy} onClick={()=>void save()}>保存渠道</Button></div>
  </>
}
export function useWebhookHistory(session:Session,enabled=true){
  const userId=session.user.id
  return useQuery({queryKey:['inference-webhooks',userId],queryFn:()=>request<History>('/api/admin/inference/webhook-deliveries'),refetchInterval:30000,enabled:enabled&&session.user.role==='admin'})
}
export default function WebhookSettings({session,onSaved}:{session:Session;onSaved:(message:string)=>void}){
  const query=useWebhookHistory(session)
  const data=query.data
  return <section className="panel" aria-label="Webhook 通知">
    <div className="title"><h2>通知渠道</h2><Button type="link" href="/alerts/notifications">通知记录</Button></div>
    {query.isPending?<Spin/>:!data?<Alert type="error" message="无法读取通知渠道"/>:<>
      {query.error&&<Alert type="warning" message="刷新失败，当前显示上次读取的渠道"/>}
      {!data.channels.length?<Notice>尚未配置 Webhook 渠道。请在服务端配置发送目标。</Notice>:
        <AlertSettingsList items={data.channels} title="通知渠道" onSaved={onSaved}
          columns={['渠道','状态','推理服务','通知级别']} id={c=>c.name} name={c=>c.name}
          cells={c=>[c.name+' · '+formats[c.format],<Tag>{c.enabled?'已启用':'已停用'}</Tag>,
            c.services.length?c.services.map(s=>appModes[s]).join('、'):'全部推理服务',c.critical_only?'仅严重告警':'全部级别']}
          edit={(channel,actions)=><ChannelEditor key={channel.name} channel={channel} session={session} {...actions}/>}/>}
    </>}
  </section>
}
