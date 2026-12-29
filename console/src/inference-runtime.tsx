import {useRef,useState} from 'react'
import type {ComponentProps} from 'react'
import {Alert,Button,Drawer,Empty,Icon,Notice,Popover,Spin,Table,Tag} from './ui'
import {formatTime,type Session} from './client'
import StageOperations,{useStageTargets} from './stage-operations'
import {StageLogButton,useStageLogTargets} from './stage-logs'
import type {ApiResponse} from './api-contract'
import {apiWorkers,apiWorkerLabel,sampledWorkers} from './inference-workers'
import {CapacityValue,useCapacity} from './inference-capacity'

export type RuntimeInventory=ApiResponse<'/api/admin/inference/runtime'>
export type Monitor=RuntimeInventory['monitors'][number]
type Snapshot=NonNullable<Monitor['snapshot']>
export type Replica=Snapshot['stages'][number]['replicas'][number]
type GPU=Snapshot['gpus'][number]
type NativeStage=NonNullable<Snapshot['native_readiness']>['stages'][number]
type StageMemory=NonNullable<Snapshot['stage_memory']>
type MemoryRow=StageMemory['stages'][number]
const statusNames={ok:'已采样',unreachable:'采集器不可达',unauthorized:'采集器认证失败',invalid:'快照格式或实例不匹配',stale:'采集数据已过期'}
const states={created:'已创建',running:'运行中',paused:'已暂停',restarting:'重启中',removing:'移除中',exited:'已退出',dead:'异常停止'}
const health={healthy:'健康',unhealthy:'不健康',starting:'初始化中'}
const stageNames:Record<string,string>={omni:'原生端到端',head:'Head',asr:'ASR',judge:'Response Judge',llm:'LLM',talker:'Talker',code2wav:'Code2Wav'}
const profiles:Record<string,string[]>={cascade_judge_9b:['asr','judge','llm','talker','code2wav'],aura:['asr','llm','talker','code2wav'],e2e:['omni']}
const stateBadge=(r:Replica|undefined)=>r?<span className={'state '+(r.state==='running'?'active':r.state==='exited'||r.state==='dead'?'pending':'')}>{states[r.state]}</span>:<span className="state pending">未发现容器</span>
const val=(n:number|null|undefined,unit:string)=>n==null?'—':n.toLocaleString('en-US',{maximumFractionDigits:1})+unit
const gib=(n:number|null|undefined)=>n==null?'—':(n/1024).toFixed(2)+' GiB'
const healthLabel=(r?:Replica)=>r?.health?health[r.health]:'未配置 Docker 探针'
const within=(stamp:number,age:number,now=Date.now())=>Number.isFinite(stamp)&&now-stamp>=-10000&&now-stamp<=age

