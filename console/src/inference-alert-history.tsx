import {useRef,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Drawer,Empty,Notice,Spin,Tag} from './ui'
import {formatTime,request} from './client'
import type {ApiResponse} from './api-contract'
import {alertDuration,alertLifecycles,type AlertEvent,type AlertState,type ResolvedAlert} from './alert-lifecycle'

type History=ApiResponse<'/api/admin/inference/alerts'>
export const rules:Record<string,string>={monitor_unavailable:'采集器异常',docker_unavailable:'Docker 采集异常',container_abnormal:'容器异常',no_routable_replica:'无可路由副本',gpu_memory_high:'GPU 显存水位过高',ttfa_high:'TTFA 超阈值',failure_rate_high:'响应失败率超阈值',upstream_unreachable:'上游不可达'}
export function useAlertHistory(userId:number,enabled=true){
  return useQuery({queryKey:['inference-alert-history',userId],queryFn:()=>request<History>('/api/admin/inference/alerts'),refetchInterval:60000,enabled})
}
type Detail={kind:'active';record:AlertState;trigger?:AlertEvent}|{kind:'history';record:ResolvedAlert}
export default function AlertHistory({service,userId}:{service?:string;userId:number}){
  const query=useAlertHistory(userId)
  const engine=query.data?.engine
  const active=query.data?.active.filter(a=>!service||a.service===service)??[]
  const {open,resolved}=alertLifecycles(query.data?.events.filter(a=>!service||a.service===service)??[])
  const [detail,setDetail]=useState<Detail|null>(null)
  const trigger=useRef<HTMLElement|null>(null)
  const show=(value:Detail,element:HTMLElement)=>{trigger.current=element;setDetail(value)}
  const action=(value:Detail)=><Button size="small" type="link" onClick={e=>{e.stopPropagation();show(value,e.currentTarget)}}>详情</Button>
  const record=detail?.kind==='active'?detail.record:detail?.kind==='history'?detail.record.recovery:undefined
  const firing=detail?.kind==='active'?detail.trigger:detail?.kind==='history'?detail.record.trigger:undefined
  return <section className="panel" aria-label="后台告警记录"><div className="title"><h2>后台告警记录</h2><Button loading={query.isFetching} onClick={()=>query.refetch()}>刷新告警</Button></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取后台告警"/>:<>
      {engine?.status==='running'?<Notice>后台告警引擎正常 · 最后成功 {formatTime(engine.last_success)} · 本轮 {engine.observations??0} 项观测。检测成功不代表所有被监控服务健康。</Notice>:<Alert type="warning" message={engine?.status==='stale'?'后台告警引擎心跳过期':'后台告警引擎状态未知'} description={engine?.last_success?'最后成功 '+formatTime(engine.last_success)+'；以下记录可能已过期。':'尚无可信的成功检测记录；不能根据空告警列表判定健康。'}/>}
      <h3>当前告警</h3>
      {!active.length?<Empty description="暂无当前告警"/>:active.map((a,i)=><article key={a.alert_key||i}><div className="title"><b>{rules[a.rule]||a.rule} · {a.subject}</b><Tag>{a.severity==='critical'?'严重':'警告'}</Tag></div><small>{a.service} · 最后有效观测 {formatTime(a.last_evaluation)}</small>{action({kind:'active',record:a,trigger:open.get(a.alert_key)})}</article>)}
      <h3>历史告警</h3>
      {!resolved.length?<Empty description="暂无历史告警"/>:resolved.map(a=><article key={a.recovery.id}><div className="title"><b>{rules[a.recovery.rule]||a.recovery.rule} · {a.recovery.subject}</b><Tag>已恢复</Tag></div><small>{a.recovery.service} · 恢复 {formatTime(a.recovery.created_at)} · {alertDuration(a.trigger,a.recovery)}</small>{action({kind:'history',record:a})}</article>)}
      <Notice>缺失观测不会自动恢复；最多关联最近 100 条事件，保留 30 天。触发记录缺失时不估算时长。</Notice>
    </>}
    <Drawer open={!!detail} title="告警详情" returnFocus={trigger} onClose={()=>setDetail(null)}>{record&&<div className="appForm"><h3>{rules[record.rule]||record.rule}</h3><dl><dt>服务</dt><dd>{record.service}</dd><dt>对象</dt><dd>{record.subject}</dd><dt>级别</dt><dd>{record.severity==='critical'?'严重':'警告'}</dd><dt>触发时间</dt><dd>{firing?formatTime(firing.created_at):'—'}</dd>{detail?.kind==='active'?<><dt>最后有效观测</dt><dd>{formatTime(detail.record.last_evaluation)}</dd></>:detail?.kind==='history'?<><dt>恢复时间</dt><dd>{formatTime(detail.record.recovery.created_at)}</dd><dt>持续时间</dt><dd>{alertDuration(firing,detail.record.recovery)}</dd></>:null}</dl>{!firing&&<Notice>触发事件不在返回的历史窗口内。</Notice>}</div>}</Drawer>
  </section>
}
