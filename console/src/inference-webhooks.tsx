import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,Notice,Spin,Tag} from './ui'
import {formatTime,request} from './client'
import type {ApiResponse} from './api-contract'

type History=ApiResponse<'/api/admin/inference/webhook-deliveries'>
const labels={pending:'等待发送',sending:'发送中',sent:'已送达',failed:'发送失败'}
export default function WebhookHistory({userId}:{userId:number}){
  const query=useQuery({queryKey:['inference-webhooks',userId],queryFn:()=>request<History>('/api/admin/inference/webhook-deliveries'),refetchInterval:30000})
  const data=query.data
  return <section className="panel" aria-label="Webhook 通知"><div className="title"><h2>Webhook 通知</h2><Button loading={query.isFetching} onClick={()=>void query.refetch()}>刷新通知</Button></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取通知记录"/>:data&&<>
      <h3>通知渠道</h3>
      {!data.channels.length?<Notice>尚未配置 Webhook 渠道。告警检测与历史记录正常运行，无需额外开启通知。</Notice>:data.channels.map(c=><article key={c.name}><div className="title"><b>{c.name}</b><Tag>{c.critical_only?'仅严重告警':'全部级别'}</Tag></div><small>{c.services.length?c.services.join(' · '):'所有推理服务'}</small></article>)}
      <h3>最近发送记录</h3>
      {!data.deliveries.length?<Empty description="暂无通知记录"/>:data.deliveries.map(d=><article key={d.id}><div className="title"><b>{d.channel} · 事件 #{d.event_id}</b><Tag>{labels[d.status]}</Tag></div><small>{formatTime(d.created_at)} · 已尝试 {d.attempts} 次{d.error_code?' · '+d.error_code:''}</small>{d.status==='pending'&&<small>预计下次尝试 {formatTime(d.next_attempt)}</small>}</article>)}
      <Notice>发送目标与签名密钥仅在服务端配置。仅发送已确认的触发与恢复事件；失败最多尝试 5 次，记录保留 30 天。收件端应按 Idempotency-Key 去重，HTTP 2xx 表示接收端已接受请求。</Notice>
    </>}
  </section>
}
