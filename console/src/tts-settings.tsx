import {useEffect,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert, Button, Input, Select, Switch} from './ui'
import {request} from './client'
import type {Schema} from './api-contract'

export type TTSChoice=Schema['TTSChoice']
export type TTSValues=Record<string,string|number|boolean>

export function useTtsCatalog(userId:number|string,enabled:boolean,appId?:string){
  return useQuery({queryKey:['available-api-tts-models',userId,appId],enabled,
    queryFn:()=>request<TTSChoice[]>('/api/me/apps/available-api-tts-models'+(appId?'?'+new URLSearchParams({app_id:appId}):''))})
}

export function TTSParameters({model,values,onApply,onDraft,inherited={},locked=false,groupAdvanced=false}:{
  model:TTSChoice;values:TTSValues;onApply?:(values:TTSValues)=>void;onDraft?:(values:TTSValues,invalid:boolean)=>void;
  inherited?:TTSValues;locked?:boolean;groupAdvanced?:boolean
}){
  const [draft,setDraft]=useState(values)
  const change=(id:string,value:TTSValues[string]|undefined)=>setDraft(old=>{
    const next={...old}
    if(value===undefined)delete next[id]
    else next[id]=value
    return next
  })
  const voice=String(draft.voice??inherited.voice??model.default_voice??'')
  const fields=Object.entries(model.parameters).filter(([,rule])=>!rule.voices||rule.voices.includes(voice))
  const rules=new Map(fields)
  const valid=(id:string,value:TTSValues[string])=>{
    if(id==='voice')return model.voices.some(item=>item.id===value)
    const rule=rules.get(id)
    if(!rule)return false
    if(rule.type==='enum')return (rule.options||[]).includes(value)
    if(rule.type==='boolean')return typeof value==='boolean'
    if(rule.type==='string')return typeof value==='string'&&value.length<=(rule.max_length??1000)
    return typeof value==='number'&&Number.isFinite(value)&&value>=(rule.min??-Infinity)&&
      value<=(rule.max??Infinity)&&(!rule.exclusive_min||value!==rule.min)&&(rule.type!=='integer'||Number.isInteger(value))
  }
  const invalid=Object.entries(draft).some(([id,value])=>!valid(id,value))
  useEffect(()=>{onDraft?.(draft,invalid)},[draft,invalid,onDraft])
  function selectVoice(value:string|undefined){
    setDraft(old=>{
      const next={...old}
      if(value===undefined)delete next.voice
      else next.voice=value
      const selected=value??String(inherited.voice??model.default_voice??'')
      for(const [key,rule] of Object.entries(model.parameters)){
        if(rule.voices&&!rule.voices.includes(selected))delete next[key]
      }
      return next
    })
  }
  const defaultVoice=String(inherited.voice??model.default_voice??'')
  const voiceLabel=(v:string)=>model.voices.find(item=>item.id===v)?.name??v
  const parameterFields=fields.map(([id,rule])=>{
        const active=draft[id]!==undefined
        const value=draft[id]??inherited[id]??rule.default
        const disabled=locked||!active
        const origin=inherited[id]!==undefined?'应用默认':'模型默认'
        const base=inherited[id]??rule.default
        const hint=origin+' · '+(base===''||base==null?'未设置':typeof base==='boolean'?(base?'开启':'关闭'):String(base)+(rule.unit??''))
        return <div className="cfgRow" key={id}>
          <div><strong>{rule.label}</strong><small>{hint}</small>{rule.description&&<small>{rule.description}</small>}</div>
          <div className="cfgControl"><Switch aria-label={'自定义'+rule.label} checked={active} disabled={locked}
            onChange={yes=>change(id,yes?(inherited[id]??rule.default??rule.options?.[0]??''):undefined)}/>
            {rule.type==='enum'?<Select aria-label={rule.label}
              value={value==null?undefined:(rule.options??[]).indexOf(value)} placeholder="自动" disabled={disabled}
              options={(rule.options??[]).map((v,i)=>({value:i,label:String(v)}))}
              onChange={index=>change(id,rule.options?.[index as number])}/>:
              rule.type==='boolean'?<Switch aria-label={rule.label} checked={value===true} disabled={disabled} onChange={v=>change(id,v)}/>:
              rule.type==='string'?<Input.TextArea aria-label={rule.label} rows={3} maxLength={rule.max_length??1000}
                placeholder={rule.example??undefined} value={String(value??'')} disabled={disabled} onChange={e=>change(id,e.target.value)}/>:
              <Input aria-label={rule.label} type="number" step={rule.type==='integer'?1:'any'} min={rule.min??undefined} max={rule.max??undefined}
                suffix={rule.unit??undefined} value={typeof value==='number'&&Number.isFinite(value)?value:''} disabled={disabled}
                onChange={e=>change(id,e.target.valueAsNumber)}/>}
          </div>
        </div>
      })
  return <div className="cfgParams appForm">
    <div className="cfgScroll">
      <div className="cfgRow"><div><strong>音色</strong><small>{inherited.voice!=null?'应用默认':'模型默认'} · {voiceLabel(defaultVoice)||'未设置'}</small></div>
        <div className="cfgControl">
          <Switch aria-label="自定义音色" checked={draft.voice!=null} disabled={locked} onChange={yes=>selectVoice(yes?voice:undefined)}/>
          <Select aria-label="音色" showSearch optionFilterProp="label" disabled={locked||draft.voice==null} value={voice||undefined}
            options={model.voices.map(v=>({value:v.id,label:v.name+' · '+v.id+' · '+(v.preset?'预置':'自定义')}))}
            onChange={selectVoice}/>
        </div>
      </div>
      {groupAdvanced&&parameterFields.length?<details className="pgSettingsSection"><summary>更多供应商参数</summary>{parameterFields}</details>:parameterFields}
      {invalid&&<Alert type="error" message="请检查语音合成参数或音色。"/>}
    </div>
    {!locked&&onApply&&<div className="appFormActions">
      <Button onClick={()=>setDraft({})}>恢复默认</Button>
      <Button type="primary" disabled={invalid} onClick={()=>onApply(draft)}>确定</Button>
    </div>}
  </div>
}
