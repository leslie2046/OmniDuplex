import {useEffect,useMemo,useRef,useState} from 'react'
import {useQueries,useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Dialog,Empty,Notice,Pagination,Popover,Spin,Table,Tag} from './ui'
import {ApiError,formatTime,request,type Session} from './client'
import type {ApiBody,ApiResponse} from './api-contract'
import {useMaintenance} from './service-maintenance'
import {useInstanceMaintenance} from './instance-maintenance'
import type {Monitor} from './inference-runtime'
import {apiWorkerLabel,sampledWorkers} from './inference-workers'
import {CapacitySettings} from './inference-capacity'

const root='/api/admin/inference/stage-operations' as const
type Body=ApiBody<typeof root,'post'>
type Operation=ApiResponse<typeof root,'post',202>
type HistoryPage=ApiResponse<'/api/admin/inference/stage-operations/page'>
type ActiveView=ApiResponse<'/api/admin/inference/stage-operations/active'>
const labels:Record<Operation['state'],string>={submitting:'正在提交',running:'重启或等待注册',rejected:'已拒绝',unknown:'结果不确定',restart_returned:'容器已重启（未验证）',service_routable:'Stage 已恢复可路由',manually_resolved:'人工核查解除（未验证推理）'}
const active=(op:Operation)=>op.state==='submitting'||op.state==='running'
const follow=(op:Operation)=>active(op)||op.state==='unknown'
type Recovery=ApiBody<'/api/admin/inference/stage-operations/{operation_id}/resolve','post'>
const recoverable=(op:Operation)=> (follow(op)||op.state==='restart_returned')&&Date.now()-Date.parse(op.updated_at)>=(op.service==='release'?40:25)*60000
const supported=(name:string):name is Body['service']=>['asr','judge','llm','talker','code2wav','asr-api','llm-api','tts-api'].includes(name)
const apiWorker=(service:string)=>service.endsWith('-api')
const unresolved=(op:Operation)=>follow(op)||op.state==='restart_returned'
const unsafe=(op:Operation)=>op.service==='release'||op.state==='unknown'||op.state==='restart_returned'
// Only documented Console preflight responses prove a fresh request was not
// admitted. A generic HTTP error can originate in an intermediary.
const explicitPreflight=new Set(['invalid_generation','idempotency_conflict','rolling_in_progress','control_not_configured','control_upgrade_required','maintenance_required','maintenance_draining','probe_in_progress','rolling_peer_required','maintenance_operation_unresolved','operation_in_progress','stale_target','admin_required','csrf'])
const definitiveRefusal=(error:unknown)=>error instanceof ApiError&&[403,409,422].includes(error.status)&&!!error.detail&&explicitPreflight.has(error.detail)

