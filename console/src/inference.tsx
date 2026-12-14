import { navigate } from './router'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Empty, Icon, Notice, Select, Spin, Table, Tag } from './ui'
import { request, formatTime, type Session } from './client'
import { appModes } from './app-modes'
import AlertPolicies, {useAlertPolicies} from './inference-alert-policies'
import WebhookHistory from './inference-webhooks'
import AlertHistory from './inference-alert-history'
import InferenceAlerts from './inference-alerts'
import InferencePerformance from './inference-performance'
import RuntimeDetails, { stageSummary, type RuntimeInventory } from './inference-runtime'
import type { ApiResponse } from './api-contract'
import ServiceMaintenance from './service-maintenance'
import RollingJobs from './rolling-jobs'
import './inference.css'

type Mode=keyof typeof appModes
type Inventory=ApiResponse<'/api/admin/inference/services'>
type Service=Inventory['services'][number]
const healthNames={healthy:'健康端点正常',unreachable:'健康探测失败',unknown:'健康状态未知',unconfigured:'未配置',unsupported:'网关待接入'}
const icons={ 'cascade-local':'Cpu','cascade-api':'Cloud','minicpm-o':'AudioLines',aura:'AudioLines'} as const
const route=(id:Mode)=>'/services/'+id
const badge=(s:Service)=><span className={'state '+(s.health==='healthy'?'active':s.health==='unreachable'?'pending':'')}>{healthNames[s.health]}</span>
const endpoint=()=>{const url=new URL('/v1/realtime',location.origin);url.protocol=url.protocol==='https:'?'wss:':'ws:';return url.toString()}
const stageReference:Record<Mode,string[]>={
  'cascade-local':['ASR','Judge','LLM','Talker','Code2Wav'],
  'cascade-api':['ASR','Judge','LLM API','Talker','Code2Wav'],
  'minicpm-o':['端到端'],
  aura:['ASR','AURA','Talker','Code2Wav']
}
const ms=(n:number|null|undefined)=>n==null?'—':n+' ms'
const failureRate=(s:Service)=>s.measured_responses?((s.failed_responses||0)/s.measured_responses*100).toFixed(1)+'%':'—'
function Endpoint({value}:{value:string}){
  const [status,setStatus]=useState('')
  return <><pre className="snippet" tabIndex={0}>{value}</pre><div className="tools"><Button icon={<Icon name="Copy"/>} onClick={async()=>{try{await navigator.clipboard.writeText(value);setStatus('已复制')}catch{setStatus('请手动复制')}}}>{status||'复制地址'}</Button></div></>
}

