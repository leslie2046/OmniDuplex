import {useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Input,Notice,Select,Spin} from './ui'
import {request,type Session} from './client'
import {appModes} from './app-modes'
import type {Schema} from './api-contract'

export type Policy=Schema['AlertPolicy']
const endpoint='/api/admin/inference/alert-policies'
export function useAlertPolicies(userId:number,enabled:boolean){
  return useQuery({queryKey:['alert-policies',userId],queryFn:()=>request<Policy[]>(endpoint),refetchInterval:30000,enabled})
}
const fields=[
  {key:'gpu_percent',label:'GPU 显存水位（%）',min:1,max:100,value:95},
  {key:'ttfa_ms',label:'TTFA P95（ms）',min:1,max:600000,value:2000},
  {key:'failure_percent',label:'响应失败率（%）',min:1,max:100,value:5},
  {key:'min_samples',label:'最低有效样本数',min:1,max:10000,value:20},
  {key:'consecutive',label:'连续观测确认次数',min:2,max:10,value:2}
] as const
type Values=Record<typeof fields[number]['key'],string>
const values=(p:Policy)=>Object.fromEntries(fields.map(f=>[f.key,String(p[f.key])])) as Values
function Editor({policy,session}:{policy:Policy;session:Session}){
  const [draft,setDraft]=useState(()=>values(policy))
  const [version,setVersion]=useState(policy.version)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [saved,setSaved]=useState(false)
  const client=useQueryClient()
  const stale=policy.version!==version
  const valid=fields.every(f=>/^\d+$/.test(draft[f.key])&&Number(draft[f.key])>=f.min&&Number(draft[f.key])<=f.max)
  async function save(){
    if(!valid||busy||stale)return
    setBusy(true);setError('');setSaved(false)
    try{
      const body={version,...Object.fromEntries(fields.map(f=>[f.key,Number(draft[f.key])]))}
      const updated=await request<Policy>(endpoint+'/'+policy.service,session.csrf,body,'PATCH')
      setDraft(values(updated));setVersion(updated.version);setSaved(true)
      client.setQueryData<Policy[]>(['alert-policies',session.user.id],old=>old?.map(p=>p.service===updated.service?updated:p))
      void client.invalidateQueries({queryKey:['alert-policies',session.user.id]})
    }catch(e){setError(e instanceof Error?e.message:'保存失败');void client.invalidateQueries({queryKey:['alert-policies',session.user.id]})}
    finally{setBusy(false)}
  }
  return <><div className="gpuHistoryFilters">{fields.map(f=><label key={f.key}>{f.label}<Input type="number" min={f.min} max={f.max} step={1} value={draft[f.key]} onChange={e=>{setDraft({...draft,[f.key]:e.target.value});setSaved(false)}} disabled={busy}/></label>)}</div>
    {stale&&<Alert type="warning" message="规则已被其他管理员修改，请重新载入"/>}
    {error&&<Alert type="error" message={error}/>}
    {saved&&!stale&&<Alert type="success" message="规则已保存"/>}
    <div className="tools"><Button type="primary" loading={busy} disabled={!valid||stale} onClick={()=>void save()}>保存规则</Button><Button disabled={busy||stale} onClick={()=>{setDraft(Object.fromEntries(fields.map(f=>[f.key,String(f.value)])) as Values);setSaved(false)}}>恢复默认值</Button><Button disabled={busy} onClick={()=>{setDraft(values(policy));setVersion(policy.version);setSaved(false);setError('')}}>重新载入</Button></div>
  </>
}
export default function AlertPolicies({session,policies,pending,error,service,embedded=false}:{session:Session;policies:Policy[];pending:boolean;error:boolean;service?:string;embedded?:boolean}){
  const [chosen,setChosen]=useState<Policy['service']>('cascade-local')
  const selected=policies.find(p=>p.service===(service??chosen))??(!service?policies[0]:undefined)
  return <section className={embedded?"appForm":"panel"} aria-label="告警规则配置">{!embedded&&<h2>告警规则配置</h2>}
    {pending?<Spin/>:error?<Alert type="error" message="无法读取告警规则"/>:<>
      {!service&&<Select aria-label="规则推理服务" virtual={false} value={selected?.service} onChange={setChosen} options={policies.map(p=>({value:p.service,label:appModes[p.service]}))}/>}
      {selected&&<Editor key={selected.service} policy={selected} session={session}/>}
      <Notice>规则独立于推理模型配置。每 60 秒后台检测；保存后下一轮生效，无需重启。修改清除未确认计数，已触发告警不会立即被清除；恢复也需连续有效观测。</Notice>
    </>}
  </section>
}

