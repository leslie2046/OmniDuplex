import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Icon, Input, Notice, Select, Spin } from './ui'
import { queries, request, type Session } from './client'
import { appModes, isRealtimeModel } from './app-modes'
import type { Schema, ApiBody, ApiResponse } from './api-contract'
import './session-defaults.css'

type AppModel=Schema['AppView']['model']
type NumericKey='temperature'|'max_tokens'|'top_p'|'top_k'|'min_p'|'presence_penalty'|'repetition_penalty'|'history_turns'|'max_tool_rounds'|'tool_result_timeout_s'
type TextKey='instructions'|'tts_speaker'|'tts_language'|'tts_instruct'
export type Defaults=Schema['SessionDefaults']
export type DefaultsView=ApiResponse<'/api/me/apps/{app_id}/defaults'>
type Spec={key:NumericKey;label:string;min:number;max:number;step:number}
const numeric:Spec[]=[
  {key:'temperature',label:'Temperature',min:0,max:2,step:.1},
  {key:'max_tokens',label:'最大输出 Token',min:1,max:32768,step:1},
  {key:'top_p',label:'Top P',min:0,max:1,step:.01},
  {key:'top_k',label:'Top K',min:-1,max:100000,step:1},
  {key:'min_p',label:'Min P',min:0,max:1,step:.01},
  {key:'presence_penalty',label:'Presence Penalty',min:-2,max:2,step:.1},
  {key:'repetition_penalty',label:'Repetition Penalty',min:.01,max:2,step:.01},
  {key:'history_turns',label:'最大历史轮数',min:0,max:1000,step:1},
  {key:'max_tool_rounds',label:'最大工具调用轮数',min:1,max:5,step:1},
  {key:'tool_result_timeout_s',label:'工具结果等待（秒）',min:1,max:120,step:.1}
]
const textKeys:TextKey[]=['instructions','tts_speaker','tts_language','tts_instruct']
const url=(id:string)=>'/api/me/apps/'+id+'/defaults'
export const defaultsKey=(userId:number|string,id:string)=>['app-defaults',userId,id]
export function useAppDefaults(userId:number|string,id?:string){
  return useQuery({queryKey:defaultsKey(userId,id||''),queryFn:()=>request<DefaultsView>(url(id!)),enabled:!!id})
}

export default function SessionDefaultsPanel({session,appId,model}:{session:Session;appId:string;model:AppModel}){
  const list=useAppDefaults(session.user.id,appId)
  const [saved,setSaved]=useState(false)
  if(!isRealtimeModel(model))return <section className="panel"><h2>会话默认值</h2><Notice>当前 {appModes[model]} 模式尚未接入实时网关，保留已保存的兼容配置但不应用。</Notice></section>
  if(list.isPending)return <Spin/>
  if(list.error||!list.data)return <Alert type="error" message="无法读取会话默认值" action={<Button onClick={()=>list.refetch()}>重试</Button>}/>
  return <DefaultsEditor key={list.data.version+':'+list.data.model} value={list.data} session={session} appId={appId}
    saved={saved} setSaved={setSaved} reload={()=>{setSaved(false);void list.refetch()}}/>
}

