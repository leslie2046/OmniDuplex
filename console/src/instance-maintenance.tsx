import {useRef,useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Dialog,Notice,Spin,Tag} from './ui'
import {request,type Session} from './client'
import type {ApiBody,ApiResponse} from './api-contract'
import NativeProbe from './native-probe'
import {useMaintenance} from './service-maintenance'

const root='/api/admin/inference/maintenance/instances' as const
type Inventory=ApiResponse<'/api/admin/inference/maintenance/instances/list'>
type Row=Inventory[number]
type Edit=ApiBody<'/api/admin/inference/maintenance/instances/{monitor_id}','patch'>
const labels:Record<Row['state'],string>={accepting:'实例允许接入',draining:'实例排空中',gateway_drained:'实例网关已排空'}

const healthLabels:Record<Row['route_health'],string>={not_pooled:'固定路由（未启用路由池）',unknown:'健康数据缺失或过期',unavailable:'不可用 · 已摘除',warming:'恢复观察中',healthy:'健康 · 可参与路由'}

export function useInstanceMaintenance(session:Session){
  return useQuery({queryKey:['instance-maintenance',session.user.id],
    queryFn:()=>request<Inventory>(root+'/list'),enabled:session.user.role==='admin',refetchInterval:5000})
}

export default function InstanceMaintenance({monitorId,session,restartBlocked=false}:{monitorId:string;session:Session;restartBlocked?:boolean}){
  const query=useInstanceMaintenance(session)
  const services=useMaintenance(session)
  const client=useQueryClient()
  const row=query.data?.find(r=>r.monitor_id===monitorId)
  const [draft,setDraft]=useState<Edit|null>(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const guard=useRef(false)
  async function submit(){
    if(!draft||guard.current||(!draft.paused&&restartBlocked))return
    guard.current=true
    setBusy(true)
    setError('')
    try{
      const updated=await request<Row>(root+'/'+encodeURIComponent(monitorId),session.csrf,draft,'PATCH')
      client.setQueryData<Inventory>(['instance-maintenance',session.user.id],old=>old?.map(r=>r.monitor_id===monitorId?updated:r))
      setDraft(null)
    }catch(e){setError(e instanceof Error?e.message:'实例维护修改失败')}
    finally{
      guard.current=false
      setBusy(false)
      void client.invalidateQueries({queryKey:['instance-maintenance',session.user.id]})
      void client.invalidateQueries({queryKey:['service-maintenance',session.user.id]})
      void client.invalidateQueries({queryKey:['inference-services',session.user.id]})
    }
  }
  return <section aria-label="实例维护">
    <div className="title"><h3>实例维护</h3>{row&&!query.isError&&<Tag>{row.service_paused&&!row.paused?'服务级暂停':labels[row.state]}</Tag>}</div>
    {query.isPending?<Spin/>:query.isError?<Alert type="error" message="无法读取实例维护状态" action={<Button onClick={()=>{void query.refetch()}}>重试</Button>}/>:!row?
      <Notice>尚未明确绑定专属网关端点。仅支持服务级维护。</Notice>:<>
      <dl><dt>实例有效网关会话</dt><dd>{row.active_sessions}</dd><dt>服务未归属会话</dt><dd>{row.unknown_sessions}</dd><dt>路由健康</dt><dd>{healthLabels[row.route_health]??'健康状态未知'}</dd></dl>
      {row.route_health!=='not_pooled'&&<Notice>路由池仅选择 HTTP 健康检查与 Native Stage 注册就绪均通过的实例。健康不代表实际生成成功；维护暂停仍优先。</Notice>}
      <Notice>只控制绑定端点的新连接。未归属会话必须自然结束，不能据此推断物理 GPU 或 Native 请求已排空。</Notice>
      {row.service_paused&&<Notice>服务级维护仍生效，单独恢复实例不会解除服务级暂停。</Notice>}
      <div className="tools"><Button danger={!row.paused} disabled={busy||!!row.paused&&restartBlocked} onClick={()=>{setError('');setDraft({paused:!row.paused,version:row.version,confirm:true})}}>{row.paused?'恢复实例接入':'进入实例维护'}</Button>
        <Button onClick={()=>{void query.refetch()}}>刷新实例状态</Button></div>
      {<NativeProbe session={session} monitorId={monitorId} drained={row.state==='gateway_drained'||(!services.isError&&services.data?.find(s=>s.service===row.service)?.state==='gateway_drained')}/> }
    </>}
    <Dialog open={!!draft} danger title={draft?.paused?'确认进入实例维护':'确认恢复实例接入'}
      okText={draft?.paused?'暂停实例新连接':'恢复实例接入'} confirmLoading={busy} okButtonProps={{disabled:!!draft&&!draft.paused&&restartBlocked}} closable={!busy} keyboard={!busy}
      cancelButtonProps={{disabled:busy}} onCancel={()=>{if(!busy)setDraft(null)}} onOk={()=>{void submit()}}>
      <p>实例：{monitorId}</p>
      <p>{draft?.paused?'暂停这个实例对应端点的新连接，已有会话不会被强制断开。无可用替代路由时，对应客户端会收到维护错误。':'请确认该端点的实际推理已经恢复、运维任务已结束。服务级暂停仍会阻止接入。'}</p>
      {error&&<Alert type="error" message={error}/>}
    </Dialog>
  </section>
}
