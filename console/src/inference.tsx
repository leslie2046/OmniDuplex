import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Empty, Icon, Notice, Spin } from './ui'
import { request, formatTime, type Session } from './client'
import { appModes } from './app-modes'
import {useAlertPolicies} from './inference-alert-policies'
import InferenceAlerts from './inference-alerts'
import { stageSummary, readySnapshot, type RuntimeInventory } from './inference-runtime'
import InferenceDetail from './inference-detail'
import type { ApiResponse } from './api-contract'
import './inference.css'

type Mode=keyof typeof appModes
type Inventory=ApiResponse<'/api/admin/inference/services'>
type Service=Inventory['services'][number]
const healthNames={healthy:'健康端点正常',unreachable:'健康探测失败',unknown:'健康状态未知',unconfigured:'未配置',unsupported:'网关待接入'}
const icons={ 'cascade-local':'Cpu','cascade-api':'Cloud','minicpm-o':'AudioLines',aura:'AudioLines'} as const
const route=(id:Mode)=>'/services/'+id
const badge=(s:Service)=><span className={'state '+(s.health==='healthy'?'active':s.health==='unreachable'?'pending':'')}>{healthNames[s.health]}</span>
const endpoint=()=>{const url=new URL('/v1/realtime',location.origin);url.protocol=url.protocol==='https:'?'wss:':'ws:';return url.toString()}
const ms=(n:number|null|undefined)=>n==null?'—':n+' ms'
const failureRate=(s:Service)=>s.measured_responses?((s.failed_responses||0)/s.measured_responses*100).toFixed(1)+'%':'—'
function Endpoint({value}:{value:string}){
  const [status,setStatus]=useState('')
  return <><pre className="snippet" tabIndex={0}>{value}</pre><div className="tools"><Button icon={<Icon name="Copy"/>} onClick={async()=>{try{await navigator.clipboard.writeText(value);setStatus('已复制')}catch{setStatus('请手动复制')}}}>{status||'复制地址'}</Button></div></>
}

export default function InferencePanel({session,serviceId,detailTab}:{session:Session;serviceId?:string;detailTab?:string}){
  const [showModels,setShowModels]=useState(false)
  const policyQuery=useAlertPolicies(session.user.id,session.user.role==='admin')
  const policies=policyQuery.isError?[]:policyQuery.data??[]
  const query=useQuery({queryKey:['inference-services',session.user.id],queryFn:()=>request<Inventory>('/api/admin/inference/services'),refetchInterval:30000,enabled:session.user.role==='admin'})
  const runtime=useQuery({queryKey:['inference-runtime',session.user.id],queryFn:()=>request<RuntimeInventory>('/api/admin/inference/runtime'),refetchInterval:30000,enabled:session.user.role==='admin'})
  const monitors=runtime.error?[]:runtime.data?.monitors||[]
  const forService=(id:Mode)=>{
    const direct=monitors.filter(m=>m.service===id)
    if(direct.length||!runtime.data?.shared_cascade||id!=='cascade-api')return direct
    return monitors.filter(m=>m.service==='cascade-local')
  }
  const running=(id:Mode)=>stageSummary(forService(id))
  const routable=(id:Mode)=>{
    const samples=forService(id).map(readySnapshot)
    if(!samples.length||samples.some(s=>!s||s.warmup_pending))return '—'
    const stages=samples.flatMap(s=>s?.stages??[])
    return stages.filter(s=>s.routable>0).length+' / '+stages.length
  }
  if(session.user.role!=='admin')return <Alert type="error" message="无权查看推理服务"/>
  const services=query.data?.services||[]
  const selected=services.find(s=>s.id===serviceId)
  if(query.isPending)return <Spin/>
  if(query.error)return <Alert type="error" message="无法读取推理服务" action={<Button onClick={()=>query.refetch()}>重试</Button>}/>
  if(serviceId&&!selected)return <section className="panel"><Empty description="未找到推理服务"/><Button href="/services">返回列表</Button></section>
  if(selected)return <InferenceDetail key={selected.id} service={selected} session={session} monitors={forService(selected.id)} detailTab={detailTab}
    policies={policies}
    runtimePending={runtime.isPending} runtimeError={!!runtime.error} sampledAt={query.data?.sampled_at??''}
    refreshing={query.isFetching||runtime.isFetching||policyQuery.isFetching}
    refresh={()=>{void query.refetch();void runtime.refetch();void policyQuery.refetch()}}/>
  return <><div className="title"><div><h1>推理服务</h1><p>同一推理模式可配置多个实例。打开服务详情查看实际主机与运行状态。</p></div><div className="tools"><Button icon={<Icon name="RotateCcw"/>} loading={query.isFetching||runtime.isFetching} onClick={()=>{void query.refetch();void runtime.refetch()}}>刷新</Button><Button icon={<Icon name="CodeXml"/>} onClick={()=>setShowModels(true)}>查看接入标识</Button></div></div>
    <div className="inferenceGrid">{services.map(s=><section className="panel" key={s.id}><div className="title"><div className="identity"><i><Icon name={icons[s.id]} size={24}/></i><div><h2>{appModes[s.id]}</h2><small>{s.id}</small></div></div>{badge(s)}</div>
      <div className="serviceFacts"><div><small>网关会话</small><b>{s.active_sessions??'—'}</b></div><div><small>运行容器</small><b>{running(s.id)}</b></div><div><small>Stage 可路由</small><b>{routable(s.id)}</b></div></div>
      <div className="servicePerformanceFacts"><small>响应性能 · 近 24 小时</small><div className="serviceFacts"><div><small>平均首音</small><b>{ms(s.avg_ttfa_ms)}</b></div><div><small>首音 P95</small><b>{ms(s.p95_ttfa_ms)}</b></div><div><small>响应失败率</small><b>{failureRate(s)}</b></div></div></div>
      <div className="title appCardActions"><small>{s.bound_apps} 个应用绑定</small><Button type="link" href={route(s.id)} icon={<Icon name="ChevronRight" size={16}/>}>服务详情</Button></div></section>)}</div>
    <InferenceAlerts services={services} monitors={monitors} sampledAt={query.data?.sampled_at??''} runtimeError={!!runtime.error} runtimePending={runtime.isPending} policies={policies} showCenter/>
    <small>最后采样：{formatTime(query.data?.sampled_at??null)}。运行容器为全部副本运行的阶段数（含 Head）；Stage 可路由为有可路由副本的 Native 阶段数。缺失或过期采样不推测为零。</small>
    <Dialog open={showModels} title="已配置的公开接入标识" footer={null} onCancel={()=>setShowModels(false)}><div className="appForm"><Endpoint value={endpoint()}/>{services.filter(s=>s.configured&&s.gateway_supported).length?services.filter(s=>s.configured&&s.gateway_supported).map(s=><code key={s.id}>{s.id}</code>):<Empty description="暂无已配置服务"/>}<Notice>应用密钥或短期票据决定推理服务。显式传入 model 时须与应用绑定一致。公开标识不代表实际可用。</Notice></div></Dialog>
  </>
}
