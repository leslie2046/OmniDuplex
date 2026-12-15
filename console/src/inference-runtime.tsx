import { useState } from 'react'
import { Alert, Button, Empty, Spin, Table, Tag, Notice } from './ui'
import GpuHistory from './gpu-history'
import { formatTime, type Session } from './client'
import StageOperations,{useStageTargets} from './stage-operations'
import {StageLogButton,useStageLogTargets} from './stage-logs'
import InstanceMaintenance from './instance-maintenance'

import type { ApiResponse } from './api-contract'

export type RuntimeInventory=ApiResponse<'/api/admin/inference/runtime'>
export type Monitor=RuntimeInventory['monitors'][number]
type Snapshot=NonNullable<Monitor['snapshot']>
export type Replica=Snapshot['stages'][number]['replicas'][number]
type GPU=Snapshot['gpus'][number]
const statusNames={ok:'已采样',unreachable:'采集器不可达',unauthorized:'采集器认证失败',invalid:'快照格式或实例不匹配',stale:'采集数据已过期'}
const states={created:'已创建',running:'运行中',paused:'已暂停',restarting:'重启中',removing:'移除中',exited:'已退出',dead:'异常停止'}
const health={healthy:'健康',unhealthy:'不健康',starting:'初始化中'}
const stageNames:Record<string,string>={head:'Head',asr:'ASR',judge:'Response Judge',llm:'LLM','llm-api':'LLM API','asr-api':'API ASR Worker',talker:'Talker',code2wav:'Code2Wav'}
const stateBadge=(r:Replica|undefined)=>r?<span className={'state '+(r.state==='running'?'active':r.state==='exited'||r.state==='dead'?'pending':'')}>{states[r.state]}</span>:<span className="state pending">未发现容器</span>
const val=(n:number|null|undefined,unit:string)=>n==null?'—':n.toLocaleString('en-US',{maximumFractionDigits:1})+' '+unit
const healthLabel=(r?:Replica)=>r?.health?health[r.health]:'无健康检查'
function fresh(m:Monitor){
  return m.status==='ok'&&m.snapshot&&Date.now()-Date.parse(m.snapshot.sampled_at)<=120000?m.snapshot:null
}

export function stageSummary(monitors:Monitor[]){
  if(!monitors.length)return '—'
  const samples=monitors.map(fresh)
  if(samples.some(s=>!s||s.docker_status!=='ok'))return '—'
  const stages=samples.flatMap(s=>s?.stages||[])
  return stages.filter(s=>s.replicas.length>0&&s.replicas.every(r=>r.state==='running')).length+' / '+stages.length
}

function stageLabel(name:string,profile:string){
  return name==='llm'&&profile==='aura'?'AURA':stageNames[name]||name
}

