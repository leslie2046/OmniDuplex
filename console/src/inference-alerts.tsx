import {Button,Notice,Tag} from './ui'
import {appModes} from './app-modes'
import type {ApiResponse} from './api-contract'
import type {Policy} from './inference-alert-policies'
import type {Monitor} from './inference-runtime'

type Service=ApiResponse<'/api/admin/inference/services'>['services'][number]
type Finding={id:string;service:Service['id'];severity:'warning'|'critical';message:string}
const fresh=(stamp:number,now:number,age:number)=>Number.isFinite(stamp)&&now-stamp>=-10000&&now-stamp<=age

export function detectFindings(services:Service[],monitors:Monitor[],sampledAt:string,now=Date.now(),policies:Policy[]=[]):Finding[]{
  const result:Finding[]=[]
  const rule=(service:string)=>policies.find(p=>p.service===service)
  const add=(service:Service['id'],id:string,severity:Finding['severity'],message:string)=>result.push({id:service+':'+id,service,severity,message})
  if(fresh(Date.parse(sampledAt),now,120000)){
    for(const s of services){
      if(s.configured&&s.health==='unreachable')add(s.id,'health','critical','上游健康探测失败')
      const p=rule(s.id)
      if(p&&(s.ttfa_samples??0)>=p.min_samples&&s.p95_ttfa_ms!=null&&s.p95_ttfa_ms>=p.ttfa_ms)
        add(s.id,'ttfa','warning','近 24 小时 TTFA P95 '+s.p95_ttfa_ms+' ms（阈值 '+p.ttfa_ms.toLocaleString('en-US')+' ms）')
      if(p&&(s.measured_responses??0)>=p.min_samples&&(s.failed_responses??0)*100>=(s.measured_responses??1)*p.failure_percent)
        add(s.id,'failure','warning','近 24 小时响应失败率 '+((s.failed_responses??0)/(s.measured_responses??1)*100).toFixed(1)+'%（阈值 '+p.failure_percent+'%）')
    }
  }
  for(const m of monitors){
    const emit=(id:string,severity:Finding['severity'],message:string)=>add(m.service,m.id+':'+id,severity,m.id+' · '+message)
    const snap=m.snapshot
    if(m.status!=='ok'||!snap||!fresh(Date.parse(snap.sampled_at),now,120000)){
      const reason=m.status==='unauthorized'?'采集认证失败':m.status==='invalid'?'采集快照无效':m.status==='unreachable'?'采集器不可达':'采集数据不可用或过期'
      emit('monitor','warning',reason)
      continue
    }
    if(snap.docker_status!=='ok')emit('docker','warning','Docker 采集不可用或部署不匹配')
    else for(const stage of snap.stages){
      const name=stage.service==='llm'&&m.profile==='aura'?'AURA':stage.service
      if(!stage.replicas.length)emit('missing:'+stage.service,'warning',name+' 未发现容器')
      else if(stage.replicas.some(r=>['exited','dead'].includes(r.state)||r.health==='unhealthy'))
        emit('container:'+stage.service,'warning',name+' 存在异常容器')
    }
    const native=snap.native_readiness
    if(native&&fresh(native.sampled_at*1000,now,45000)&&!native.warmup_pending){
      for(const s of native.stages)if(s.routable===0){
        const name=snap.stages[s.stage_id+1]?.service??String(s.stage_id)
        emit('routing:'+s.stage_id,'critical',(name==='llm'&&m.profile==='aura'?'AURA':name)+' 无可路由副本')
      }
    }
    const p=rule(m.service)
    if(p&&snap.gpu_status==='ok')for(const g of snap.gpus){
      if(g.memory_total_mib!=null&&g.memory_total_mib>0&&g.memory_used_mib!=null&&g.memory_used_mib*100>=g.memory_total_mib*p.gpu_percent)
        emit('gpu:'+g.index,'warning','GPU '+g.index+' 显存水位 '+(100*g.memory_used_mib/g.memory_total_mib).toFixed(1)+'%（阈值 '+p.gpu_percent+'%）')
    }
  }
  return result.sort((a,b)=>Number(b.severity==='critical')-Number(a.severity==='critical')||a.id.localeCompare(b.id))
}

export default function InferenceAlerts({services,monitors,sampledAt,runtimeError=false,runtimePending=false,policies=[],showCenter=false}:{services:Service[];monitors:Monitor[];sampledAt:string;runtimeError?:boolean;runtimePending?:boolean;policies?:Policy[];showCenter?:boolean}){
  const findings=detectFindings(services,monitors,sampledAt,Date.now(),policies)
  return <section className="panel" aria-label="当前异常检测">
    <div className="title"><h2>当前异常检测</h2><div className="tools"><Tag>{findings.length} 条异常</Tag>{showCenter&&<Button type="link" href="/alerts">告警中心</Button>}</div></div>
    {runtimeError?<Notice>运行监控读取失败，主机检测结果未知。</Notice>:runtimePending?<Notice>正在读取运行监控。</Notice>:!monitors.length?<Notice>未配置主机采集器，主机及 Stage 检测不可用。</Notice>:null}
    {!fresh(Date.parse(sampledAt),Date.now(),120000)&&<Notice>服务性能采样过期，性能检测结果未知。</Notice>}
    {!policies.length&&<Notice>告警规则暂不可用，数值阈值检测未知。</Notice>}
    {!findings.length?<Notice>当前可用观测未触发规则，不代表全部服务健康。</Notice>:findings.map(f=><article key={f.id}><div className="title"><b>{appModes[f.service]}</b><Tag>{f.severity==='critical'?'严重':'警告'}</Tag></div><p>{f.message}</p></article>)}
    <small>基于页面当前快照，每 30 秒随服务和监控刷新；性能阈值及最低样本数采用各服务已保存规则，窗口为近 24 小时。显存高水位不是 OOM 证明。未启用、过期、缺失及预热中的引擎观测不推断故障。此处是即时预览，不代表已确认的后台告警。</small>
  </section>
}
