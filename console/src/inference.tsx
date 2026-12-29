import {followLink} from './router'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Empty, Icon, Spin } from './ui'
import { request, type Session } from './client'
import { appModes } from './app-modes'
import {useAlertPolicies} from './inference-alert-policies'
import { runtimeCounts, fresh, type RuntimeInventory } from './inference-runtime'
import InferenceDetail from './inference-detail'
import type { ApiResponse } from './api-contract'
import './inference.css'

type Mode=keyof typeof appModes
type Inventory=ApiResponse<'/api/admin/inference/services'>
type Service=Inventory['services'][number]
const healthNames={healthy:'健康',unreachable:'健康探测失败',unknown:'健康状态未知',unconfigured:'未配置',unsupported:'网关待接入'}
const icons={ cascade:'Cpu','minicpm-o':'AudioLines',aura:'AudioLines'} as const
const route=(id:Mode)=>'/services/'+id
const nativeStatus=(monitors:RuntimeInventory['monitors'])=>{
  const snapshots=monitors.map(fresh)
  const replicas=snapshots.flatMap(s=>s?.docker_status==='ok'?s.stages.filter(stage=>stage.service==='omni').flatMap(stage=>stage.replicas):[])
  if(replicas.some(r=>r.state==='running'&&r.health==='healthy'))return '在线'
  if(replicas.some(r=>r.state==='running'))return '运行中（健康未确认）'
  if(replicas.length&&snapshots.every(s=>s?.docker_status==='ok'))return '离线'
  return '未确认'
}
const badge=(s:Service)=><span className={'state '+(s.health==='healthy'?'active':s.health==='unreachable'?'pending':'')}>{healthNames[s.health]}</span>
const metric=(value:string|number,unit='')=><b><strong className="od-card-metric-value">{value}</strong>{value!=='—'&&unit&&<small className="serviceMetricUnit">{unit}</small>}</b>
const failureRate=(s:Service)=>s.measured_responses?((s.failed_responses||0)/s.measured_responses*100).toFixed(1):'—'

export default function InferencePanel({session,serviceId,detailTab}:{session:Session;serviceId?:string;detailTab?:string}){
  const policyQuery=useAlertPolicies(session.user.id,session.user.role==='admin')
  const policies=policyQuery.isError?[]:policyQuery.data??[]
  const query=useQuery({queryKey:['inference-services',session.user.id],queryFn:()=>request<Inventory>('/api/admin/inference/services'),refetchInterval:30000,enabled:session.user.role==='admin'})
  const runtime=useQuery({queryKey:['inference-runtime',session.user.id],queryFn:()=>request<RuntimeInventory>('/api/admin/inference/runtime'),refetchInterval:30000,enabled:session.user.role==='admin'})
  const monitors=runtime.error?[]:runtime.data?.monitors||[]
  const sharedCascade=runtime.data?.shared_cascade===true
  const forService=(id:Mode)=>monitors.filter(m=>m.service===id)
  if(session.user.role!=='admin')return <Alert type="error" message="无权查看推理服务"/>
  const services=query.data?.services||[]
  const selected=services.find(s=>s.id===serviceId)
  if(query.isPending)return <Spin/>
  if(query.error)return <Alert type="error" message="无法读取推理服务" action={<Button onClick={()=>query.refetch()}>重试</Button>}/>
  if(serviceId&&!selected)return <section className="panel"><Empty description="未找到推理服务"/><Button href="/services">返回列表</Button></section>
  if(selected)return <InferenceDetail key={selected.id} service={selected} session={session} monitors={forService(selected.id)} detailTab={detailTab}
    sharedCascade={sharedCascade}
    policies={policies}
    runtimePending={runtime.isPending} runtimeError={!!runtime.error} sampledAt={query.data?.sampled_at??''}
    refreshing={query.isFetching||runtime.isFetching||policyQuery.isFetching}
    refresh={()=>{void query.refetch();void runtime.refetch();void policyQuery.refetch()}}/>
  return <><div className="title"><div><h1>推理服务</h1><p>同一推理模式可配置多个实例。打开服务详情查看实际主机与运行状态。</p></div><div className="tools"><Button icon={<Icon name="RotateCcw"/>} loading={query.isFetching||runtime.isFetching} onClick={()=>{void query.refetch();void runtime.refetch()}}>刷新</Button></div></div>
    <div className="inferenceGrid">{services.map(s=>{
      const {running,ready,note}=runtimeCounts(forService(s.id),sharedCascade)
      return <section className="panel od-card-entry" key={s.id}><div className="title"><div className="identity"><i><Icon name={icons[s.id]} size={24}/></i><div><h2><a className="od-card-link" href={route(s.id)} onClick={followLink} aria-label={appModes[s.id]+'服务详情'}>{appModes[s.id]}</a></h2><small>{s.id}</small></div></div>{s.id==='minicpm-o'?<div className="tools"><span className="state">模型运行：{nativeStatus(forService(s.id))}</span><span>Gateway：{badge(s)}</span></div>:badge(s)}</div>
      <div className="serviceFacts"><div><small>会话中</small>{metric(s.active_sessions??'—')}</div><div><small>运行容器</small>{metric(running)}</div><div><small>推理阶段就绪</small>{metric(ready)}</div></div>
      <div className="servicePerformanceFacts"><small>响应性能 · 近 24 小时</small><div className="serviceFacts"><div><small>平均首音</small>{metric(s.avg_ttfa_ms??'—',' ms')}</div><div><small>首音 P95</small>{metric(s.p95_ttfa_ms??'—',' ms')}</div><div><small>响应失败率</small>{metric(failureRate(s),'%')}</div></div></div>
      {note&&<small role="status">{note}</small>}
      </section>
    })}</div>
  </>
}
