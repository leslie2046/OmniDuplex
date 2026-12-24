import {useRef,useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Dialog,Empty,Notice,Popover,Spin,Table,Tag} from './ui'
import {formatTime,request,type Session} from './client'
import type {ApiBody,ApiResponse} from './api-contract'
import {useMaintenance} from './service-maintenance'
import {useInstanceMaintenance} from './instance-maintenance'
import type {Monitor} from './inference-runtime'
import {apiWorkerLabel,sampledWorkers} from './inference-workers'
import {CapacitySettings} from './inference-capacity'

const root='/api/admin/inference/stage-operations' as const
type Body=ApiBody<typeof root,'post'>
type Operation=ApiResponse<typeof root,'post',202>
type History=ApiResponse<typeof root>
const labels:Record<Operation['state'],string>={submitting:'正在提交',running:'重启或等待注册',rejected:'已拒绝',unknown:'结果不确定',restart_returned:'容器已重启（未验证）',service_routable:'Stage 已恢复可路由',manually_resolved:'人工核查解除（未验证推理）'}
const active=(op:Operation)=>op.state==='submitting'||op.state==='running'
const follow=(op:Operation)=>active(op)||op.state==='unknown'
type Recovery=ApiBody<'/api/admin/inference/stage-operations/{operation_id}/resolve','post'>
const recoverable=(op:Operation)=> (follow(op)||op.state==='restart_returned')&&Date.now()-Date.parse(op.updated_at)>=(op.service==='release'?40:25)*60000
const supported=(name:string):name is Body['service']=>['asr','judge','llm','talker','code2wav','asr-api'].includes(name)

export function useStageTargets(session:Session){
  return useQuery({queryKey:['stage-targets',session.user.id],queryFn:()=>request<ApiResponse<'/api/admin/inference/stage-operations/targets'>>(root+'/targets'),enabled:session.user.role==='admin'})
}

function UnavailableRestart({service,reason}:{service:string;reason:string}){
  const [open,setOpen]=useState(false)
  return <Popover content={reason} placement="topRight" trigger={['hover','focus']} open={open} onOpenChange={setOpen}>
    <Button size="small" autoInsertSpace={false} aria-label={'重启 '+service} aria-disabled="true" onClick={()=>setOpen(true)}>重启</Button>
  </Popover>
}

function OperationItem({op,session}:{op:Operation;session:Session}){
  const client=useQueryClient()
  const status=useQuery({queryKey:['stage-operation',session.user.id,op.id],
    queryFn:()=>request<Operation>(root+'/'+op.id),
    enabled:follow(op),refetchInterval:q=>follow(q.state.data??op)?5000:false})
  const result=follow(op)?status.data??op:op
  const [recovery,setRecovery]=useState<Recovery|null>(null)
  const [recovering,setRecovering]=useState(false)
  const [recoveryError,setRecoveryError]=useState('')
  const recoveryGuard=useRef(false)
  async function resolve(){
    if(!recovery||recoveryGuard.current)return
    recoveryGuard.current=true
    setRecovering(true)
    setRecoveryError('')
    try{
      const updated=await request<Operation>(root+'/'+op.id+'/resolve',session.csrf,recovery,'POST')
      client.setQueryData(['stage-operation',session.user.id,op.id],updated)
      setRecovery(null)
    }catch(e){setRecoveryError(e instanceof Error?e.message:'人工解除失败')}
    finally{recoveryGuard.current=false;setRecovering(false);void client.invalidateQueries({queryKey:['stage-operations',session.user.id]});void client.invalidateQueries({queryKey:['service-maintenance',session.user.id]})}
  }
  return <article>
    <div className="title"><b>{result.service==='release'?'整实例版本发布':result.service} · <code>{result.replica}</code></b><Tag>{result.service==='asr-api'&&result.state==='service_routable'?'Worker 通信就绪':labels[result.state]}</Tag></div>
    <small>操作者 #{result.actor_id} · {formatTime(result.created_at)}</small>
    {result.code&&<p><code>{result.code}</code></p>}
    {status.isError&&<Notice>状态暂时无法读取，不代表操作结束。</Notice>}
    {result.state==='unknown'&&<Notice>请检查实际容器和 Native 状态，不要盲目重复重启。</Notice>}
    {follow(result)&&<Button onClick={()=>{void status.refetch();void client.invalidateQueries({queryKey:['stage-operations',session.user.id]})}}>刷新任务状态</Button>}
    {recoverable(result)&&<Button danger onClick={()=>{setRecoveryError('');setRecovery({confirm:true,expected_updated_at:result.updated_at,reason:'agent_stopped_and_host_verified'})}}>人工核查解除</Button>}
    <Dialog open={!!recovery} danger title="确认人工解除运维任务" okText="确认人工解除" confirmLoading={recovering} closable={!recovering} keyboard={!recovering} cancelButtonProps={{disabled:recovering}} onCancel={()=>{if(!recovering)setRecovery(null)}} onOk={()=>{void resolve()}}>
      <Alert type="warning" message="仅在停止 Control Agent 并确认宿主机上没有残留重启或发布命令、实际容器及推理状态均已人工核查后使用。此操作不重发命令，不验证模型，不自动恢复接入。"/>
      {recoveryError&&<Alert type="error" message={recoveryError}/>}
    </Dialog>
  </article>
}