export function fresh(m:Monitor|undefined){
  return m?.status==='ok'&&m.snapshot&&within(Date.parse(m.snapshot.sampled_at),120000)?m.snapshot:null
}
function readySnapshot(snap:Snapshot|null){
  const data=snap?.native_readiness
  return snap?.docker_status==='ok'&&data&&within(data.sampled_at*1000,45000)?data:null
}
function memorySnapshot(m:Monitor){
  const snap=fresh(m)
  const memory=snap?.stage_memory
  return snap?.docker_status==='ok'&&memory&&within(memory.sampled_at*1000,60000)?memory:null
}
export function monitorStatus(m:Monitor){
  if(m.status!=='ok')return statusNames[m.status]
  const snap=fresh(m)
  return !snap?'采集数据已过期':snap.docker_status!=='ok'||snap.gpu_status!=='ok'?'部分采集失败':'采集正常'
}
function workerReadiness(replicas:Replica[]){
  const running=replicas.filter(r=>r.state==='running')
  if(running.some(r=>r.health==='healthy'))return true
  return running.some(r=>r.health==null)?null:false
}
export function runtimeCounts(monitors:Monitor[],sharedCascade=false):{running:string;ready:string;note?:string}{
  const unknown={running:'—',ready:'—'}
  if(!monitors.length)return unknown
  const samples=monitors.map(fresh).filter(s=>s!==null)
  if(samples.length!==monitors.length||samples.some(s=>s.docker_status!=='ok'))return {...unknown,note:'运行采样缺失或已过期。'}

  const workerGroups=samples.map(sampledWorkers)
  const workers=workerGroups.flat()
  const replicas=[...samples.flatMap(s=>s.stages.flatMap(stage=>stage.replicas)),...workers.flatMap(w=>w.replicas)]
  const running=replicas.filter(r=>r.state==='running').length+' / '+replicas.length
  const native=samples.map(readySnapshot)
  if(native.some(s=>!s))return {running,ready:'—',note:samples.every(s=>s.profile==='e2e')?'未采集内部 Native Stage 就绪指标。':'未采集到有效的 Head 就绪快照。'}
  if(native.some(s=>s?.warmup_pending))return {running,ready:'—',note:'Head 正在等待启动预热。'}

  const workerStates=workers.map(w=>workerReadiness(w.replicas))
  if(workerStates.includes(null))return {running,ready:'—',note:'有 API Worker 的 Docker 探针结果缺失。'}
  const stages=native.flatMap(s=>s?.stages??[])
  const ready=stages.filter(s=>s.routable>0).length+workerStates.filter(s=>s===true).length
  const partial=workerGroups.some((group,i)=>samples[i].profile==='cascade_judge_9b'
    &&(sharedCascade||group.length>0)&&group.length<apiWorkers.length)
  return {running,ready:ready+' / '+(stages.length+workers.length),
    note:partial?'部分 API Worker 未上报，汇总按已采集范围展示。':undefined}
}
export function stageLabel(name:string,profile:string){
  return apiWorkerLabel(name)??(name==='llm'&&profile==='aura'?'AURA':stageNames[name]||name)
}
function readyLabel(r?:NativeStage){
  return r?<span className={r.routable>0?'active':'pending'}>{r.routable}/{r.attached}</span>:'—'
}
type StageRow={service:string;replicas:Replica[];ready?:NativeStage;nativeExpected:boolean;warming:boolean;memory:MemoryRow[];apiWorker?:boolean}
function rowsFor(m:Monitor,snap:Snapshot,native:ReturnType<typeof readySnapshot>):StageRow[]{
  const memory=memorySnapshot(m)
  const services=profiles[m.profile]??[]
  return snap.stages.map(stage=>{
    const stageId=m.profile==='e2e'?-1:services.indexOf(stage.service)
    return {...stage,nativeExpected:stageId>=0,warming:!!native?.warmup_pending,
      ready:native?.warmup_pending?undefined:native?.stages.find(n=>n.stage_id===stageId),
      memory:memory?.stages.filter(x=>x.service===stage.service)??[]}
  })
}
function memoryLabel(rows:MemoryRow[]){
  if(!rows.length||rows.every(r=>r.unknown_processes===r.processes))return '—'
  return gib(rows.reduce((n,r)=>n+r.known_memory_mib,0))+(rows.some(r=>r.unknown_processes>0)?'（部分）':'')
}
function dockerLabel(row:StageRow){
  if(row.replicas.length<=1)return stateBadge(row.replicas[0])
  const running=row.replicas.filter(r=>r.state==='running').length
  return <span className={'state '+(running===row.replicas.length?'active':'pending')}>{running}/{row.replicas.length} 运行中</span>
}
function observeHealth(row:StageRow):{label:string;source:string;tone?:'active'|'pending'}{
  if(!row.replicas.length)return {label:'—',source:'—'}
  const docker='Docker 探针'
  const head='Head · Native 就绪快照'
  const values=row.replicas.map(r=>r.health)
  if(values.includes('unhealthy'))return {label:'不健康',source:docker,tone:'pending'}
  if(values.includes('starting'))return {label:'初始化中',source:docker}
  if(row.replicas.some(r=>r.state!=='running'))return {label:'容器未就绪',source:'Docker 容器状态',tone:'pending'}
  if(row.ready){
    if(row.ready.routable===0)return {label:'无可路由副本',source:head,tone:'pending'}
    if(row.ready.routable<Math.max(row.ready.attached,row.replicas.length))return {label:'部分可路由',source:head,tone:'pending'}
    return {label:'健康',source:head,tone:'active'}
  }
  if(row.nativeExpected)return row.warming?{label:'启动预热中',source:head}:
    {label:'Native 状态未知',source:head,tone:'pending'}
  if(values.every(v=>v==='healthy'))return {label:'健康',source:docker,tone:'active'}
  return {label:values.every(v=>!v)?'未配置 Docker 探针':'部分未配置探针',source:docker}
}
function healthSummary({label,tone}:ReturnType<typeof observeHealth>){
  return tone?<span className={'state '+tone}>{label}</span>:label
}
const cascadeRowsWithoutLog=new Set(['head','asr','judge','llm','talker','code2wav','asr-api'])
function StagePanel({monitor,profile,sharedCascade,session,deployment,refresh}:{monitor?:Monitor;profile:string;sharedCascade:boolean;session:Session;deployment:()=>void;refresh:()=>void}){
  const [detail,setDetail]=useState<string|null>(null)
  const trigger=useRef<HTMLElement|null>(null)
  const cascade=profile==='cascade_judge_9b'
  const snap=fresh(monitor)
  const e2e=profile==='e2e'
  const capacity=useCapacity(session,e2e?undefined:monitor?.id)
  const capacityRows=snap&&!capacity.isError?capacity.data?.rows:undefined
  const native=readySnapshot(snap)
  const rows=monitor&&snap?.docker_status==='ok'?rowsFor(monitor,snap,native):[]
  const workers:StageRow[]=sampledWorkers(snap).map(worker=>({...worker,nativeExpected:false,warming:false,memory:[],apiWorker:true}))
  const missingWorkers=apiWorkers.filter(({field})=>!snap?.[field]?.length).map(({name})=>name)
  const selected=[...rows,...workers].find(s=>s.service===detail)
  const observation=selected&&observeHealth(selected)
  const rowOffersLog=(row:StageRow)=>!e2e&&row.replicas.length===1&&(!cascade||!cascadeRowsWithoutLog.has(row.service))&&(!row.apiWorker||row.service==='asr-api')
  const logs=useStageLogTargets(session,!!monitor&&[...rows,...workers].some(rowOffersLog))
  const logsEnabled=!!monitor&&!logs.isError&&!!logs.data?.includes(monitor.id)
  const ref=profiles[profile]??[]
  const show=(service:string,element:HTMLElement)=>{trigger.current=element;setDetail(service)}
  const rowLog=(row:StageRow,replica:Replica)=>monitor&&logsEnabled?
    <StageLogButton target={{monitor_id:monitor.id,service:row.service as Parameters<typeof StageLogButton>[0]['target']['service'],replica:replica.id}} label={stageLabel(row.service,profile)} session={session} compact/>:null
  const label=(row:StageRow)=><b>{stageLabel(row.service,profile)}{row.apiWorker&&<small> · CPU</small>}</b>
  const actions=(row:StageRow)=><div className="tools inferenceRowActions"><Button size="small" type="link"
    aria-label={`${stageLabel(row.service,profile)} 详情`} onClick={e=>show(row.service,e.currentTarget)}>详情</Button>{rowOffersLog(row)&&rowLog(row,row.replicas[0])}</div>
  const columns:ComponentProps<typeof Table<StageRow>>['columns']=[
    {title:'阶段',width:cascade?'21%':undefined,render:(_,r)=>label(r)},
    {title:'Docker',width:cascade?'12%':undefined,render:(_,r)=>dockerLabel(r)},
    {title:'Native 可路由',width:cascade?'13%':undefined,render:(_,r)=>readyLabel(r.ready)},
    {title:'显存',width:cascade?'12%':undefined,align:'right',render:(_,r)=>memoryLabel(r.memory)},
    {title:'健康状态',width:cascade?'16%':undefined,render:(_,r)=>healthSummary(observeHealth(r))},
    {title:'并发上限',width:cascade?'13%':undefined,render:(_,r)=><CapacityValue service={r.service} rows={capacityRows}/>},
    {title:'操作',width:cascade?'13%':undefined,align:'right',render:(_,r)=>actions(r)},
  ]
  const narrowRows=(group:StageRow[])=>group.map(row=><article key={row.service}>
    <div className="title">{label(row)}{dockerLabel(row)}</div>
    <div className="title"><small>{row.apiWorker?healthSummary(observeHealth(row)):
      <>Native 可路由 {readyLabel(row.ready)} · 显存 {memoryLabel(row.memory)} · {healthSummary(observeHealth(row))}</>}</small>{actions(row)}</div>
    <div className="title"><small>并发上限</small><CapacityValue service={row.service} rows={capacityRows}/></div>
  </article>)
  return <section className={'panel inferenceStagePanel'+(cascade?' inferenceCascadeStage':'')} aria-label="流水线与 Stage">
    <div className="title"><h2>流水线与 Stage</h2><Button type="link" size="small" onClick={deployment}>部署信息</Button></div>
    <div className="inferenceTopology" aria-label="参考流水线与实际路由状态">{ref.map((service,i)=>{
      const row=rows.find(r=>r.service===service)
      return <div className="inferenceNodeWrap" key={service}>
        {i>0&&<Icon name="ArrowRight" size={16}/>}
        <button type="button" className="inferenceNode" disabled={!row} onClick={e=>show(service,e.currentTarget)}><b>{service==='judge'?'Judge':stageLabel(service,profile)}</b><small>{row?.ready?readyLabel(row.ready):row?.warming?'预热中':'未知'}</small></button>
      </div>
    })}</div>
    {!monitor?<Empty description="尚未配置此推理服务的主机采集器"/>:!snap?<><Alert type="warning" message={monitorStatus(monitor)} description="不使用旧数据推断当前 Stage 状态。"/><Button onClick={refresh}>重新采集</Button></>:snap.docker_status!=='ok'?<Alert type="warning" message={snap.docker_status==='profile_mismatch'?'当前 Compose 部署与监控配置的 profile 不一致':'Docker 状态采集不可用'}/>:<>
      {native?.warmup_pending?<div role="status"><Notice>Head 正在等待启动预热。</Notice></div>:
        cascade&&!native&&<div role="status"><Notice>未采集到有效的 Head 就绪快照。Docker 状态与已采集的显存仍可查看。</Notice></div>}
      <div className="inferenceStageWide"><Table<StageRow> flat size="small" tableLayout={cascade?'fixed':undefined} scroll={cascade?undefined:{x:'max-content'}}
        rowKey="service" dataSource={rows} pagination={false} columns={columns} aria-label="运行容器与 Stage 状态"/></div>
      <div className="inferenceStageNarrow">{narrowRows(rows)}</div>
      {workers.length>0&&<section aria-label="API Workers" className="inferenceWorkerGroup">
        <h3>API Worker</h3>
        <div className="inferenceStageWide"><Table<StageRow> flat size="small" tableLayout="fixed" scroll={undefined}
          rowKey="service" dataSource={workers} pagination={false} columns={columns} aria-label="API Worker 状态"/></div>
        <div className="inferenceStageNarrow">{narrowRows(workers)}</div>
        {workers.some(w=>workerReadiness(w.replicas)===null)&&<small>有 API Worker 的 Docker 探针结果缺失。</small>}
      </section>}
      {cascade&&(sharedCascade||workers.length>0)&&missingWorkers.length>0&&
        <small>当前采集器未返回 API {missingWorkers.join('、')} 容器观测。</small>}
    </>}
    <small className="inferenceNote">{cascade?'API Worker 显示 Docker 探针状态。Native 可路由状态取自 Head。':'Docker、引擎路由与显存为独立观测；架构参考不代表实际模型加载。'} <Popover content={<div className="inferenceHelp">可路由不保证推理成功或有剩余容量。未配置健康检查不代表故障；缺测不推断为零。API Worker 为独立 CPU 服务，不计入 Native Stage。显存为稳定容器 PID 关联的计算进程采样。</div>}><Button size="small" type="text" icon={<Icon name="Info" size={16}/>} aria-label="运行状态口径"/></Popover></small>
    <Drawer open={detail!==null} title={detail?stageLabel(detail,profile)+' · Stage 详情':''} returnFocus={trigger} onClose={()=>setDetail(null)}>
      {!selected||!observation?<Notice>当前采样已不可用，不能推断该 Stage 状态。</Notice>:<div className="appForm">
        <dl>{cascade?<><dt>Compose 服务</dt><dd><code>{selected.service}</code></dd></>:<><dt>阶段</dt><dd>{stageLabel(selected.service,profile)}</dd></>}
          <dt>Docker</dt><dd>{dockerLabel(selected)}</dd><dt>健康状态</dt><dd>{healthSummary(observation)}</dd><dt>健康来源</dt><dd>{observation.source}</dd><dt>Native 可路由</dt><dd>{readyLabel(selected.ready)}</dd><dt>进程显存</dt><dd>{memoryLabel(selected.memory)}</dd></dl>
        {selected.ready&&<small>已附着 {selected.ready.attached} · 可路由 {selected.ready.routable} · {selected.ready.mode==='local'?'本地适配器（不代表远端推理健康）':'协调器注册'}</small>}
        <h3>容器副本</h3>{!selected.replicas.length?<Empty description="未发现容器"/>:selected.replicas.map(replica=><article key={replica.id} className="inferenceReplica"><div className="title"><code>{replica.id}</code>{stateBadge(replica)}</div><dl><dt>Docker 探针</dt><dd>{healthLabel(replica)}</dd><dt>重启次数</dt><dd>{replica.restarts}</dd><dt>启动时间</dt><dd>{formatTime(replica.started_at)}</dd></dl></article>)}
        {selected.apiWorker?<Notice>Worker 探针验证本地进程提供服务。真实合成、转录或生成以应用请求验证为准。</Notice>:<>
          <h3>GPU 计算进程</h3>{selected.memory.length?selected.memory.map(m=><article key={m.gpu_index}><b>GPU {m.gpu_index}</b><p>{m.processes} 个进程 · {memoryLabel([m])} · 未知 {m.unknown_processes} 个</p></article>):<small>暂无可归属的显存观测。</small>}
          {cascade&&selected.nativeExpected&&!selected.ready?<Notice>当前没有可用的阶段级就绪观测。</Notice>:
            <Notice>健康检查和可路由仅表示当前观测状态；不等于实际推理验证。重启次数为当前容器计数。</Notice>}
        </>}
      </div>}
    </Drawer>
  </section>
}
function GpuCard({g,memory}:{g:GPU;memory:StageMemory|null}){
  const used=g.memory_used_mib,total=g.memory_total_mib
  const percent=used!=null&&total!=null&&total>0?used/total*100:null
  const stage=memory?.stages.filter(s=>s.gpu_index===g.index)??[]
  const other=memory?.unattributed.filter(s=>s.gpu_index===g.index)??[]
  const attributed=stage.reduce((n,s)=>n+s.known_memory_mib,0),unattributed=other.reduce((n,s)=>n+s.known_memory_mib,0)
  const unknown=[...stage,...other].reduce((n,s)=>n+s.unknown_processes,0)
  const residual=used==null?null:used-attributed-unattributed
  const split=memory&&total!=null&&total>0&&residual!=null&&residual>=0&&unknown===0&&percent!=null&&percent<=100
  const width=(n:number)=>total&&total>0?Math.max(0,Math.min(100,n/total*100)):0
  return <div className="inferenceGpuCard">
    <b>{g.name} <small>· GPU {g.index}</small></b>
    <div className="inferenceGpuValue">{gib(used)} <small>/ {gib(total)}</small></div>
    {percent!=null&&<><svg className="inferenceMemoryBar" viewBox="0 0 100 4" preserveAspectRatio="none" role="img" aria-label={'显存占用 '+percent.toFixed(1)+'%'}>
      <rect className="memoryFree" width="100" height="4"/>
      {split?<><rect className="memoryStage" width={width(attributed)} height="4"/><rect className="memoryUnknown" x={width(attributed)} width={width(unattributed)} height="4"/><rect className="memoryOther" x={width(attributed+unattributed)} width={width(residual!)} height="4"/></>:<rect className="memoryStage" width={Math.max(0,Math.min(100,percent))} height="4"/>}
    </svg><div className="title"><small>已用 {percent.toFixed(1)}%</small><small>剩余 {gib(Math.max(0,total!-used!))}</small></div></>}
    <div className="inferenceGpuMini"><div><small>利用率</small><b>{val(g.utilization_percent,'%')}</b></div><div><small>温度</small><b>{val(g.temperature_c,'°C')}</b></div><div><small>功耗</small><b>{val(g.power_w,' W')}</b></div></div>
    {memory?<div className="inferenceGpuLegend"><div><i className="memoryStage"/>已归属 Stage <span>{gib(attributed)}{unknown?'（已知）':''}</span></div><div><i className="memoryUnknown"/>未归属进程 <span>{gib(unattributed)}{unknown?'（已知）':''}</span></div>
      {split?<div><i className="memoryOther"/>其他差额 <span>{gib(residual)}</span></div>:<small>进程与主机采样口径不同{unknown?'，部分进程显存未知':''}。</small>}</div>:<small>Stage 显存归属暂不可用。</small>}
  </div>
}
export function RuntimeOverview({monitor,profile,sharedCascade,session,refresh,deployment,history,pending,error}:{monitor?:Monitor;profile:string;sharedCascade:boolean;session:Session;refresh:()=>void;deployment:()=>void;history:()=>void;pending:boolean;error:boolean}){
  const snap=fresh(monitor)
  return <>{error?<Alert type="error" message="运行监控读取失败" action={<Button onClick={refresh}>重试</Button>}/>:pending&&!monitor?<Spin/>:null}
    <div className="inferenceRuntimeGrid">
      <StagePanel key={monitor?.id??profile} monitor={monitor} profile={profile} sharedCascade={sharedCascade} session={session} deployment={deployment} refresh={refresh}/>
      <section className="panel inferenceGpuPanel" aria-label="GPU 资源">
        <div className="title"><h2>GPU 资源 <Tag>主机级</Tag></h2><Popover content={<div className="inferenceHelp">主机级物理 GPU 包括所有进程；各 Stage 仅统计可归属的 NVIDIA 计算进程。进程合计可能与主机显存不同，不跨主机累计。</div>}><Button type="text" size="small" aria-label="显存统计说明" icon={<Icon name="Info" size={16}/>}/></Popover></div>
        {!snap?<Empty description="暂无实时 GPU 数据"/>:snap.gpu_status!=='ok'?<Alert type="warning" message="NVIDIA GPU 采集不可用"/>:!snap.gpus.length?<Empty description="未发现 NVIDIA GPU"/>:snap.gpus.map(g=><GpuCard key={g.index} g={g} memory={monitor?memorySnapshot(monitor):null}/>)}
        <div className="title inferenceGpuFooter"><small>GPU 历史趋势</small><Button type="link" aria-label="查看 GPU 历史趋势" disabled={!monitor} onClick={history}>查看 →</Button></div>
      </section>
    </div></>
}
export function RuntimeOperations({monitor,session}:{monitor?:Monitor;session:Session}){
  const controls=useStageTargets(session)
  if(monitor&&!controls.isError&&!controls.isPending&&controls.data?.includes(monitor.id))return <StageOperations key={monitor.id} monitor={monitor} session={session}/>
  return <section className="panel" aria-label="Stage 远程运维"><h2>Stage 远程运维</h2>
    {!monitor?<Empty description="尚未配置运维实例"/>:controls.isError?<Alert type="error" message="无法读取 Stage 运维权限"/>:controls.isPending?<Spin/>:<Notice>此实例未配置 Stage Control 运维入口。</Notice>}
  </section>
}