const operationKey=(user:number,id:string)=>['stage-operation',user,id]
const activeKey=(user:number,mid:string)=>['stage-operations',user,'active',mid]
const pageKey=(user:number,mid:string,page:number)=>['stage-operations',user,'page',mid,page]
const params=(mid:string,page?:number)=>'?'+new URLSearchParams({monitor_id:mid,...page===undefined?{}:{page:String(page)}})
type Intent={body:Body;phase:'sending'|'uncertain'|'observed'}
type Intents=Record<string,Intent>
const intentKey=(user:number,mid:string)=>['stage-operation-intents',user,mid]
const storageKey=(user:number,mid:string)=>'od:stage-operation-intents:'+user+':'+mid
const matchesIntent=(op:Operation,body:Body,user:number)=>op.id===body.id&&op.monitor_id===body.monitor_id&&op.service===body.service&&op.replica===body.replica&&op.actor_id===user&&Date.parse(op.started_at)===Date.parse(body.started_at)
// Keep only the opaque request ID and already-observed target identity across a reload.
// A missing/failed status read is never proof that a submitted operation did not execute.
function readIntents(user:number,mid:string):Intents{
  try{
    const raw=JSON.parse(sessionStorage.getItem(storageKey(user,mid))??'{}')
    return Object.fromEntries(Object.entries(raw).flatMap(([id,value])=>{
      const b=(value as Intent|null)?.body
      if(!b||b.id!==id||!/^[0-9a-f]{32}$/.test(id)||b.monitor_id!==mid||!supported(b.service)||
        !/^[0-9a-f]{12}$/.test(b.replica)||typeof b.started_at!=='string'||b.confirm!==true)return []
      return [[id,{body:b,phase:'uncertain'} satisfies Intent]]
    }))
  }catch{return {}}
}
function saveIntents(user:number,mid:string,value:Intents){
  try{
    if(Object.keys(value).length)sessionStorage.setItem(storageKey(user,mid),JSON.stringify(value))
    else sessionStorage.removeItem(storageKey(user,mid))
  }catch{/* Query cache still protects the current browser tab. */}
}
const localOptions=(user:number,mid:string)=>({queryKey:intentKey(user,mid),queryFn:()=>readIntents(user,mid),initialData:()=>readIntents(user,mid),enabled:false,staleTime:Infinity,gcTime:Infinity})
const activeOptions=(user:number,mid:string)=>({queryKey:activeKey(user,mid),queryFn:()=>request<ActiveView>(root+'/active'+params(mid)),refetchInterval:5000})
function latest(a:Operation|undefined,b:Operation|undefined){
  if(!a)return b
  if(!b)return a
  if(a.id!==b.id||a.monitor_id!==b.monitor_id||a.service!==b.service||a.replica!==b.replica)return a
  // The API never reopens terminal rows; prefer a confirmed terminal row to a stale poll.
  if(!unresolved(a))return a
  if(!unresolved(b))return b
  const difference=Date.parse(b.updated_at)-Date.parse(a.updated_at)
  return difference>0?b:difference<0?a:unsafe(a)&&!unsafe(b)?a:b
}

export function useStageTargets(session:Session,enabled=true){
  return useQuery({queryKey:['stage-targets',session.user.id],queryFn:()=>request<ApiResponse<'/api/admin/inference/stage-operations/targets'>>(root+'/targets'),enabled:enabled&&session.user.role==='admin'})
}

// The maintenance controls live outside the operations table. Subscribe to the same
// independent active/intents queries (all configured monitors for service recovery).
export function useStageOperationGuards(session:Session,monitorIds:string[],enabled:boolean){
  const controls=useStageTargets(session,enabled)
  const client=useQueryClient(),user=session.user.id
  const ids=enabled?(controls.data??[]).filter(id=>monitorIds.includes(id)):[]
  const activeQueries=useQueries({queries:ids.map(id=>activeOptions(session.user.id,id))})
  const localQueries=useQueries({queries:ids.map(id=>localOptions(session.user.id,id))})
  // An operator may switch instances during parallel maintenance. Reconcile
  // every current service's unresolved IDs, not only the selected table.
  const watched=new Set<string>()
  for(let i=0;i<ids.length;i++){
    for(const row of activeQueries[i].data?.items??[])if(follow(row))watched.add(row.id)
    for(const id of Object.keys(localQueries[i].data??{}))watched.add(id)
  }
  const observations=useQueries({queries:Array.from(watched,id=>({queryKey:operationKey(user,id),
    queryFn:()=>request<Operation>(root+'/'+id),refetchInterval:5000}))})
  const settled=observations.flatMap(q=>q.data&&!unresolved(q.data)?[q.data]:[])
  const confirmations=settled.map(op=>op.id).join(',')
  useEffect(()=>{
    if(!confirmations)return
    for(const op of settled){
      const key=intentKey(user,op.monitor_id)
      const stored=client.getQueryData<Intents>(key)
      const intent=stored?.[op.id]
      if(intent&&matchesIntent(op,intent.body,user)){
        const next=Object.fromEntries(Object.entries(stored!).filter(([id])=>id!==op.id))
        client.setQueryData(key,next)
        saveIntents(user,op.monitor_id,next)
      }
    }
    void client.invalidateQueries({queryKey:['stage-operations',user]})
    void client.invalidateQueries({queryKey:['inference-runtime',user]})
    void client.invalidateQueries({queryKey:['inference-capacity',user]})
  },[confirmations])
  const waiting=enabled&&(controls.isPending||controls.isError)
  const guarded=(i:number)=>activeQueries[i].isPending||activeQueries[i].isError||
    activeQueries[i].data?.blocked!==false||!!activeQueries[i].data?.items.length||
    !!Object.keys(localQueries[i].data??{}).length
  // Existing recovery admission excludes unresolved tasks across the affected service.
  const recoveryGuarded=waiting||ids.some((_,i)=>guarded(i))
  return {service:recoveryGuarded,instance:(_mid:string)=>recoveryGuarded}
}