export default function StageOperations({monitor,session}:{monitor:Monitor;session:Session}){
  const client=useQueryClient()
  const key=['stage-operations',session.user.id]
  const history=useQuery({queryKey:key,queryFn:()=>request<History>(root),refetchInterval:5000})
  const [draft,setDraft]=useState<Body|null>(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const guard=useRef(false)
  const rows=(history.data??[]).filter(op=>op.monitor_id===monitor.id)
  const maintenance=useMaintenance(session)
  const instances=useInstanceMaintenance(session)
  const serviceDrained=!maintenance.isError&&maintenance.data?.find(r=>r.service===monitor.service)?.state==='gateway_drained'
  const instanceDrained=!instances.isError&&instances.data?.find(r=>r.monitor_id===monitor.id)?.state==='gateway_drained'
  const serviceState=maintenance.isError?undefined:maintenance.data?.find(r=>r.service===monitor.service)
  const instanceState=instances.isError?undefined:instances.data?.find(r=>r.monitor_id===monitor.id)
  const drainReason=(serviceOnly:boolean)=>{
    if(serviceState?.state==='draining')return '会话排空中 · 剩余 '+serviceState.active_sessions+' 路'
    if(!serviceOnly&&instanceState?.state==='draining')return '实例排空中 · 剩余 '+instanceState.active_sessions+' 路（未归属 '+instanceState.unknown_sessions+'）'
    if(!serviceState||(!serviceOnly&&instances.isError))return '维护状态未知'
    return serviceOnly?'未进入整服务维护':'未进入维护'
  }
  const drained=serviceDrained||instanceDrained
  const blocked=!drained||history.isPending||history.isError||rows.some(op=>follow(op)||op.state==='restart_returned')
  const snap=monitor.snapshot
  const fresh=monitor.status==='ok'&&snap?.docker_status==='ok'&&Date.now()-Date.parse(snap.sampled_at)<=120000
  const inventory=snap?[...snap.stages,...sampledWorkers(snap)]:[]
  const candidates=fresh&&snap?inventory.flatMap(stage=>{
    const replica=stage.replicas[0]
    if(!supported(stage.service)||stage.replicas.length!==1||!replica||replica.state!=='running'||!replica.started_at||(stage.service==='asr-api'&&replica.health!=='healthy'))return []
    return [{service:stage.service,replica:replica.id,started_at:replica.started_at}]
  }):[]
  function select(target:typeof candidates[number]){
    setError('')
    setDraft({id:crypto.randomUUID().replaceAll('-',''),monitor_id:monitor.id,...target,confirm:true})
  }
  async function submit(){
    if(!draft||guard.current||!drained||(draft.service==='asr-api'&&!serviceDrained))return
    guard.current=true
    setBusy(true)
    setError('')
    try{
      await request<Operation>(root,session.csrf,draft,'POST')
      setDraft(null)
    }catch(e){
      setError((e instanceof Error?e.message+' ':'')+'请先查询操作记录；再次确认只会使用同一个操作 ID。')
    }finally{
      guard.current=false
      setBusy(false)
      void client.invalidateQueries({queryKey:key})
      void client.invalidateQueries({queryKey:['inference-runtime',session.user.id]})
    }
  }
  return <><section className="panel" aria-label="Stage 远程运维">
    <h2>Stage 远程运维</h2>
    {history.isPending?<Spin/>:history.isError?<Alert type="error" message="无法读取运维记录" action={<Button onClick={()=>history.refetch()}>重试</Button>}/>:<>
      <Notice>{drained?'网关已排空。请确认不存在直连或 Native 在途请求，再提交维护操作。':drainReason(false)+'。暂停新连接后，已有网关会话自然结束，不强制断开。'}</Notice>
      {inventory.length>0&&<Table flat size="small" className="inferenceOperationTable" aria-label="Stage 独立运维"
        dataSource={inventory} rowKey="service" pagination={false} scroll={undefined} columns={[
          {title:'Stage',rowScope:'row',render:(_,stage)=><b>{apiWorkerLabel(stage.service)??(stage.service==='judge'?'Response Judge':stage.service==='head'?'Head':stage.service)}</b>},
          {title:'操作',align:'right',render:(_,stage)=>{
            const target=candidates.find(entry=>entry.service===stage.service)
            const serviceOnly=stage.service==='asr-api'
            const reason=!supported(stage.service)?'不支持远程重启':!fresh?'运行状态未知':
              !target?'目标副本不符合条件':!drained||(serviceOnly&&!serviceDrained)?drainReason(serviceOnly):
              blocked?'存在未结束的任务':busy?'正在提交重启':undefined
            return <div className="tools"><CapacitySettings session={session} mid={monitor.id} service={stage.service} fresh={!!fresh} label={apiWorkerLabel(stage.service)??(stage.service==='judge'?'Response Judge':stage.service==='head'?'Head':stage.service)}/>{reason||!target?<UnavailableRestart service={stage.service} reason={reason??'目标副本不符合条件'}/>:<Button danger size="small" autoInsertSpace={false} aria-label={'重启 '+stage.service} onClick={()=>select(target)}>重启</Button>}</div>
          }},
        ]}/>}
      {!candidates.length&&<Notice>当前没有符合重启条件的单副本 Stage。</Notice>}
    </>}
    </section>
    <section className="panel" aria-label="Stage 操作记录"><div className="title"><h2>操作记录</h2><Button type="link" loading={history.isFetching} onClick={()=>history.refetch()}>刷新操作记录</Button></div>
      {history.isPending?<Spin/>:history.isError?<Alert type="error" message="无法读取运维记录"/>:rows.length?rows.map(op=><OperationItem key={op.id} op={op} session={session}/>):<Empty description="暂无运维操作"/>}
    </section>
    <Dialog open={!!draft} danger title="确认重启 Stage" okText="确认重启" confirmLoading={busy} okButtonProps={{disabled:!drained||(draft?.service==='asr-api'&&!serviceDrained)}} closable={!busy} keyboard={!busy}
      cancelButtonProps={{disabled:busy}} onCancel={()=>{if(!busy)setDraft(null)}} onOk={()=>{void submit()}}>
      {draft&&<><dl><dt>实例</dt><dd>{monitor.id}</dd><dt>Stage</dt><dd>{draft.service}</dd><dt>容器</dt><dd><code>{draft.replica}</code></dd></dl>
      <Alert type="warning" message="请确认已经断开活动会话，并且没有其他维护操作。重启仅限目标容器，模型重新注册可能需要数分钟。"/>
      {error&&<Alert type="error" message={error}/>}</>}
    </Dialog>
  </>
}

