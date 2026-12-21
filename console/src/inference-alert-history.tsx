import {useEffect,useRef,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Drawer,Empty,Notice,Spin,Tag,Table} from './ui'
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
  return <section aria-label="告警记录"><div className="title"><h2>告警记录</h2><div className="tools"><Button href="/settings/alerts">告警规则</Button><Button loading={query.isFetching} onClick={()=>query.refetch()}>刷新告警</Button></div></div>
    {query.isPending?<Spin/>:query.error?<Alert type="error" message="无法读取后台告警"/>:<>
      {engine?.status==='running'?<Notice>后台告警引擎正常 · 最后成功 {formatTime(engine.last_success)} · 本轮 {engine.observations??0} 项观测。检测成功不代表所有被监控服务健康。</Notice>:<Alert type="warning" message={engine?.status==='stale'?'后台告警引擎心跳过期':'后台告警引擎状态未知'} description={engine?.last_success?'最后成功 '+formatTime(engine.last_success)+'；以下记录可能已过期。':'尚无可信的成功检测记录；不能根据空告警列表判定健康。'}/>}
      <h3>当前告警</h3>
      {!active.length?<Empty description="暂无当前告警"/>:active.map((a,i)=><article key={a.alert_key||i}><div className="title"><b>{rules[a.rule]||a.rule} · {a.subject}</b><Tag>{a.severity==='critical'?'严重':'警告'}</Tag></div><small>{a.service} · 最后有效观测 {formatTime(a.last_evaluation)}</small>{action({kind:'active',record:a,trigger:open.get(a.alert_key)})}</article>)}
      <h3>历史告警</h3>
      <ResolvedAlerts resolved={resolved} show={show}/>
      <Notice>缺失观测不会自动恢复；最多关联最近 100 条事件，保留 30 天。触发记录缺失时不估算时长。</Notice>
    </>}
    <Drawer open={!!detail} title="告警详情" returnFocus={trigger} onClose={()=>setDetail(null)}>{record&&<div className="appForm"><h3>{rules[record.rule]||record.rule}</h3><dl><dt>服务</dt><dd>{record.service}</dd><dt>对象</dt><dd>{record.subject}</dd><dt>级别</dt><dd>{record.severity==='critical'?'严重':'警告'}</dd><dt>触发时间</dt><dd>{firing?formatTime(firing.created_at):'—'}</dd>{detail?.kind==='active'?<><dt>最后有效观测</dt><dd>{formatTime(detail.record.last_evaluation)}</dd></>:detail?.kind==='history'?<><dt>恢复时间</dt><dd>{formatTime(detail.record.recovery.created_at)}</dd><dt>持续时间</dt><dd>{alertDuration(firing,detail.record.recovery)}</dd></>:null}</dl>{!firing&&<Notice>触发事件不在返回的历史窗口内。</Notice>}</div>}</Drawer>
  </section>
}

export function ResolvedAlerts({resolved,show}:{resolved:ResolvedAlert[];show:(detail:Detail,element:HTMLElement)=>void}){
  const [selected,setSelected]=useState(()=>Number(new URLSearchParams(location.search).get('page'))||1)
  const pages=Math.max(1,Math.ceil(resolved.length/5))
  const page=Math.min(pages,Math.max(1,Math.floor(selected)))
  const items=resolved.slice((page-1)*5,page*5)
  useEffect(()=>{
    if(selected!==page)setSelected(page)
    const url=new URL(location.href)
    if(page>1)url.searchParams.set('page',String(page))
    else url.searchParams.delete('page')
    if(url.href!==location.href)history.replaceState(history.state,'',url)
  },[page,selected])
  const identity=(a:AlertEvent)=><div className="alertIdentity"><b>{rules[a.rule]??a.rule}</b><small>{a.service} · {a.subject}</small></div>
  const date=(value?:string|null)=>value?formatTime(value):'—'
  const recoveredStatus=<span className="state active">已恢复</span>
  const action=(v:Detail)=><Button size="small" type="link" onClick={e=>{e.stopPropagation();show(v,e.currentTarget)}}>详情</Button>
  const row=(v:Detail)=>({className:'alertRecordRow',onClick:(e:React.MouseEvent<HTMLElement>)=>show(v,e.currentTarget.querySelector('button')??e.currentTarget)})
  return <>
    {resolved.length?<><div className="alertRecordWide"><Table<ResolvedAlert> flat rowKey={a=>a.recovery.id} dataSource={items} onRow={a=>row({kind:'history',record:a})} pagination={false} columns={[
        {title:'告警名称 / 实例',render:(_,a)=>identity(a.recovery)},{title:'触发时间',render:(_,a)=>date(a.trigger?.created_at)},{title:'恢复时间',render:(_,a)=>date(a.recovery.created_at)},{title:'持续时间',render:(_,a)=>alertDuration(a.trigger,a.recovery)},{title:'状态',render:()=>recoveredStatus},{title:'操作',render:(_,a)=>action({kind:'history',record:a})}
      ]}/></div><div className="alertRecordNarrow">{items.map(a=><article key={a.recovery.id}><div className="title">{identity(a.recovery)}{recoveredStatus}</div><small>恢复 {date(a.recovery.created_at)} · {alertDuration(a.trigger,a.recovery)}</small>{action({kind:'history',record:a})}</article>)}</div></>:<Empty description="暂无历史告警"/>}
    <div className="title"><small>共 {resolved.length} 条 · 最近 100 条事件内</small>
      {pages>1&&<nav className="tools" aria-label="历史告警分页">
        <Button disabled={page===1} onClick={()=>setSelected(page-1)}>上一页</Button>
        <span aria-live="polite">{page} / {pages}</span>
        <Button disabled={page===pages} onClick={()=>setSelected(page+1)}>下一页</Button>
      </nav>}
    </div>
  </>
}
