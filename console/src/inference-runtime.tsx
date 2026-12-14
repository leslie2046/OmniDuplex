import { Alert, Button, Empty, Spin, Table, Tag, Notice } from './ui'
import { formatTime } from './client'

export type Replica={id:string;state:'created'|'running'|'paused'|'restarting'|'removing'|'exited'|'dead';health:'healthy'|'unhealthy'|'starting'|null;restarts:number;started_at:string|null}
type Stage={service:string;replicas:Replica[]}
type GPU={index:number;name:string;memory_total_mib:number|null;memory_used_mib:number|null;utilization_percent:number|null;temperature_c:number|null;power_w:number|null}
type Snapshot={version:1;profile:string;sampled_at:string;docker_status:'ok'|'unavailable'|'profile_mismatch';gpu_status:'ok'|'unavailable';stages:Stage[];gpus:GPU[]}
export type Monitor={id:string;service:string;profile:string;status:'ok'|'unreachable'|'unauthorized'|'invalid'|'stale';snapshot:Snapshot|null}
export type RuntimeInventory={sampled_at:string;monitors:Monitor[]}
const statusNames={ok:'已采样',unreachable:'采集器不可达',unauthorized:'采集器认证失败',invalid:'快照格式或实例不匹配',stale:'采集数据已过期'}
const states={created:'已创建',running:'运行中',paused:'已暂停',restarting:'重启中',removing:'移除中',exited:'已退出',dead:'异常停止'}
const health={healthy:'健康',unhealthy:'不健康',starting:'初始化中'}
const stageNames:Record<string,string>={head:'Head',asr:'ASR',judge:'Response Judge',llm:'LLM','llm-api':'LLM API',talker:'Talker',code2wav:'Code2Wav'}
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

function RuntimeMonitor({monitor}:{monitor:Monitor}){
  const snapshot=fresh(monitor)
  const status=monitor.status==='ok'&&!snapshot?'stale':monitor.status
  const rows=(snapshot?.stages||[]).flatMap(s=>s.replicas.length?s.replicas.map(r=>({key:s.service+':'+r.id,stage:s.service,replica:r as Replica|undefined})):
    [{key:s.service,stage:s.service,replica:undefined}])
  type Row=typeof rows[number]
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
          {title:'启动时间',render:(_,r)=>formatTime(r.replica?.started_at??null)}
        ]}/></div>
        <div className="narrow">{rows.map(r=><article key={r.key}><div className="title"><b>{stageLabel(r.stage,monitor.profile)}</b>{stateBadge(r.replica)}</div><dl>
          <dt>容器</dt><dd>{r.replica?.id||'—'}</dd><dt>健康检查</dt><dd>{r.replica?healthLabel(r.replica):'—'}</dd><dt>重启次数</dt><dd>{r.replica?.restarts??'—'}</dd><dt>启动时间</dt><dd>{formatTime(r.replica?.started_at??null)}</dd>
        </dl></article>)}</div>
        <Notice>容器运行状态来自 Docker；没有独立健康检查的 Stage 不等同于模型已加载或已注册到 Head。重启次数仅为当前容器计数。</Notice>
      </>}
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
      <small>GPU 指标为该主机物理设备采样，包括其他进程；不是每个 Stage 独占的显存或算力。不跨主机累计同名 GPU。</small>
    </>}
  </section>
}

export default function RuntimeDetails({monitors,pending,error,refresh}:{monitors:Monitor[];pending:boolean;error:boolean;refresh:()=>void}){
  return <><section className="panel"><div className="title"><h2>实际运行监控</h2><Button aria-label="刷新监控" aria-busy={pending} disabled={pending} loading={pending} onClick={refresh}>刷新监控</Button></div>
    {error?<Alert type="error" message="运行监控读取失败"/>:pending&&!monitors.length?<Spin/>:!monitors.length?<Notice>尚未配置此推理服务的主机采集器（OD_INFERENCE_MONITORS）。健康探测仍可使用，实际 Stage 和 GPU 状态未知。</Notice>:<small>共配置 {monitors.length} 个采集器，每 30 秒刷新；采样超过 120 秒时隐藏过期指标。</small>}
  </section>{!error&&monitors.map(m=><RuntimeMonitor key={m.id} monitor={m}/>)}</>
}