export default function InferencePanel({session,serviceId}:{session:Session;serviceId?:string}){
  const [showModels,setShowModels]=useState(false)
  const policyQuery=useAlertPolicies(session.user.id,session.user.role==='admin')
  const policies=policyQuery.isError?[]:policyQuery.data??[]
  const query=useQuery({queryKey:['inference-services',session.user.id],queryFn:()=>request<Inventory>('/api/admin/inference/services'),refetchInterval:30000,enabled:session.user.role==='admin'})
  const runtime=useQuery({queryKey:['inference-runtime',session.user.id],queryFn:()=>request<RuntimeInventory>('/api/admin/inference/runtime'),refetchInterval:30000,enabled:session.user.role==='admin'})
  const monitors=runtime.error?[]:runtime.data?.monitors||[]
  const forService=(id:Mode)=>monitors.filter(m=>m.service===id)
  const running=(id:Mode)=>stageSummary(forService(id))
  if(session.user.role!=='admin')return <Alert type="error" message="无权查看推理服务"/>
  const services=query.data?.services||[]
  const selected=services.find(s=>s.id===serviceId)
  if(query.isPending)return <Spin/>
  if(query.error)return <Alert type="error" message="无法读取推理服务" action={<Button onClick={()=>query.refetch()}>重试</Button>}/>
  if(serviceId&&!selected)return <section className="panel"><Empty description="未找到推理服务"/><Button href="/services">返回列表</Button></section>
  if(selected)return <><div className="title"><div><h1>{appModes[selected.id]}</h1><p>{selected.id}　·　{forService(selected.id).length?forService(selected.id).length+' 个已配置采集器':'实例数量未知'}</p></div><div className="tools"><Select aria-label="切换推理服务" value={selected.id} options={services.map(s=>({value:s.id,label:appModes[s.id]}))} onChange={(id:Mode)=>{navigate(route(id))}}/><Button href="/services" icon={<Icon name="ArrowLeft"/>}>全部服务</Button></div></div>
    <div className="appSplit"><section className="panel"><h2>近 24 小时响应性能</h2><dl><dt>平均首音</dt><dd>{ms(selected.avg_ttfa_ms)}</dd><dt>首音 P95</dt><dd>{ms(selected.p95_ttfa_ms)}</dd><dt>首音样本</dt><dd>{selected.ttfa_samples??0}</dd><dt>响应失败率</dt><dd>{failureRate(selected)}</dd><dt>已测响应</dt><dd>{selected.measured_responses??0}</dd></dl><Notice>仅统计当前身份域网关已留存的响应。首音基于已完成且测得 TTFA 的响应；失败率分母为已完成或失败的响应，不含取消及未完成。未测得首音不填估算值。</Notice></section><section className="panel"><h2>实例状态</h2><dl><dt>健康探测</dt><dd>{badge(selected)}</dd><dt>上游配置</dt><dd>{selected.configured?'已配置':'未配置'}</dd><dt>应用绑定</dt><dd>{selected.bound_apps}</dd><dt>已启用应用</dt><dd>{selected.enabled_apps}</dd><dt>有效网关连接</dt><dd>{selected.active_sessions??'—'}</dd><dt>平均首音</dt><dd>{ms(selected.avg_ttfa_ms)}</dd><dt>运行容器阶段</dt><dd>{running(selected.id)}</dd><dt>采样时间</dt><dd>{formatTime(query.data?.sampled_at??null)}</dd></dl><Notice>健康端点返回 200 仅表示该探测正常，不代表所有模型和 Stage 已就绪。</Notice></section></div>
    <section className="panel"><div className="title"><h2>模型与 Stage</h2><Tag>只读</Tag></div><dl><dt>公开服务标识</dt><dd>{selected.id}</dd><dt>网关原生模型映射</dt><dd>{selected.native_model||'待接入'}</dd></dl>
      {!!stageReference[selected.id].length&&<><small>目标架构参考（不是运行时探测）</small><div className="tools inferenceChain">{stageReference[selected.id].map((name,i)=><span key={name}>{i>0&&<Icon name="ArrowRight" size={16}/>}<Tag>{name}</Tag></span>)}</div></>}
      <Notice>参考架构不代表实际加载模型。下方监控显示 Docker 与主机 GPU 实际采样，支持可选原生 Stage 成员注册观测；每 Stage 实际推理验证仍待完成。</Notice></section>
    <ServiceMaintenance key={selected.id} session={session} service={selected.id}/>
    <RollingJobs key={'rolling-'+selected.id} session={session} service={selected.id}/>
    <InferenceAlerts services={[selected]} monitors={forService(selected.id)} sampledAt={query.data?.sampled_at??''} runtimeError={!!runtime.error} runtimePending={runtime.isPending} policies={policies}/>
    <AlertPolicies session={session} policies={policies} pending={policyQuery.isPending} error={policyQuery.isError} service={selected.id}/>
    <AlertHistory service={selected.id}/>
    <InferencePerformance key={selected.id} service={selected.id}/>
    <RuntimeDetails session={session} monitors={forService(selected.id)} pending={runtime.isFetching} error={!!runtime.error} refresh={()=>{void runtime.refetch()}}/>
    <section className="panel"><h2>接入示例</h2>{selected.configured&&selected.gateway_supported?<Endpoint value={endpoint()+'?model='+selected.id}/>:<Notice>当前服务未配置或网关尚未支持，不能通过此入口建立连接。</Notice>}<small>各阶段可能并行执行，耗时之和不等于客户端首音延迟。</small></section>
  </>
  return <><div className="title"><div><h1>推理服务</h1><p>同一推理模式可配置多个实例。打开服务详情查看实际主机与运行状态。</p></div><Button icon={<Icon name="CodeXml"/>} onClick={()=>setShowModels(true)}>查看接入标识</Button></div>
    <div className="inferenceGrid">{services.map(s=><section className="panel" key={s.id}><div className="title"><div className="identity"><i><Icon name={icons[s.id]} size={24}/></i><div><h2>{appModes[s.id]}</h2><small>{s.id}</small></div></div>{badge(s)}</div>
      <div className="appFacts"><div><small>有效网关连接</small><b>{s.active_sessions??'—'}</b></div><div><small>平均首音</small><b>{ms(s.avg_ttfa_ms)}</b></div><div><small>运行容器阶段</small><b>{running(s.id)}</b></div></div>
      <div className="title appCardActions"><small>{s.bound_apps} 个应用绑定</small><Button type="link" href={route(s.id)} icon={<Icon name="ChevronRight" size={16}/>}>服务详情</Button></div></section>)}</div>
    <InferenceAlerts services={services} monitors={monitors} sampledAt={query.data?.sampled_at??''} runtimeError={!!runtime.error} runtimePending={runtime.isPending} policies={policies}/>
    <AlertPolicies session={session} policies={policies} pending={policyQuery.isPending} error={policyQuery.isError}/>
    <AlertHistory/>
    <WebhookHistory session={session}/>
    <section className="panel"><div className="title"><h2>统一接入地址</h2><Tag>{location.protocol==='https:'?'WSS':'WS'} / {location.port||(location.protocol==='https:'?'443':'80')}</Tag></div><Endpoint value={endpoint()}/><Notice>应用密钥或短期票据决定推理服务。显式传入 model 时，须与应用绑定一致。</Notice></section>
    <section className="panel"><div className="title"><h2>运行性能</h2><Button icon={<Icon name="RotateCcw"/>} loading={query.isFetching} onClick={()=>{void query.refetch();void runtime.refetch()}}>刷新</Button></div>
      <div className="wide"><Table<Service> flat rowKey="id" dataSource={services} pagination={false} columns={[
        {title:'推理服务',render:(_,s)=>appModes[s.id]},{title:'平均首音',render:(_,s)=>ms(s.avg_ttfa_ms)},{title:'首音 P95',render:(_,s)=>ms(s.p95_ttfa_ms)},{title:'响应失败率',render:(_,s)=>failureRate(s)},{title:'健康探测',render:(_,s)=>badge(s)},{title:'运行容器阶段',render:(_,s)=>running(s.id)},{title:'操作',render:(_,s)=><Button type="link" href={route(s.id)}>模型与 Stage</Button>}
      ]}/></div><div className="narrow">{services.map(s=><article key={s.id}><div className="title"><b>{appModes[s.id]}</b>{badge(s)}</div><dl><dt>平均首音</dt><dd>{ms(s.avg_ttfa_ms)}</dd><dt>首音 P95</dt><dd>{ms(s.p95_ttfa_ms)}</dd><dt>响应失败率</dt><dd>{failureRate(s)}</dd><dt>运行容器阶段</dt><dd>{running(s.id)}</dd></dl><Button type="link" href={route(s.id)}>模型与 Stage</Button></article>)}</div>
      <small>最后采样：{formatTime(query.data?.sampled_at??null)}。性能窗口为近 24 小时；运行容器阶段包括 Head，全部副本运行中才计入。未配置、不可达或过期的监控不推测状态。</small>
    </section>
    <Dialog open={showModels} title="已配置的公开接入标识" footer={null} onCancel={()=>setShowModels(false)}><div className="appForm">{services.filter(s=>s.configured&&s.gateway_supported).length?services.filter(s=>s.configured&&s.gateway_supported).map(s=><code key={s.id}>{s.id}</code>):<Empty description="暂无已配置服务"/>}<Notice>此处展示部署配置，不等同于已授权应用的 /v1/models 响应，也不保证实时可用。</Notice></div></Dialog>
  </>
}