function UnavailableRestart({service,reason}:{service:string;reason:string}){
  const [open,setOpen]=useState(false)
  return <Popover content={reason} placement="topRight" trigger={['hover','focus']} open={open} onOpenChange={setOpen}>
    <Button size="small" autoInsertSpace={false} aria-label={'重启 '+service} aria-disabled="true" onClick={()=>setOpen(true)}>重启</Button>
  </Popover>
}

function OperationItem({op,session,recoveryBlocked=false}:{op:Operation;session:Session;recoveryBlocked?:boolean}){
  const client=useQueryClient()
  const status=useQuery({queryKey:operationKey(session.user.id,op.id),
    queryFn:()=>request<Operation>(root+'/'+op.id),
    enabled:follow(op),refetchInterval:q=>follow(q.state.data??op)?5000:false})
  const result=latest(op,status.data)??op
  const [recovery,setRecovery]=useState<Recovery|null>(null)
  const [recovering,setRecovering]=useState(false)
  const [recoveryError,setRecoveryError]=useState('')
  const recoveryGuard=useRef(false)
  async function resolve(){
    if(!recovery||recoveryGuard.current||recoveryBlocked)return
    recoveryGuard.current=true
    setRecovering(true)
    setRecoveryError('')
    try{
      const updated=await request<Operation>(root+'/'+op.id+'/resolve',session.csrf,recovery,'POST')
      client.setQueryData(operationKey(session.user.id,op.id),updated)
      setRecovery(null)
    }catch(e){setRecoveryError(e instanceof Error?e.message:'人工解除失败')}
    finally{recoveryGuard.current=false;setRecovering(false);void client.invalidateQueries({queryKey:['stage-operations',session.user.id]});void client.invalidateQueries({queryKey:['service-maintenance',session.user.id]})}
  }
  return <article>
    <div className="title"><b>{result.service==='release'?'整实例版本发布':result.service} · <code>{result.replica}</code></b><Tag>{apiWorker(result.service)&&result.state==='service_routable'?'Worker 通信就绪':labels[result.state]}</Tag></div>
    <small>操作者 #{result.actor_id} · {formatTime(result.created_at)}</small>
    {result.code&&<p><code>{result.code}</code></p>}
    {status.isError&&<Notice>状态暂时无法读取，不代表操作结束。</Notice>}
    {result.state==='unknown'&&<Notice>请检查实际容器和 Native 状态，不要盲目重复重启。</Notice>}
    {follow(result)&&<Button onClick={()=>{void status.refetch();void client.invalidateQueries({queryKey:['stage-operations',session.user.id]})}}>刷新任务状态</Button>}
    {recoverable(result)&&recoveryBlocked&&<Notice>同一实例仍有其他任务运行，暂不能人工解除。</Notice>}
    {recoverable(result)&&<Button danger disabled={recoveryBlocked} onClick={()=>{setRecoveryError('');setRecovery({confirm:true,expected_updated_at:result.updated_at,reason:'agent_stopped_and_host_verified'})}}>人工核查解除</Button>}
    <Dialog open={!!recovery} danger title="确认人工解除运维任务" okText="确认人工解除" confirmLoading={recovering} okButtonProps={{disabled:recoveryBlocked}} closable={!recovering} keyboard={!recovering} cancelButtonProps={{disabled:recovering}} onCancel={()=>{if(!recovering)setRecovery(null)}} onOk={()=>{void resolve()}}>
      <Alert type="warning" message="仅在停止 Control Agent 并确认宿主机上没有残留重启或发布命令、实际容器及推理状态均已人工核查后使用。此操作不重发命令，不验证模型，不自动恢复接入。"/>
      {recoveryError&&<Alert type="error" message={recoveryError}/>}
    </Dialog>
  </article>
}