function RuntimeMonitor({monitor,session,controlEnabled,logsEnabled}:{monitor:Monitor;session:Session;controlEnabled:boolean;logsEnabled:boolean}){
  const [showHistory,setShowHistory]=useState(false)
  const snapshot=fresh(monitor)
  const status=monitor.status==='ok'&&!snapshot?'stale':monitor.status
  const rows=(snapshot?.stages||[]).flatMap(s=>s.replicas.length?s.replicas.map(r=>({key:s.service+':'+r.id,stage:s.service,replica:r as Replica|undefined})):
    [{key:s.service,stage:s.service,replica:undefined}])
  type Row=typeof rows[number]
  const logButton=(r:Row)=>logsEnabled&&r.replica?<StageLogButton target={{monitor_id:monitor.id,service:r.stage,replica:r.replica.id}} label={stageLabel(r.stage,monitor.profile)} session={session}/>:null
  return <section className="panel">
    <div className="title"><div><h2>{monitor.id}</h2><small>{monitor.profile}</small></div><Tag>{statusNames[status]}</Tag></div>
    {!snapshot?<Alert type="warning" message={statusNames[status]} description="不使用旧数据推断当前容器或 GPU 状态。"/>:<>
      <small>主机采样：{formatTime(snapshot.sampled_at)}</small>
      <h3>Head 与 Stage 容器</h3>
      {snapshot.docker_status!=='ok'?<Alert type="warning" message={snapshot.docker_status==='profile_mismatch'?'当前 Compose 部署与监控配置的 profile 不一致':'Docker 状态采集不可用'}/>:<>
        <div className="wide"><Table<Row> flat rowKey="key" dataSource={rows} pagination={false} columns={[
          {title:'阶段',render:(_,r)=>stageLabel(r.stage,monitor.profile)},
          {title:'容器',render:(_,r)=>r.replica?<code>{r.replica.id}</code>:'—'},
          {title:'运行状态',render:(_,r)=>stateBadge(r.replica)},
          {title:'健康检查',render:(_,r)=>r.replica?healthLabel(r.replica):'—'},
          {title:'重启次数',render:(_,r)=>r.replica?.restarts??'—'},
          {title:'启动时间',render:(_,r)=>formatTime(r.replica?.started_at??null)},
          ...(logsEnabled?[{title:'日志',render:(_:unknown,r:Row)=>logButton(r)}]:[])
        ]}/></div>
        <div className="narrow">{rows.map(r=><article key={r.key}><div className="title"><b>{stageLabel(r.stage,monitor.profile)}</b>{stateBadge(r.replica)}</div><dl>
          <dt>容器</dt><dd>{r.replica?.id||'—'}</dd><dt>健康检查</dt><dd>{r.replica?healthLabel(r.replica):'—'}</dd><dt>重启次数</dt><dd>{r.replica?.restarts??'—'}</dd><dt>启动时间</dt><dd>{formatTime(r.replica?.started_at??null)}</dd>
        </dl>{logButton(r)}</article>)}</div>
        <Notice>容器运行状态来自 Docker；没有独立健康检查的 Stage 不等同于模型已加载或已注册到 Head。重启次数仅为当前容器计数。</Notice>
      </>}
      {snapshot.docker_status==='ok'&&!!snapshot.api_asr_worker?.length&&<section aria-label="辅助 CPU Worker">
        <h3>辅助 CPU Worker</h3>
        {snapshot.api_asr_worker.map(r=><article key={r.id}><div className="title"><div><b>API ASR Worker</b><small>CPU · asr-api</small></div>{stateBadge(r)}</div>
          <dl><dt>容器</dt><dd><code>{r.id}</code></dd><dt>健康检查</dt><dd>{healthLabel(r)}</dd><dt>启动时间</dt><dd>{formatTime(r.started_at??null)}</dd></dl>
          {logsEnabled&&<StageLogButton target={{monitor_id:monitor.id,service:'asr-api',replica:r.id}} label="API ASR Worker" session={session}/>}
        </article>)}
        <Notice>此 Worker 不属于 GPU StagePool。健康仅表示通信就绪，不代表供应商识别通过。</Notice>
      </section>}
      <h3>Native Stage 就绪状态</h3>
      {snapshot.native_readiness && Date.now()-snapshot.native_readiness.sampled_at*1000<=45000?
        <section aria-label="Native Stage 就绪状态">
          {snapshot.native_readiness.warmup_pending&&<Notice>Head 正在等待启动预热。</Notice>}
          <small>引擎采样：{formatTime(new Date(snapshot.native_readiness.sampled_at*1000).toISOString())}</small>
          {snapshot.native_readiness.stages.map(s=><article key={s.stage_id}>
            <div className="title"><b>{stageLabel(snapshot.stages[s.stage_id+1]?.service||String(s.stage_id),monitor.profile)}</b>
              <Tag>{s.routable===0?'无可路由副本':s.mode==='local'?'本地适配器可路由':'存在可路由副本'}</Tag></div>
            <small>已附着 {s.attached} · 可路由 {s.routable}</small>
          </article>)}
          <Notice>引擎副本数不等于容器数；本地 API 适配器状态不代表远端模型健康。可路由不保证实际推理成功或有剩余容量。</Notice>
        </section>:<Notice>引擎注册状态未知（旧版 Head、未启用采集、接口不可达或数据过期）。</Notice>}
      <h3>GPU 资源 · 主机级</h3>
      {snapshot.gpu_status!=='ok'?<Alert type="warning" message="NVIDIA GPU 采集不可用"/>:!snapshot.gpus.length?<Empty description="未发现 NVIDIA GPU"/>:
        <><div className="wide"><Table<GPU> flat rowKey="index" dataSource={snapshot.gpus} pagination={false} columns={[
          {title:'GPU',render:(_,g)=>'GPU '+g.index+' · '+g.name},
          {title:'显存占用',render:(_,g)=>val(g.memory_used_mib,'MiB')+' / '+val(g.memory_total_mib,'MiB')},
          {title:'计算利用率',render:(_,g)=>val(g.utilization_percent,'%')},
          {title:'温度',render:(_,g)=>val(g.temperature_c,'°C')},
          {title:'功耗',render:(_,g)=>val(g.power_w,'W')}
        ]}/></div><div className="narrow">{snapshot.gpus.map(g=><article key={g.index}><b>GPU {g.index} · {g.name}</b><dl>
          <dt>显存占用</dt><dd>{val(g.memory_used_mib,'MiB')} / {val(g.memory_total_mib,'MiB')}</dd><dt>计算利用率</dt><dd>{val(g.utilization_percent,'%')}</dd><dt>温度</dt><dd>{val(g.temperature_c,'°C')}</dd><dt>功耗</dt><dd>{val(g.power_w,'W')}</dd>
        </dl></article>)}</div></>}
      <h3>Stage 显存 · NVIDIA 计算进程</h3>
      {snapshot.stage_memory && Date.now()-snapshot.stage_memory.sampled_at*1000<=60000?
        <section aria-label="Stage 显存占用">
          <small>进程采样：{formatTime(new Date(snapshot.stage_memory.sampled_at*1000).toISOString())}</small>
          {snapshot.stage_memory.stages.length+snapshot.stage_memory.unattributed.length===0?<Empty description="未发现 NVIDIA 计算进程"/>:
            [...snapshot.stage_memory.stages,...snapshot.stage_memory.unattributed.map(s=>({...s,service:'unattributed'}))].map(s=><article key={s.service+':'+s.gpu_index}>
              <div className="title"><b>{s.service==='unattributed'?'未归属进程':stageLabel(s.service,monitor.profile)} · GPU {s.gpu_index}</b><Tag>{s.unknown_processes?'部分显存未知':'已观测'}</Tag></div>
              <small>{s.processes} 个计算进程 · {s.unknown_processes===s.processes?'显存未知':val(s.known_memory_mib,'MiB')+(s.unknown_processes?'（已知部分）':'')} · 未知 {s.unknown_processes} 个</small>
            </article>)}
          <Notice>仅匹配 NVIDIA 计算进程与稳定容器 PID 归属；未归属包含其他进程及采样期间变化的进程。未列出的 Stage 不推断为零显存。驱动、图形进程、共享内存等可能使进程合计与主机显存不同。</Notice>
        </section>:<Notice>Stage 显存未知（未启用采集、采集失败或数据过期）。</Notice>}
      <small>GPU 指标为该主机物理设备采样，包括其他进程；不是每个 Stage 独占的显存或算力。不跨主机累计同名 GPU。</small>
    </>}
    <InstanceMaintenance monitorId={monitor.id} session={session}/>
    {controlEnabled&&<StageOperations monitor={monitor} session={session}/>}
    <Button aria-expanded={showHistory} onClick={()=>setShowHistory(v=>!v)}>{showHistory?'收起 GPU 历史趋势':'查看 GPU 历史趋势'}</Button>
    {showHistory&&<GpuHistory monitorId={monitor.id}/>}
  </section>
}

export default function RuntimeDetails({monitors,pending,error,refresh,session}:{monitors:Monitor[];pending:boolean;error:boolean;refresh:()=>void;session:Session}){
  const controls=useStageTargets(session)
  const logs=useStageLogTargets(session)
  return <><section className="panel"><div className="title"><h2>实际运行监控</h2><Button aria-label="刷新监控" aria-busy={pending} disabled={pending} loading={pending} onClick={refresh}>刷新监控</Button></div>
    {error?<Alert type="error" message="运行监控读取失败"/>:pending&&!monitors.length?<Spin/>:!monitors.length?<Notice>尚未配置此推理服务的主机采集器（OD_INFERENCE_MONITORS）。健康探测仍可使用，实际 Stage 和 GPU 状态未知。</Notice>:<small>共配置 {monitors.length} 个采集器，每 30 秒刷新；采样超过 120 秒时隐藏过期指标。</small>}
  </section>{!error&&monitors.map(m=><RuntimeMonitor key={m.id} monitor={m} session={session} controlEnabled={!controls.isError&&!!controls.data?.includes(m.id)} logsEnabled={!logs.isError&&!!logs.data?.includes(m.id)}/>)}</>
}
