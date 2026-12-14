import {useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,Notice,Spin,Tag,Select} from './ui'
import {formatTime,request,type Session} from './client'
import type {ApiResponse} from './api-contract'

type History=ApiResponse<'/api/admin/inference/webhook-deliveries'>
const labels={pending:'等待发送',sending:'发送中',sent:'已送达',failed:'发送失败'}
type Channel=History['channels'][number]
const formats={generic:'通用 Webhook',wecom:'企业微信',dingtalk:'钉钉',feishu:'飞书'}
function ChannelEditor({channel,session,refresh}:{channel:Channel;session:Session;refresh:()=>void}){
  const [enabled,setEnabled]=useState(channel.enabled)
  const [services,setServices]=useState(channel.services)
  const [critical,setCritical]=useState(channel.critical_only)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const changed=enabled!==channel.enabled||critical!==channel.critical_only||JSON.stringify([...services].sort())!==JSON.stringify([...channel.services].sort())
  async function save(){setBusy(true);setError('');try{await request<Channel>('/api/admin/inference/webhook-channels/'+encodeURIComponent(channel.name),session.csrf,{version:channel.version,enabled,services,critical_only:critical},'PATCH');refresh()}catch(e){setError(e instanceof Error?e.message:'保存失败')}finally{setBusy(false)}}
  return <article><div className="title"><b>{channel.name} · {formats[channel.format]}</b><Tag>{channel.enabled?'已启用':'已停用'}</Tag><Tag>{channel.critical_only?'仅严重告警':'全部级别'}</Tag></div><div className="tools"><label><input type="checkbox" checked={enabled} onChange={e=>setEnabled(e.target.checked)} disabled={busy}/> 启用渠道</label><label><input type="checkbox" checked={critical} onChange={e=>setCritical(e.target.checked)} disabled={busy}/> 仅严重告警</label></div><Select mode="multiple" aria-label={'通知服务 '+channel.name} value={services} onChange={setServices} disabled={busy} placeholder="全部推理服务" options={['cascade-local','cascade-api','minicpm-o','aura'].map(value=>({value,label:value}))}/>{error&&<Alert type="error" message={error}/>}<div className="tools"><Button type="primary" disabled={!changed} loading={busy} onClick={()=>void save()}>保存渠道</Button></div></article>
}
export default function WebhookHistory({session}:{session:Session}){
  const userId=session.user.id
  const query=useQuery({queryKey:['inference-webhooks',userId],queryFn:()=>request<History>('/api/admin/inference/webhook-deliveries'),refetchInterval:30000})
  const data=query.data
  return <section className="panel" aria-label="Webhook 通知"><div className="title"><h2>Webhook 通知</h2><Button loading={query.isFetching} onClick={()=>void query.refetch()}>刷新通知</Button></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取通知记录"/>:data&&<>
      <h3>通知渠道</h3>
      {!data.channels.length?<Notice>尚未配置 Webhook 渠道。告警检测与历史记录正常运行，无需额外开启通知。</Notice>:data.channels.map(c=><ChannelEditor key={c.name+':'+c.version} channel={c} session={session} refresh={()=>void query.refetch()}/>)}
      <h3>最近发送记录</h3>
      {!data.deliveries.length?<Empty description="暂无通知记录"/>:data.deliveries.map(d=><article key={d.id}><div className="title"><b>{d.channel} · 事件 #{d.event_id}</b><Tag>{labels[d.status]}</Tag></div><small>{formatTime(d.created_at)} · 已尝试 {d.attempts} 次{d.error_code?' · '+d.error_code:''}</small>{d.status==='pending'&&<small>预计下次尝试 {formatTime(d.next_attempt)}</small>}</article>)}
      <Notice>发送目标与签名密钥仅在服务端配置。仅发送已确认的触发与恢复事件；失败最多尝试 5 次，记录保留 30 天。收件端应按 Idempotency-Key 去重，机器人渠道还会校验业务返回码。停用后不再创建新任务；待发送任务在领取时检查停用状态，已在途请求无法撤回。</Notice>
    </>}
  </section>
}
