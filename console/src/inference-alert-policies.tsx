import {useState} from 'react'
import {useQuery,useQueryClient} from '@tanstack/react-query'
import {Alert,Button,Input,Notice,Empty,Spin} from './ui'
import {request,type Session} from './client'
import {appModes} from './app-modes'
import type {Schema} from './api-contract'

import {AlertSettingsList,type EditActions} from './alert-settings-list'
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
function Editor({policy,session,busy,setBusy,cancel,done}:EditActions & {policy:Policy;session:Session}){
  const [draft,setDraft]=useState(()=>values(policy))
  const [version,setVersion]=useState(policy.version)
  const [error,setError]=useState('')
  const client=useQueryClient()
  const stale=policy.version!==version
  const valid=fields.every(f=>/^\d+$/.test(draft[f.key])&&Number(draft[f.key])>=f.min&&Number(draft[f.key])<=f.max)
  async function save(){
    if(!valid||busy||stale)return
    setBusy(true);setError('')
    try{
      const body={version,...Object.fromEntries(fields.map(f=>[f.key,Number(draft[f.key])]))}
      const updated=await request<Policy>(endpoint+'/'+policy.service,session.csrf,body,'PATCH')
      await client.cancelQueries({queryKey:['alert-policies',session.user.id]})
      client.setQueryData<Policy[]>(['alert-policies',session.user.id],old=>old?.map(p=>p.service===updated.service?updated:p))
      void client.invalidateQueries({queryKey:['alert-policies',session.user.id]})
      done()
    }catch(e){setError(e instanceof Error?e.message:'保存失败');void client.invalidateQueries({queryKey:['alert-policies',session.user.id]})}
    finally{setBusy(false)}
  }
  return <>{fields.map(f=><label key={f.key}>{f.label}
    <Input type="number" min={f.min} max={f.max} step={1} value={draft[f.key]} onChange={e=>setDraft({...draft,[f.key]:e.target.value})} disabled={busy}/>
  </label>)}
    {!valid&&<Alert type="warning" message="请按各项允许的范围填写整数"/>}
    {stale&&<Alert type="warning" message="规则已被其他管理员修改，请重新载入"/>}
    {error&&<Alert type="error" message={error}/>}
    <Notice>每 60 秒检测一次。保存后清除未确认计数，已触发告警仍需连续有效观测才能恢复。</Notice>
    <div className="tools">
      <Button disabled={busy||stale} onClick={()=>setDraft(Object.fromEntries(fields.map(f=>[f.key,String(f.value)])) as Values)}>恢复默认值</Button>
      {stale&&<Button disabled={busy} onClick={()=>{setDraft(values(policy));setVersion(policy.version);setError('')}}>重新载入</Button>}
      <Button disabled={busy} onClick={cancel}>取消</Button>
      <Button type="primary" loading={busy} disabled={!valid||stale} onClick={()=>void save()}>保存规则</Button>
    </div>
  </>
}
export default function AlertPolicies({session,policies,pending,error,onSaved}:{session:Session;policies:Policy[];pending:boolean;error:boolean;onSaved:(message:string)=>void}){
  return <section className="panel" aria-label="告警规则配置">
    <div className="title"><h2>告警规则</h2><small>按服务保存，下一轮检测生效</small></div>
    {pending?<Spin/>:!policies.length?(error?<Alert type="error" message="无法读取告警规则"/>:<Empty description="暂无告警规则"/>):<>
      {error&&<Alert type="warning" message="刷新失败，当前显示上次读取的规则"/>}
      <AlertSettingsList items={policies} title="告警规则" onSaved={onSaved}
        columns={['推理服务','GPU 显存水位','TTFA P95','响应失败率','最低样本数','连续确认']}
        id={p=>p.service} name={p=>appModes[p.service]}
        cells={p=>[appModes[p.service],p.gpu_percent+'%',p.ttfa_ms+' ms',p.failure_percent+'%',p.min_samples+' 条',p.consecutive+' 次']}
        edit={(policy,actions)=><Editor key={policy.service} policy={policy} session={session} {...actions}/>}/>
    </>}
  </section>
}