function DefaultsEditor({value,session,appId,saved,setSaved,reload}:{value:DefaultsView;session:Session;appId:string;saved:boolean;setSaved:(v:boolean)=>void;reload:()=>void}){
  const allKeys=[...textKeys,'overlap_policy' as const,...numeric.map(n=>n.key)]
  const initial=()=>Object.fromEntries(allKeys.map(k=>[k,String(value.defaults[k]??'')]))
  const [draft,setDraft]=useState<Record<string,string>>(initial)
  const [allow,setAllow]=useState(value.defaults.allow_override)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const applicable=numeric.filter(n=>(value.model!=='aura'||!['presence_penalty','repetition_penalty'].includes(n.key))&&(value.model!=='cascade-api'||!['top_k','min_p','repetition_penalty'].includes(n.key)))
  const dirty=allow!==value.defaults.allow_override||allKeys.some(k=>draft[k]!==initial()[k])
  function change(key:string,v:string){setDraft(d=>({...d,[key]:v}));setSaved(false);setError('')}
  function restore(){setDraft(initial());setAllow(value.defaults.allow_override);setSaved(false);setError('')}
  function reset(){setDraft(Object.fromEntries(allKeys.map(k=>[k,''])));setAllow(true);setSaved(false);setError('')}
  async function save(){
    if(busy||!dirty)return
    const data:Defaults={allow_override:allow}
    for(const key of textKeys)if(draft[key].trim())data[key]=draft[key]
    const overlap=draft.overlap_policy
    if(overlap==='barge_in_on_speech'||overlap==='listen_only')data.overlap_policy=overlap
    for(const spec of applicable){
      const raw=draft[spec.key]
      if(!raw.trim())continue
      const n=Number(raw)
      if(!Number.isFinite(n)||n<spec.min||n>spec.max||(spec.step===1&&!Number.isInteger(n))||(['top_p','top_k'].includes(spec.key)&&n===0)){
        setError(spec.label+' 超出允许范围');return
      }
      data[spec.key]=n
    }
    setBusy(true);setError('');setSaved(false)
    try{
      const result=await request<DefaultsView>(url(appId),session.csrf,{version:value.version,defaults:data} satisfies ApiBody<'/api/me/apps/{app_id}/defaults','patch'>,'PATCH')
      queries.setQueryData(defaultsKey(session.user.id,appId),result)
      await queries.invalidateQueries({queryKey:['apps',session.user.id]})
      setSaved(true)
    }catch(e){setError(e instanceof Error?e.message:'保存失败')}
    finally{setBusy(false)}
  }
  const field=(spec:Spec)=><label key={spec.key}>{spec.label}<Input type="number" aria-label={spec.label} placeholder="使用服务默认值"
    value={draft[spec.key]} min={spec.min} max={spec.max} step={spec.step===1?1:'any'} disabled={busy} onChange={e=>change(spec.key,e.target.value)}/></label>
  return <div className="appSplit"><section className="panel"><h2>会话默认值</h2>
    <form className="appForm" onSubmit={e=>{e.preventDefault();void save()}}>
      <label>系统提示词<Input.TextArea rows={5} maxLength={8000} value={draft.instructions} disabled={busy}
        placeholder="留空使用运行时默认值" onChange={e=>change('instructions',e.target.value)}/></label>
      <div className="defaultsGrid">
        {applicable.slice(0,2).map(field)}
        <label>音色<Input aria-label="音色" value={draft.tts_speaker} maxLength={128} disabled={busy} placeholder="使用服务默认音色，例如 Vivian" onChange={e=>change('tts_speaker',e.target.value)}/></label>
        <label>打断策略<Select aria-label="打断策略" value={draft.overlap_policy} disabled={busy} onChange={v=>change('overlap_policy',v)}
          options={[{value:'',label:'使用服务默认值'},{value:'barge_in_on_speech',label:'允许打断'},{value:'listen_only',label:'只听不打断'}]}/></label>
      </div>
      <details className="defaultsAdvanced"><summary>高级 LLM、语音与工具参数</summary><div className="defaultsGrid">{applicable.slice(2).map(field)}
        <label>合成语言<Input value={draft.tts_language} maxLength={128} disabled={busy} placeholder="使用服务默认语言" onChange={e=>change('tts_language',e.target.value)}/></label>
      </div><label>语音合成提示词<Input.TextArea rows={3} maxLength={1000} value={draft.tts_instruct} disabled={busy}
        placeholder="使用服务默认值" onChange={e=>change('tts_instruct',e.target.value)}/></label>
      {value.model==='cascade-api'&&<small>API 级联的 Top K、Min P、Repetition Penalty 不由通用远端协议转发。</small>}
      {value.model==='aura'&&<small>AURA 的 Presence Penalty 与 Repetition Penalty 由原生服务固定。</small>}
      </details>
      <label className="defaultsCheck"><input type="checkbox" checked={allow} disabled={busy} onChange={e=>{setAllow(e.target.checked);setSaved(false)}}/>允许客户端覆盖这些默认值</label>
      <Notice>留空的字段由客户端或推理服务决定。保存会增加应用版本，并使当前连接失效，请在空闲时修改。</Notice>
      {error&&<Alert type="error" message={error} action={<Button onClick={reload}>刷新配置</Button>}/>}
      {saved&&<Alert type="success" message="会话默认值已保存"/>}
      <div className="appFormActions tools"><Button disabled={busy} onClick={reset}>使用服务默认值</Button><Button disabled={busy||!dirty} onClick={restore}>撤销修改</Button><Button type="primary" htmlType="submit" loading={busy} disabled={!dirty} icon={<Icon name="Check" size={16}/>}>保存默认值</Button></div>
    </form></section><section className="panel"><h2>参数优先级</h2>
      <div className="appSteps">{(allow?['客户端会话参数','应用默认值','推理服务默认值']:['已设置的应用默认值（锁定）','客户端未被锁定的参数','推理服务默认值']).map((v,i)=><div key={v}>{'0'+(i+1)}　{v}</div>)}</div>
      <Notice>服务端限制始终生效。默认值在首次 session.update 注入；锁定字段不能通过后续 session.update 覆盖。模型实际支持的热更新范围由运行时决定。</Notice>
      <small>配置版本：{value.version}</small><Button href={'#playground/'+appId} icon={<Icon name="Mic"/>}>前往 Playground</Button>
    </section></div>
}
