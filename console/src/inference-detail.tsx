import {useState} from 'react'
import {Alert,Button,Dialog,Drawer,Empty,Icon,Notice,PageTabs,Select,Tag} from './ui'
import {formatTime,type Session} from './client'
import {navigate} from './router'
import {appModes} from './app-modes'
import type {ApiResponse} from './api-contract'
import {type Policy} from './inference-alert-policies'
import AlertHistory,{rules,useAlertHistory} from './inference-alert-history'
import InferenceAlerts from './inference-alerts'
import InferencePerformance from './inference-performance'
import GpuHistory from './gpu-history'
import {fresh,monitorStatus,runtimeCounts,RuntimeOperations,RuntimeOverview,type Monitor} from './inference-runtime'
import ServiceMaintenance,{useMaintenance} from './service-maintenance'
import RollingJobs from './rolling-jobs'
import InstanceMaintenance from './instance-maintenance'

type Inventory=ApiResponse<'/api/admin/inference/services'>
type Service=Inventory['services'][number]
type Tab='overview'|'performance'|'alerts'|'operations'
const healthNames={healthy:'健康端点正常',unreachable:'健康探测失败',unknown:'健康状态未知',unconfigured:'未配置',unsupported:'网关待接入'}
const maintenanceNames={accepting:'正常接入',draining:'会话排空中',gateway_drained:'网关已排空'}
const profiles={cascade:'cascade_judge_9b',aura:'aura','minicpm-o':'minicpm-o'}
const route=(service:string,tab:Tab='overview')=>'/services/'+service+(tab==='overview'?'':'/'+tab)
const ms=(value:number|null|undefined)=>value==null?'—':value+' ms'
const rate=(s:Service)=>s.measured_responses?(100*s.failed_responses/s.measured_responses).toFixed(1)+'%':'—'

function Metrics({service,monitor}:{service:Service;monitor?:Monitor}){
  const {running,ready}=runtimeCounts(monitor?[monitor]:[])
  const cascade=service.id==='cascade'
  const data=[
    ['运行容器',running,cascade?'当前实例 · 含 Head 和 API Worker':'当前实例 · 含 Head'],
    ['推理阶段就绪',ready,cascade?'当前实例 · Native Stage 与 API Worker':'当前实例 · Native Stage'],
    ['有效网关会话',String(service.active_sessions??'—'),'服务级 · 当前'],
    ['平均首音',ms(service.avg_ttfa_ms),'服务级 · 近 24 小时 · '+(service.ttfa_samples??0)+' 样本'],
  ]
  return <section className="panel inferenceMetrics" aria-label="服务核心指标">{data.map(([name,value,note])=><div key={name}><small>{name}</small><strong>{value}</strong><small>{note}</small></div>)}</section>
}

