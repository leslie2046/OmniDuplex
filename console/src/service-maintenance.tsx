import {useRef,useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Dialog,Notice,Spin,Tag} from './ui'
import {request,formatTime,type Session} from './client'
import type {ApiResponse,ApiBody} from './api-contract'

const root='/api/admin/inference/maintenance' as const
type Inventory=ApiResponse<typeof root>
type State=Inventory[number]
type Edit=ApiBody<'/api/admin/inference/maintenance/{service}','patch'>
const labels:Record<State['state'],string>={accepting:'正常接入',draining:'会话排空中',gateway_drained:'网关已排空'}
export function useMaintenance(session:Session){
  return useQuery({queryKey:['service-maintenance',session.user.id],queryFn:()=>request<Inventory>(root),
    enabled:session.user.role==='admin',refetchInterval:5000})
}
export default function ServiceMaintenance({session,service,restartBlocked=false}:{session:Session;service:string;restartBlocked?:boolean}){
  const query=useMaintenance(session)
  const client=useQueryClient()
  const row=query.data?.find(r=>r.service===service)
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
      await request<State>(root+'/'+service,session.csrf,draft,'PATCH')
      setDraft(null)
    }catch(e){setError(e instanceof Error?e.message:'维护状态修改失败')}
    finally{
      guard.current=false
      setBusy(false)
      void client.invalidateQueries({queryKey:['service-maintenance',session.user.id]})
      void client.invalidateQueries({queryKey:['inference-services',session.user.id]})
    }
  }
  if(service==='minicpm-o')return null
  return <section className="panel" aria-label="服务维护">
    <div className="title"><h2>服务维护</h2>{row&&!query.isError&&<Tag>{labels[row.state]}</Tag>}</div>
    {query.isPending?<Spin/>:query.isError||!row?<Alert type="error" message="无法读取维护状态" action={<Button onClick={()=>{void query.refetch()}}>重试</Button>}/>:<>
      <div className="title inferenceMaintenanceSummary">
        <div><small>有效网关会话</small><strong>{row.active_sessions}</strong></div>
        <Button danger={!row.paused} disabled={busy||!!row.paused&&restartBlocked} onClick={()=>{setError('');setDraft({paused:!row.paused,version:row.version,confirm:true})}}>{row.paused?'恢复服务接入':'进入维护'}</Button>
      </div>
      <Notice>网关排空不代表直连客户端或 Native 请求已结束。</Notice>
      <div className="title"><small>状态更新时间 · {row.updated_at?formatTime(row.updated_at):'尚未修改'}</small>
      <Button type="link" onClick={()=>{void query.refetch()}}>刷新状态</Button></div>
    </>}
    <Dialog open={!!draft} danger title={draft?.paused?'确认进入维护':'确认恢复接入'} okText={draft?.paused?'暂停新连接':'恢复接入'} confirmLoading={busy} okButtonProps={{disabled:!!draft&&!draft.paused&&restartBlocked}}
      closable={!busy} keyboard={!busy} cancelButtonProps={{disabled:busy}} onCancel={()=>{if(!busy)setDraft(null)}} onOk={()=>{void submit()}}>
      <p>{draft?.paused?'暂停整个服务的新 SDK 和 Playground 连接，已有连接不会被强制断开。':'恢复新连接前，请确认所有远程及手动运维均已结束、Native 服务正常。未解决的 Stage 任务会阻止恢复。'}</p>
      {error&&<Alert type="error" message={error}/>}
    </Dialog>
  </section>
}
