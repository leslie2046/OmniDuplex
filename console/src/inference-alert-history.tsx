import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,Notice,Spin,Tag} from './ui'
import {formatTime,request} from './client'
import type {ApiResponse} from './api-contract'

type History=ApiResponse<'/api/admin/inference/alerts'>
export const rules:Record<string,string>={monitor_unavailable:'采集器异常',docker_unavailable:'Docker 采集异常',container_abnormal:'容器异常',no_routable_replica:'无可路由副本',gpu_memory_high:'GPU 显存水位过高',ttfa_high:'TTFA 超阈值',failure_rate_high:'响应失败率超阈值',upstream_unreachable:'上游不可达'}
export function useAlertHistory(){
  return useQuery({queryKey:['inference-alert-history'],queryFn:()=>request<History>('/api/admin/inference/alerts'),refetchInterval:60000})
}
export default function AlertHistory({service}:{service?:string}){
  const query=useAlertHistory()
  const engine=query.data?.engine
  const active=query.data?.active.filter(a=>!service||a.service===service)??[]
  const events=query.data?.events.filter(a=>!service||a.service===service)??[]
  return <section className="panel" aria-label="后台告警记录"><div className="title"><h2>后台告警记录</h2><Button loading={query.isFetching} onClick={()=>query.refetch()}>刷新告警</Button></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取后台告警"/>:<>
      {engine?.status==='running'?<Notice>后台告警引擎正常 · 最后成功 {formatTime(engine.last_success)} · 本轮 {engine.observations??0} 项观测。检测成功不代表所有被监控服务健康。</Notice>:<Alert type="warning" message={engine?.status==='stale'?'后台告警引擎心跳过期':'后台告警引擎状态未知'} description={engine?.last_success?'最后成功 '+formatTime(engine.last_success)+'；以下记录可能已过期。':'尚无可信的成功检测记录；不能根据空告警列表判定健康。'}/>}
      <h3>活动告警</h3>
      {!active.length?<Empty description="暂无活动告警记录"/>:active.map((a,i)=><article key={a.service+':'+a.subject+':'+a.rule+':'+i}><div className="title"><b>{rules[a.rule]||a.rule} · {a.subject}</b><Tag>{a.severity==='critical'?'严重':'警告'}</Tag></div><small>{a.service} · 最后有效观测 {formatTime(a.last_evaluation)}</small></article>)}
      <h3>最近告警事件</h3>
      {!events.length?<Empty description="暂无告警事件"/>:events.map(e=><article key={e.id}><div className="title"><b>{rules[e.rule]||e.rule} · {e.subject}</b><Tag>{e.transition==='firing'?'触发':'恢复'}</Tag></div><small>{e.service} · {formatTime(e.created_at)}</small></article>)}
      <Notice>按服务配置的连续有效观测次数确认触发或恢复。缺失观测不会自动恢复；记录可能反映上一次有效观测。最多展示最近 100 条事件，保留 30 天。</Notice>
    </>}
  </section>
}