export default function InferenceDetail({service,session,monitors,detailTab,policies,runtimePending,runtimeError,sampledAt,refresh,refreshing,sharedCascade}:{service:Service;session:Session;monitors:Monitor[];detailTab?:string;policies:Policy[];runtimePending:boolean;runtimeError:boolean;sampledAt:string;refresh:()=>void;refreshing:boolean;sharedCascade:boolean}){
  const tab:Tab=detailTab==='performance'||detailTab==='alerts'||detailTab==='operations'?detailTab:'overview'
  const [chosen,setChosen]=useState<string|undefined>(undefined)
  const [showDeployment,setShowDeployment]=useState(false)
  const [showModels,setShowModels]=useState(false)
  const [copied,setCopied]=useState(false)
  const history=useAlertHistory(session.user.id)
  const maintenance=useMaintenance(session)
  const maintenanceRow=maintenance.isError?undefined:maintenance.data?.find(m=>m.service===service.id)
  const monitor=monitors.find(m=>m.id===chosen)??monitors[0]
  const snap=fresh(monitor)
  const profile=monitor?.profile??profiles[service.id]
  const active=history.isError?undefined:history.data?.active.filter(a=>a.service===service.id)
  const engine=history.isError?undefined:history.data?.engine
  const status=monitor?monitorStatus(monitor):runtimePending?'读取中':runtimeError?'读取失败':'未配置'
  const items=[
    {id:'overview',label:'运行概览',href:route(service.id)},
    {id:'performance',label:'性能与资源',href:route(service.id,'performance')},
    {id:'alerts',label:'告警'+(active?.length?' '+active.length:''),href:route(service.id,'alerts')},
    {id:'operations',label:'运维',href:route(service.id,'operations')},
  ]
  const url=new URL('/v1/realtime',location.origin)
  url.protocol=url.protocol==='https:'?'wss:':'ws:'
  url.searchParams.set('model',service.id)
  const available=service.configured&&service.gateway_supported
  const go=(next:Tab)=>navigate(route(service.id,next))
  const refreshAll=()=>{refresh();void history.refetch();void maintenance.refetch()}
  return <div className="inferenceDetail">
    <div className="title inferenceDetailHeading"><div><div className="tools"><h1>{appModes[service.id]}</h1><span className={'state '+(service.health==='healthy'?'active':service.health==='unreachable'?'pending':'')}>{healthNames[service.health]}</span></div>
      <p><code>{service.id}</code> · {maintenanceRow?maintenanceNames[maintenanceRow.state]:service.id==='minicpm-o'?'维护未接入':'维护状态未知'} · {runtimeError?'监控读取失败':monitors.length?monitors.length+' 个监控实例':runtimePending?'监控读取中':'未配置监控实例'}</p></div>
      <div className="tools"><Button href="/services" type="text" icon={<Icon name="ArrowLeft"/>}>全部服务</Button><Button onClick={()=>{setCopied(false);setShowModels(true)}}>公开标识</Button><Button icon={<Icon name="RotateCcw"/>} aria-label="刷新监控" aria-busy={refreshing} disabled={refreshing} loading={refreshing} onClick={refreshAll}>刷新</Button></div>
    </div>
    {!monitor&&!runtimePending&&!runtimeError&&service.id==='cascade'&&<Notice>请在 OD_INFERENCE_MONITORS 中为全级联的实际运行实例配置采集端点。</Notice>}
    <Metrics service={service} monitor={monitor}/>
    <PageTabs label="服务详情" current={tab} items={items}/>
    {tab!=='alerts'&&<div className="title inferenceInstanceBar"><div className="tools"><b>实例</b>
      {monitors.length?<Select aria-label="选择监控实例" virtual={false} value={monitor?.id} options={monitors.map(m=>({value:m.id,label:m.id}))} onChange={setChosen}/>:<small>尚未配置采集器</small>}
      <span className={'state '+(status==='采集正常'?'active':status==='未配置'?'':'pending')}>{status}</span></div>
      <small>采样 {formatTime(snap?.sampled_at??null)} · 30 秒刷新</small></div>}
    {tab==='overview'&&<>
      <RuntimeOverview monitor={monitor} profile={profile} sharedCascade={sharedCascade} session={session} pending={runtimePending} error={runtimeError} refresh={refresh}
        deployment={()=>setShowDeployment(true)} history={()=>go('performance')}/>
      {active?.length?<div className="inferenceAlertStrip"><Icon name="Info"/><div><b>{active.length} 条活动告警待确认</b><small>{rules[active[0].rule]||active[0].rule} · 最后有效观测 {formatTime(active[0].last_evaluation)}</small></div><Button type="link" onClick={()=>go('alerts')}>查看告警 →</Button></div>:
        history.isError||engine?.status!=='running'?<div className="inferenceAlertStrip"><Icon name="Info"/><small>后台告警状态未知，不能据此判定无故障。</small><Button type="link" onClick={()=>go('alerts')}>查看告警 →</Button></div>:null}
    </>}
    {tab==='performance'&&<div className="inferencePerformanceGrid">
      <div className="inferencePerformanceColumn"><section className="panel"><div className="title"><h2>响应性能</h2><Tag>服务级 · 近 24 小时</Tag></div><div className="inferenceResponseMetrics">
        <div><small>平均 TTFA</small><strong>{ms(service.avg_ttfa_ms)}</strong></div><div><small>TTFA P95</small><strong>{ms(service.p95_ttfa_ms)}</strong></div><div><small>失败率</small><strong>{rate(service)}</strong></div>
      </div><small>TTFA 有效样本 {service.ttfa_samples??0} · 已测响应 {service.measured_responses??0}</small></section>
      <InferencePerformance key={service.id} service={service.id}/></div>
      <section className="panel inferenceHistoryPanel">{monitor?<GpuHistory key={monitor.id} monitorId={monitor.id}/>:<><h2>GPU 历史趋势</h2><Empty description="尚未配置监控实例"/></>}</section>
    </div>}
    {tab==='alerts'&&<>
      <div className="title"><div className="tools"><b>告警中心</b>{engine&&<span className={'state '+(engine.status==='running'?'active':'pending')}>{engine.status==='running'?'后台检测正常':'后台检测状态未知'}</span>}</div>
        <div className="tools"><Button href="/settings/alerts">告警规则</Button><Button loading={history.isFetching} onClick={()=>history.refetch()}>刷新</Button></div></div>
      <AlertHistory service={service.id} userId={session.user.id}/>
      <InferenceAlerts services={[service]} monitors={monitors} sampledAt={sampledAt} runtimeError={runtimeError} runtimePending={runtimePending} policies={policies}/>

    </>}
    {tab==='operations'&&<><div className="inferenceMaintenanceGrid"><ServiceMaintenance key={service.id} session={session} service={service.id}/><section className="panel">{monitor?<InstanceMaintenance key={monitor.id} monitorId={monitor.id} session={session}/>:<><h2>实例维护</h2><Notice>尚未配置运维实例。</Notice></>}</section></div>
      {<RuntimeOperations key={monitor?.id??profile} monitor={monitor} session={session}/>}
      <RollingJobs key={'rolling-'+service.id} session={session} service={service.id}/></>}
    <Drawer open={showDeployment} title="部署信息" onClose={()=>setShowDeployment(false)}><div className="appForm">
      <dl>{service.id==='cascade'&&<><dt>实例</dt><dd>{monitor?.id??'—'}</dd>{sharedCascade&&<><dt>运行模式</dt><dd>共享全级联</dd></>}</>}
        <dt>公开服务标识</dt><dd><code>{service.id}</code></dd><dt>网关原生模型映射</dt><dd>{service.native_model||'待接入'}</dd><dt>部署 profile</dt><dd>{profile}</dd><dt>上游配置</dt><dd>{service.configured?'已配置':'未配置'}</dd><dt>应用绑定</dt><dd>{service.bound_apps}</dd><dt>已启用应用</dt><dd>{service.enabled_apps}</dd><dt>服务采样时间</dt><dd>{formatTime(sampledAt)}</dd></dl>
      <Notice>部署信息只读。网关原生标识不代表实际加载的每个模型；运行时状态以当前采样为准。</Notice>
    </div></Drawer>
    <Dialog open={showModels} title="公开接入标识" footer={null} onCancel={()=>setShowModels(false)}><div className="appForm">
      <dl><dt>model</dt><dd><code>{service.id}</code></dd></dl>
      {available?<><pre className="snippet" tabIndex={0}>{url.toString()}</pre><Button icon={<Icon name="Copy"/>} onClick={async()=>{try{await navigator.clipboard.writeText(url.toString());setCopied(true)}catch{setCopied(false)}}}>{copied?'已复制':'复制地址'}</Button></>:<Notice>当前服务未配置或网关尚未支持，不能通过此入口建立连接。</Notice>}
      <Notice>应用密钥或短期票据决定实际授权；显式传入 model 时须与应用一致。公开标识不代表实际生成已通过验证。</Notice>
    </div></Dialog>
  </div>
}

