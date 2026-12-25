import {useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Dialog,Notice} from './ui'
import {request,type Session} from './client'
import type {ApiResponse,ApiBody} from './api-contract'

const endpoint='/api/admin/inference/capacity/'
type View=ApiResponse<'/api/admin/inference/capacity/{monitor_id}'>
type Row=View['rows'][number]
type Body=ApiBody<'/api/admin/inference/capacity/{monitor_id}','post'>
const unit=(service:string)=>service==='head'?'会话':service.endsWith('-api')?'在途请求':'序列'
const display=(value:number|null|undefined,service:string)=>value==null?'—':<>{value} <small>{unit(service)}</small></>
export function useCapacity(session:Session,mid?:string){
  return useQuery({queryKey:['inference-capacity',session.user.id,mid],enabled:!!mid&&session.user.role==='admin',
    queryFn:()=>request<View>(endpoint+encodeURIComponent(mid!)),retry:false,refetchInterval:30000})
}
export function CapacityValue({service,rows}:{service:string;rows?:Row[]}){
  return <>{display(rows?.find(r=>r.service===service)?.effective,service)}</>
}
export function CapacitySettings({session,mid,service,fresh,label}:{session:Session;mid:string;service:string;fresh:boolean;label:string}){
  const query=useCapacity(session,mid),client=useQueryClient()
  const row=query.isError?undefined:query.data?.rows.find(r=>r.service===service)
  const [draft,setDraft]=useState<{row:Row;revision:number;value:string}|null>(null),[busy,setBusy]=useState(false),[error,setError]=useState('')
  const valid=!!draft&&/^\d+$/.test(draft.value)&&Number(draft.value)>=1&&Number(draft.value)<=draft.row.maximum
  async function save(){
    if(!draft||busy||error||query.isFetching||!valid||!fresh||!row?.editable||query.data?.revision!==draft.revision)return
    setBusy(true);setError('')
    try{
      const body:Body={service:draft.row.service,value:Number(draft.value),revision:draft.revision}
      const updated=await request<View>(endpoint+encodeURIComponent(mid),session.csrf,body,'POST')
      client.setQueryData(['inference-capacity',session.user.id,mid],updated)
      setDraft(null)
    }catch(e){setError(e instanceof Error?e.message:'保存结果未确认，请刷新启动配置后重试');void query.refetch()}
    finally{setBusy(false)}
  }
  return <><Button type="link" size="small" aria-label={'设置 '+label} disabled={!fresh||!row?.editable||!query.data} onClick={()=>{
    if(row&&query.data){setError('');setDraft({row,revision:query.data.revision,value:row.startup==null?'':String(row.startup)})}
  }}>设置</Button>
  <Dialog open={!!draft} title={'设置 · '+label} okText="保存" cancelButtonProps={{style:{display:'none'}}}
    confirmLoading={busy} okButtonProps={{disabled:!!error||query.isFetching||!valid||!fresh||!row?.editable||query.data?.revision!==draft?.revision}} onCancel={()=>{if(!busy)setDraft(null)}} onOk={()=>void save()}>
    {draft&&<><small>实例 {mid}</small><dl><dt>启动配置</dt><dd>{display(draft.row.startup,service)}</dd><dt>当前生效</dt><dd>{display(row?.effective,service)}</dd></dl>
      <label>并发上限（{unit(service)}）<input type="number" min={1} max={draft.row.maximum} step={1} value={draft.value} onChange={e=>setDraft({...draft,value:e.target.value})}/></label>
      <Notice>保存后重启生效。{service.endsWith('-api')?'通过支持的 Worker 运维重启。':service==='head'?'Head 会话上限仍需协调停止并启动整条 Pipeline。':'支持容量协商的全级联实例可在排空后重启对应 Stage；旧版或不支持的实例需协调停止并启动整条 Pipeline。'}</Notice>
      {query.data?.revision!==draft.revision&&<Alert type="warning" message="配置已变更，请关闭后重新打开。"/>}{error&&<Alert type="error" message={error}/>}</>}
  </Dialog></>
}