export default function StageOperations({monitor,session}:{monitor:Monitor;session:Session}){
  const client=useQueryClient(),user=session.user.id,mid=monitor.id
  const key=['stage-operations',user]
  const [page,setPage]=useState(1)
  const history=useQuery({queryKey:pageKey(user,mid,page),queryFn:()=>request<HistoryPage>(root+'/page'+params(mid,page)),refetchInterval:5000})
  const activeQuery=useQuery(activeOptions(user,mid))
  const locals=useQuery(localOptions(user,mid))
  const intents=locals.data??{}
  const [draft,setDraft]=useState<Body|null>(null)
  const [error,setError]=useState('')
  const [retryDraft,setRetryDraft]=useState(false)
  const localKey=intentKey(user,mid)
  const updateIntents=(change:(old:Intents)=>Intents)=>{
    client.setQueryData<Intents>(localKey,old=>{
      const next=change(old??{})
      saveIntents(user,mid,next)
      return next
    })
  }
  const guard=useRef(new Set<string>())
  const activeRows=activeQuery.data?.items??[]
  const pageRows=history.data?.items??[]
  // Query every unresolved ID independently of pagination. Reads advance the durable
  // operation observation; pagination must not turn the control/maintenance gate off.
  const watchedIds=useMemo(()=>Array.from(new Set([...activeRows.filter(follow).map(op=>op.id),...Object.keys(intents),...pageRows.filter(follow).map(op=>op.id)])),[activeRows,intents,pageRows])
  const observations=useQueries({queries:watchedIds.map(id=>({queryKey:operationKey(user,id),
    queryFn:()=>request<Operation>(root+'/'+id),refetchInterval:5000}))})
  const byId=new Map<string,Operation>()
  const accept=(op:Operation)=>op.monitor_id===mid&&(!intents[op.id]||matchesIntent(op,intents[op.id].body,user))
  for(const op of [...activeRows,...pageRows])if(accept(op))byId.set(op.id,latest(byId.get(op.id),op)!)
  for(const query of observations){
    const op=query.data
    if(op&&accept(op))byId.set(op.id,latest(byId.get(op.id),op)!)
  }
  const controls=Array.from(new Set([...activeRows.map(op=>op.id),...Object.keys(intents)]))
    .map(id=>byId.get(id)).filter((op):op is Operation=>!!op&&unresolved(op))
  const unknownIntents=Object.values(intents).filter(intent=>!byId.has(intent.body.id)&&intent.phase!=='sending')
  const localInFlight=Object.values(intents).filter(intent=>!byId.has(intent.body.id)&&intent.phase==='sending')
  const terminalLocalIds=Object.keys(intents).filter(id=>{const op=byId.get(id);return !!op&&!unresolved(op)})
  const terminalKey=terminalLocalIds.join(',')
  const settledActiveKey=activeRows.filter(op=>{const observed=byId.get(op.id);return observed&&!unresolved(observed)}).map(op=>op.id).join(',')
  // An individual observation may settle a task from another browser; update
  // both the active guard and history page even if we did not submit it.
  useEffect(()=>{
    if(!settledActiveKey)return
    void client.invalidateQueries({queryKey:key})
    void client.invalidateQueries({queryKey:['inference-runtime',user]})
    void client.invalidateQueries({queryKey:['inference-capacity',user,mid]})
  },[settledActiveKey])
  // Only release a locally submitted guard when an authoritative terminal row has
  // been observed, not when the active endpoint happens to omit an ID.
  useEffect(()=>{
    if(!terminalKey)return
    updateIntents(old=>Object.fromEntries(Object.entries(old).filter(([id])=>!terminalLocalIds.includes(id))))
    void client.invalidateQueries({queryKey:key})
    void client.invalidateQueries({queryKey:['inference-runtime',user]})
    void client.invalidateQueries({queryKey:['inference-capacity',user,mid]})
  },[terminalKey])
  useEffect(()=>{
    if(history.data&&history.data.page!==page)setPage(history.data.page)
  },[history.data?.page,page])
  const pageIds=new Set(pageRows.map(op=>op.id))
  const offPage=controls.filter(op=>!pageIds.has(op.id))
  const recoveryBlocked=(id:string)=>controls.some(op=>op.id!==id&&active(op))||localInFlight.some(intent=>intent.body.id!==id)
  const maintenance=useMaintenance(session)
  const instances=useInstanceMaintenance(session)
  const serviceDrained=!maintenance.isError&&maintenance.data?.find(r=>r.service===monitor.service)?.state==='gateway_drained'
  const instanceDrained=!instances.isError&&instances.data?.find(r=>r.monitor_id===mid)?.state==='gateway_drained'
  const serviceState=maintenance.isError?undefined:maintenance.data?.find(r=>r.service===monitor.service)
  const instanceState=instances.isError?undefined:instances.data?.find(r=>r.monitor_id===mid)
  const drainReason=()=>{
    if(serviceState?.state==='draining')return '会话排空中 · 剩余 '+serviceState.active_sessions+' 路'
    if(instanceState?.state==='draining')return '实例排空中 · 剩余 '+instanceState.active_sessions+' 路（未归属 '+instanceState.unknown_sessions+'）'
    if(!serviceState||instances.isError)return '维护状态未知'
    return '未进入维护'
  }
  const drained=serviceDrained||instanceDrained
  const unavailable=activeQuery.isPending||activeQuery.isError||!activeQuery.data
  const globallyBlocked=unavailable||activeQuery.data?.blocked===true||controls.some(unsafe)||unknownIntents.length>0
  const anyOperation=controls.length>0||Object.keys(intents).length>0
  const snap=monitor.snapshot
  const fresh=monitor.status==='ok'&&snap?.docker_status==='ok'&&Date.now()-Date.parse(snap.sampled_at)<=120000
  const inventory=snap?[...snap.stages,...sampledWorkers(snap)]:[]
  const candidates=fresh&&snap?inventory.flatMap(stage=>{
    const replica=stage.replicas[0]
    if(!supported(stage.service)||stage.replicas.length!==1||!replica||replica.state!=='running'||!replica.started_at||(apiWorker(stage.service)&&replica.health!=='healthy'))return []
    // Workers are actual separate CPU containers; never infer Worker eligibility from the Head's local native forwarding Stage.
    if(apiWorker(stage.service)&&monitor.profile!=='cascade_judge_9b')return []
    return [{service:stage.service,replica:replica.id,started_at:replica.started_at}]
  }):[]
  const stageGuard=(service:string)=>controls.find(op=>op.service===service)
  const intentGuard=(service:string)=>Object.values(intents).find(intent=>intent.body.service===service&&!terminalLocalIds.includes(intent.body.id))
  function select(target:typeof candidates[number]){
    if(globallyBlocked||stageGuard(target.service)||intentGuard(target.service))return
    setError('')
    setRetryDraft(false)
    setDraft({id:crypto.randomUUID().replaceAll('-',''),monitor_id:mid,...target,confirm:true})
  }
  function repeat(intent:Intent){
    if(intent.phase==='sending'||byId.has(intent.body.id))return
    setError('')
    setRetryDraft(true)
    setDraft(intent.body)
  }
  async function submit(){
    if(!draft||guard.current.has(draft.service)||!drained)return
    const body=draft
    const already=Object.values(client.getQueryData<Intents>(localKey)??{}).find(i=>i.body.service===body.service)
    if(retryDraft ? already?.body.id!==body.id : globallyBlocked||stageGuard(body.service)||already)return
    guard.current.add(body.service)
    updateIntents(old=>({...old,[body.id]:{body,phase:'sending'}}))
    setDraft(null)
    setError('')
    setPage(1)
    try{
      const op=await request<Operation>(root,session.csrf,body,'POST')
      if(!matchesIntent(op,body,user))throw Error('任务身份未确认')
      client.setQueryData(operationKey(user,body.id),op)
      updateIntents(old=>old[body.id]?({...old,[body.id]:{body,phase:'observed'}}):old)
    }catch(e){
      if(!retryDraft&&definitiveRefusal(e)){
        // Explicit control-plane precondition rejection, not an Agent/transport timeout.
        updateIntents(old=>Object.fromEntries(Object.entries(old).filter(([id])=>id!==body.id)))
        setError(e instanceof Error?e.message:'重启前置条件未满足')
      }else{
        updateIntents(old=>({...old,[body.id]:{body,phase:'uncertain'}}))
        setError('提交结果未确认，请先刷新任务状态。仅可使用同一操作 ID 再次确认。')
      }
    }finally{
      guard.current.delete(body.service)
      void client.invalidateQueries({queryKey:key})
      void client.invalidateQueries({queryKey:operationKey(user,body.id)})
      void client.invalidateQueries({queryKey:['inference-runtime',user]})
      void client.invalidateQueries({queryKey:['inference-capacity',user,mid]})
    }
  }
  function refreshRecords(){
    void history.refetch();void activeQuery.refetch()
    for(const query of observations)void query.refetch()
  }
  return <><section className="panel" aria-label="Stage 远程运维">
    <h2>Stage 远程运维</h2>
    <Notice>{drained?'网关已排空。请确认不存在直连或 Native 在途请求，再提交维护操作。':drainReason()+'。暂停新连接后，已有网关会话自然结束，不强制断开。'}</Notice>
    {activeQuery.isPending?<Spin/>:activeQuery.isError?<Alert type="error" message="无法读取未结束的运维任务" action={<Button onClick={()=>activeQuery.refetch()}>重试</Button>}/>:null}
    {anyOperation&&<Notice>未结束的运维任务期间，暂不能修改容量配置或恢复接入。</Notice>}
    {error&&!draft&&<Alert type="error" message={error}/>}
    {unknownIntents.length>0&&<Notice>存在提交结果未确认的任务；确认真实状态前不能开始新任务或恢复接入。</Notice>}
    {inventory.length>0&&<Table flat size="small" className="inferenceOperationTable" aria-label="Stage 独立运维"
      dataSource={inventory} rowKey="service" pagination={false} scroll={undefined} columns={[
        {title:'Stage',rowScope:'row',render:(_,stage)=><b>{apiWorkerLabel(stage.service)??(stage.service==='judge'?'Response Judge':stage.service==='head'?'Head':stage.service)}</b>},
        {title:'操作',align:'right',render:(_,stage)=>{
          const target=candidates.find(entry=>entry.service===stage.service)
          const op=stageGuard(stage.service)
          const intent=intentGuard(stage.service)
          const status=op?(active(op)?'重启中':'结果不确定'):intent?(intent.phase==='sending'?'重启中':'结果不确定'):null
          const reason=stage.service==='head'?'Head 重启须协调停止并启动整条 Pipeline':!supported(stage.service)?'不支持远程重启':!fresh?'运行状态未知':
            !target?'目标副本不符合条件':!drained?drainReason():
            unavailable?'未结束的运维任务状态未知':globallyBlocked?'存在结果不确定或排他的运维任务':undefined
          return <div className="tools"><CapacitySettings session={session} mid={mid} service={stage.service} fresh={!!fresh&&!anyOperation&&!globallyBlocked} label={apiWorkerLabel(stage.service)??(stage.service==='judge'?'Response Judge':stage.service==='head'?'Head':stage.service)}/>{status?
            <Button size="small" autoInsertSpace={false} disabled aria-label={status+' '+stage.service}>{status}</Button>:
            reason||!target?<UnavailableRestart service={stage.service} reason={reason??'目标副本不符合条件'}/>:<Button danger size="small" autoInsertSpace={false} aria-label={'重启 '+stage.service} onClick={()=>select(target)}>重启</Button>}</div>
        }},
      ]}/>}
    {!candidates.length&&<Notice>当前没有符合重启条件的单副本 Stage。</Notice>}
    </section>
    <section className="panel" aria-label="Stage 操作记录"><div className="title"><h2>操作记录</h2><Button type="link" loading={history.isFetching||activeQuery.isFetching} onClick={refreshRecords}>刷新操作记录</Button></div>
      <div className="title"><small aria-live="polite">进行中 {controls.filter(active).length+localInFlight.length} 项 · 结果不确定 {controls.filter(op=>!active(op)).length+unknownIntents.length} 项</small></div>
      {(offPage.length>0||unknownIntents.length>0||localInFlight.length>0)&&<section aria-label="页外未结束任务"><h3>未结束任务</h3>{offPage.map(op=><OperationItem key={op.id} op={op} session={session} recoveryBlocked={recoveryBlocked(op.id)}/>)}
        {unknownIntents.map(intent=><article key={intent.body.id}><div className="title"><b>{intent.body.service} · <code>{intent.body.replica}</code></b><Tag>结果不确定</Tag></div><Notice>提交未确认，未收到服务端任务状态。</Notice><div className="tools"><Button onClick={refreshRecords}>刷新任务状态</Button><Button danger onClick={()=>repeat(intent)}>再次确认（同一操作 ID）</Button></div></article>)}
        {localInFlight.map(intent=><article key={intent.body.id}><div className="title"><b>{intent.body.service} · <code>{intent.body.replica}</code></b><Tag>正在提交</Tag></div></article>)}
      </section>}
      {history.isPending?<Spin/>:history.isError?<Alert type="error" message="无法读取运维记录" action={<Button onClick={()=>history.refetch()}>重试</Button>}/>:<>
        {pageRows.length?pageRows.map(op=><OperationItem key={op.id} op={byId.get(op.id)??op} session={session} recoveryBlocked={recoveryBlocked(op.id)}/>):<Empty description="暂无运维操作"/>}
        {history.data&&<div className="title inferenceOperationPagination"><small aria-live="polite">共 {history.data.total} 条 · 第 {history.data.page} / {Math.max(1,Math.ceil(history.data.total/history.data.page_size))} 页</small><Pagination current={history.data.page} pageSize={10} total={history.data.total} showSizeChanger={false} responsive showLessItems onChange={setPage}/></div>}
      </>}
    </section>
    <Dialog open={!!draft} danger title="确认重启 Stage" okText="确认重启" okButtonProps={{disabled:!drained||(!retryDraft&&globallyBlocked)}}
      onCancel={()=>setDraft(null)} onOk={()=>{void submit()}}>
      {draft&&<><dl><dt>实例</dt><dd>{mid}</dd><dt>Stage</dt><dd>{draft.service}</dd><dt>容器</dt><dd><code>{draft.replica}</code></dd></dl>
      <Alert type="warning" message="请确认已经断开活动会话。重启仅限目标容器；其他独立 Stage 可以并行重启，Head 或整条 Pipeline 运维必须排他。Native Stage 重新注册可能需要数分钟，API Worker 须验证通信。"/>
      {retryDraft&&<Notice>仅重新确认同一操作 ID，不创建新任务。</Notice>}</>}
    </Dialog>
  </>
}
