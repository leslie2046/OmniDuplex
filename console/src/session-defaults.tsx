import {immediateInterruptLabel} from './interruption-labels'
import { useState, useEffect, useRef, type ComponentRef, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Dialog, Drawer, Empty, Icon, Input, Notice, OverrideControl, Select, Slider, Spin, Switch, Tag } from './ui'
import { queries, request, type Session } from './client'
import { isRealtimeModel } from './app-modes'
import { providerPresets, presetFor } from './provider-presets'
import { TTSParameters, useTtsCatalog, type TTSChoice, type TTSValues } from './tts-settings'
import { modelRule, invalidParameter, editParameters, effectiveThinkingEnabled, effectiveSampling, incompatibleSampling, type ThinkingProfile, type ThinkingDefaults, type ParameterValues } from './inference-parameters'
import { LocalTtsFields, localTtsReferenceSpeaker } from './local-tts-fields'
import { findLlmChoice, llmPlaceholder, selectableLlmChoices, useLlmCatalog } from './llm-catalog'
import type { Schema, ApiResponse } from './api-contract'
import {SmartTurnSettings,smartTurnIssue} from './smart-turn-settings'
import {llmChoiceName,llmChoiceId,localModel,localModelId,localName,modelName,useLocalModels} from './model-display'
import './session-defaults.css'

type App=Schema['AppView']
type Choice=Schema['ApiModelChoice']
type Catalog=Schema['ModelCatalog']
type Draft=Schema['Configuration']
export type Defaults=Schema['SessionDefaults']
export type DefaultsView=ApiResponse<'/api/me/apps/{app_id}/defaults'>
const MCP_TOOLS_PAGE_SIZE=6
const TOOL_SEARCH='搜索工具名称或来源'
const url=(id:string)=>'/api/me/apps/'+id+'/defaults'
export const defaultsKey=(userId:number|string,id:string)=>['app-defaults',userId,id]
export function useAppDefaults(userId:number|string,id?:string){
  return useQuery({queryKey:defaultsKey(userId,id||''),queryFn:()=>request<DefaultsView>(url(id!)),enabled:!!id})
}

const root='/api/me/apps'
const stages=['asr','judge','llm','tts'] as const
const labels={asr:'语音识别',judge:'响应判定',llm:'语言模型',tts:'语音合成'}
type Stage=typeof stages[number]

function Row({title,hint,children}:{title:string;hint?:string;children:ReactNode}){
  return <div className="cfgRow"><div><strong>{title}</strong>{hint&&<small>{hint}</small>}</div>{children}</div>
}

function ModelName({item,empty,label,identity}:{item?:Choice;empty:string;label?:string;identity?:string}){
  const provider=item?.provider_name||'本地推理'
  const logo=providerPresets.find(p=>p.id===item?.preset_id)?.logo||presetFor(provider)?.logo
  return <span className="cfgName" title={identity??item?.model_id}>{logo?<img src={logo} alt=""/>:<Icon name={item&&item.provider_name!=='本地推理'?'Cloud':'Blocks'}/>}
    <span>{label??(item?modelName(item):empty)}</span>{item?.profile?.model_properties?.asr_mode==="streaming"&&<Tag>STREAM-ASR</Tag>}</span>
}

function Parameters({remoteAsr,view,profile,spec,defaults,onApply,stage,identity}:{identity?:string;remoteAsr:boolean;view:DefaultsView;profile:Schema['ModelProfile'];spec:Catalog;defaults:Defaults;onApply:(next:Defaults)=>void;stage:Stage}){
  const [values,set]=useState(defaults)
  const sampling=effectiveSampling(profile,values)
  const incompatible=incompatibleSampling(profile,values)
  const fields=sampling.parameters.map(name=>{
    const key=name as keyof Defaults
    const base=sampling.overrides?.[name]??spec.rules[name]
    const configured=view.service_defaults?.[key]
    const value=configured??base.default
    const resolved=typeof value==='number'?Math.min(base.max??value,Math.max(base.min??value,value)):value
    return {name,key,rule:{...base,default:resolved},configured:configured!=null}
  })
  const thinking=(profile as ThinkingProfile).llm_thinking_parameters??[]
  const thinkingValues=(values as ThinkingDefaults).llm_thinking_parameters??{}
  const effectiveThinking=effectiveThinkingEnabled(profile,values)
  function changeThinking(name:string,value:ParameterValues[string]|undefined){
    set(prev=>{
      const next=editParameters((prev as ThinkingDefaults).llm_thinking_parameters??{},name,value)
      return {...prev,llm_thinking_parameters:next}
    })
  }
  const readOnly=view.stage_defaults?.[remoteAsr?'remote_asr':stage]
  const invalid=incompatible.length>0||thinking.some(p=>invalidParameter(p,thinkingValues[p.name]))||(!effectiveThinking&&(thinkingValues.reasoning_effort!==undefined||thinkingValues.thinking_budget!==undefined))||fields.some(({key,rule})=>{
    const v=values[key]
    return typeof v==='number'&&(!Number.isFinite(v)||v<Number(rule.min)||v>Number(rule.max)||rule.exclude?.includes(v)||(rule.step===1&&!Number.isInteger(v)))
  })
  return <div className="cfgParams appForm">
    {identity&&<small>{identity}</small>}
    <div className="tools">{profile.features.map(f=><Tag key={f}>{f}</Tag>)}</div>
    {!fields.length&&!thinking.length&&readOnly?Object.entries(readOnly).map(([name,value])=>
      <Row key={name} title={spec.rules[name]?.label??name} hint={(stage==="asr"||stage==="judge")?"配置参考 "+value:"默认值 "+value}><Tag>只读</Tag></Row>
    ):!fields.length&&!thinking.length?null:<>
      <div className="cfgScroll"><small>关闭开关时沿用服务默认值。</small>
      {fields.map(({name,key,rule:r,configured})=>{
        const v=values[key]
        const update=(value:unknown)=>set(prev=>{const next={...prev};if(value===undefined)delete next[key];else Object.assign(next,{[name]:value});return next})
        const hint=(configured?'配置默认 ':'模型参考 ')+(r.default??'服务未上报')+(r.min!=null?' · '+r.min+' – '+r.max+(r.exclude?.length?'，不含 '+r.exclude.join('、'):''):'')
        return <Row key={name} title={r.label} hint={hint}>
          <OverrideControl label={r.label} value={typeof v==='number'||typeof v==='string'?v:undefined}
            rule={{kind:r.length?'text':'number',default:typeof r.default==='string'||typeof r.default==='number'?r.default:undefined,min:r.min,max:r.max,step:r.step,length:r.length}} onChange={update}/>
        </Row>
      })}
      {incompatible.map(name=>{
        const key=name as keyof Defaults
        const label=spec.rules[name]?.label??profile.overrides?.[name]?.label??name
        return <Row key={name} title={label} hint="与当前思考模式不兼容，请关闭此自定义参数或恢复原思考模式后再确定。">
          <div className="cfgControl"><Switch aria-label={'自定义'+label} checked
            onChange={on=>{if(!on)set(previous=>{const next={...previous};delete next[key];return next})}}/>
            <Tag>{String(values[key])} · 不支持</Tag></div>
        </Row>
      })}
      {thinking.map(p=>{
        const label=p.label?.zh_Hans??p.name
        const unavailable=p.name!=='enable_thinking'&&!effectiveThinking
        const conflict=unavailable&&thinkingValues[p.name]!==undefined
        return <Row key={p.name} title={label} hint={conflict?'与当前思考模式不兼容，请关闭此自定义参数或恢复原思考模式后再确定。':p.help?.zh_Hans??'沿用模型默认'}>
          {conflict?<div className="cfgControl"><Switch aria-label={'自定义'+label} checked onChange={on=>{if(!on)changeThinking(p.name,undefined)}}/>
            <Tag>{String(thinkingValues[p.name])} · 不支持</Tag></div>:
            <OverrideControl label={label} value={thinkingValues[p.name]} locked={unavailable} rule={modelRule(p)} onChange={v=>changeThinking(p.name,v)}/>}
        </Row>
      })}
      {invalid&&<Alert type="error" message={incompatible.length?'请关闭当前思考模式不支持的自定义采样参数。':'请检查参数取值范围'}/>}
      </div><div className="appFormActions">
      <Button type="primary" disabled={invalid} onClick={()=>onApply(values)}>确定</Button></div>
    </>}
  </div>
}

function AsrParameters({profile,values,onApply,reference=false}:{reference?:boolean;profile:Schema["ModelProfile"];values:NonNullable<Defaults["asr_parameters"]>;onApply:(values:NonNullable<Defaults["asr_parameters"]>)=>void}){
  const schema=profile.asr_parameters??[]
  const [draft,setDraft]=useState(values)
  const invalid=schema.some(p=>invalidParameter(p,draft[p.name]))
  return <div className="cfgParams appForm"><div className="cfgScroll">{schema.map(p=><Row key={p.name} title={p.label?.zh_Hans??p.name} hint={p.help?.zh_Hans??((reference?"配置参考 ":"默认 ")+(p.default??"供应商默认"))}>
    <OverrideControl label={p.label?.zh_Hans??p.name} value={draft[p.name]} rule={modelRule(p)} onChange={value=>setDraft(old=>editParameters(old,p.name,value))}/>
  </Row>)}</div><div className="appFormActions"><Button type="link" onClick={()=>setDraft({})}>恢复默认值</Button><Button type="primary" disabled={invalid} onClick={()=>onApply(draft)}>确定</Button></div></div>
}

function LocalTtsSettings({draft,service,onApply,supportsInstructions,referenceSpeaker}:{referenceSpeaker?:string;supportsInstructions:boolean;draft:Draft;service?:Defaults;onApply:(defaults:Defaults)=>void}){
  const [speaker,setSpeaker]=useState(draft.defaults.tts_speaker??undefined)
  const [instruct,setInstruct]=useState(draft.defaults.tts_instruct??undefined)
  return <div className="appForm">
    <LocalTtsFields supportsInstructions={supportsInstructions} speaker={speaker} instruct={instruct} inheritedSpeaker={service?.tts_speaker??referenceSpeaker} inheritedInstruct={service?.tts_instruct} onSpeaker={setSpeaker} onInstruct={setInstruct}/>
    <div className="appFormActions">
      <Button type="link" onClick={()=>{setSpeaker(undefined);setInstruct(undefined)}}>恢复默认值</Button>
      <Button type="primary" disabled={!supportsInstructions&&!!instruct?.trim()} onClick={()=>onApply({
        ...draft.defaults,tts_speaker:speaker??null,
        tts_instruct:instruct?.trim()?instruct:null,
      })}>确定</Button>
    </div>
  </div>
}

function Pipeline({app,spec,draft,change,session,view}:{view:DefaultsView;app:App;spec:Catalog;draft:Draft;change:(patch:Partial<Draft>)=>void;session:Session}){
  const [open,setOpen]=useState<Stage>()
  const [mobile,setMobile]=useState(()=>matchMedia('(max-width: 700px)').matches)
  useEffect(()=>{
    const media=matchMedia('(max-width: 700px)')
    const update=()=>setMobile(media.matches)
    media.addEventListener('change',update)
    return ()=>media.removeEventListener('change',update)
  },[])
  const api=app.model==='cascade'
  const inventory=useLocalModels(session.user.id,true).data
  const route={model:app.model,provider_model_id:draft.provider_model_id,asr_model_id:draft.asr_model_id,tts_model_id:draft.tts_model_id}
  const local=(role:Stage,patch:Partial<typeof route>={})=>localModel(inventory,{...route,...patch},role)??localName(undefined,role)
  const raw=(role:Stage,patch:Partial<typeof route>={})=>localModelId(inventory,{...route,...patch},role)
  const llms=useLlmCatalog(session.user.id,api)
  const apiSpeech=!!(draft.asr_model_id||draft.tts_model_id)
  const llmOptions=selectableLlmChoices(llms.choices,apiSpeech)
  const llmChoice=findLlmChoice(llms.choices,draft.provider_model_id??null,apiSpeech)
  const asrs=useQuery({queryKey:['available-api-asr-models',session.user.id],enabled:api,queryFn:()=>request<Choice[]>(root+'/available-api-asr-models')})
  const tts=useTtsCatalog(session.user.id,api,app.tts_model_id?app.id:undefined)
  function stageRow(stage:Stage){
    if(stage==='tts'){
      const id=draft.tts_model_id??''
      const choices: TTSChoice[]=api&&!tts.isError?tts.data??[]:[]
      const current=choices.find(m=>m.id===id)
      const unavailable=Boolean(id&&!current)
      const settingsOpen=open===stage&&!unavailable
      const unavailableLabel=api&&tts.isPending&&!tts.isError?'正在读取当前绑定…':tts.isError?'无法读取当前绑定':'当前绑定不可用'
      const localTTS=local('tts',{tts_model_id:null})
      const options=[{value:'',label:<ModelName empty={localTTS} identity={raw('tts',{tts_model_id:null})}/>},
        ...choices.map(m=>({value:m.id,label:<ModelName item={m} empty=""/>})),
        ...(unavailable?[{value:id,label:<ModelName empty={unavailableLabel}/>,disabled:true}]:[])]
      const apply=(patch:Partial<Draft>)=>{change(patch);setOpen(undefined)}
      const form=!unavailable&&<div className="appForm">
        <small>{current?modelName(current):localTTS}</small>
        {current?<TTSParameters key={id} model={current} values={draft.tts_parameters??{}}
          onApply={(values:TTSValues)=>apply({tts_parameters:values})}/>:
          <LocalTtsSettings key="local" referenceSpeaker={localTtsReferenceSpeaker(spec.local_tts_default_voices,raw("tts",{tts_model_id:null}))} supportsInstructions={(spec.profiles[app.model==="cascade"?"cascade_tts":"tts"]??spec.profiles.tts).parameters.includes("tts_instruct")} draft={draft} service={view.service_defaults} onApply={defaults=>apply({defaults})}/>}
      </div>
      return <Row key="tts" title={labels.tts} hint="TTS">
        <div className="cfgPick">
          <Select aria-label="TTS 模型" variant="borderless" value={id} options={options} loading={api&&tts.isFetching}
            onChange={(value:string)=>{
              if(value===id||value&&!choices.some(m=>m.id===value))return
              setOpen(undefined)
              // Voice and overrides belong to the exact binding, even when model names repeat.
              change({tts_model_id:value||null,tts_parameters:{}})
            }}/>
          <Tag>TTS</Tag>
          <Button className="cfgTtsSettings" type="text" aria-label="配置语音合成" aria-haspopup="dialog" disabled={unavailable}
            icon={<Icon name="SlidersHorizontal"/>} onClick={()=>setOpen(stage)}/>
          {mobile?<Drawer placement="bottom" height="auto" title="配置语音合成" open={settingsOpen} onClose={()=>setOpen(undefined)}>{settingsOpen&&form}</Drawer>:
            <Dialog title="配置语音合成" open={settingsOpen} onCancel={()=>setOpen(undefined)} footer={null}>{settingsOpen&&form}</Dialog>}
        </div>
        {api&&tts.isError?<Alert className="cfgTtsStatus" type="warning" message="无法读取云端 TTS 模型目录，原绑定不会自动改为本地。"
          action={<Button aria-label="重试读取 TTS 模型目录" onClick={()=>void tts.refetch()}>重试</Button>}/>:
          unavailable&&tts.isSuccess?<Alert className="cfgTtsStatus" type="warning" message="当前绑定不可用，请重新选择可用模型。"/>:
          api&&tts.isSuccess&&!choices.length?<small className="cfgTtsStatus">当前没有可用的云端 TTS 模型。</small>:null}
      </Row>
    }
    const llm=stage==='llm',asr=stage==='asr'
    const editable=api&&(llm||asr)
    const source=llm?llms:asrs
    const id=llm?draft.provider_model_id:asr?draft.asr_model_id:null
    const selected=llm?llmChoice:editable?asrs.data?.find(m=>m.id===id):undefined
    const localAsrEditable=asr&&!id&&api&&view.local_asr_options_supported===true&&!!spec.profiles.local_asr?.models?.includes(raw("asr",{asr_model_id:null})??"")
    const localProfile=localAsrEditable?{...spec.profiles.local_asr,asr_parameters:spec.profiles.local_asr.asr_parameters?.map(p=>({...p,default:view.stage_defaults.asr?.[p.name]??p.default}))}:undefined
    const profile=selected?.profile??localProfile??spec.profiles[llm?app.model:stage]
    const localASR=local('asr',{asr_model_id:null})
    const options=llm?llmOptions.map(m=>({value:m.id,label:<ModelName item={m} label={llmChoiceName(m,inventory)} identity={llmChoiceId(m,inventory)} empty=""/>})):
      [{value:'',label:<ModelName empty={localASR} identity={raw('asr',{asr_model_id:null})}/>},...(asrs.data??[]).map(m=>({value:m.id,label:<ModelName item={m} empty=""/>}))]
    if(asr&&id&&!selected)options.push({value:id,label:<span>当前绑定不可用</span>})
    function select(value:string){
      setOpen(undefined)
      if(asr)return change({asr_model_id:value||null,defaults:{...draft.defaults,asr_parameters:null}})
      const choice=llmOptions.find(m=>m.id===value)
      if(!choice)return
      const next={...draft.defaults}
      const branches=(llmChoice?.profile as ThinkingProfile|undefined)?.llm_thinking_sampling
      for(const k of [...spec.profiles['cascade'].parameters,...(branches?.enabled.parameters??[]),...(branches?.disabled.parameters??[])])delete next[k as keyof Defaults]
      delete (next as ThinkingDefaults).llm_thinking_parameters
      change({provider_model_id:choice.binding_id,defaults:next})
    }
    const streaming=asr&&profile.model_properties?.asr_mode==="streaming"
    const asrParameters=asr&&!!profile.asr_parameters?.length
    const parameters=asrParameters||localAsrEditable?<AsrParameters key={String(id)} reference={localAsrEditable} profile={profile} values={draft.defaults.asr_parameters??{}} onApply={values=>{change({defaults:{...draft.defaults,asr_parameters:values}});setOpen(undefined)}}/>:<Parameters identity={selected?(llm&&llmChoice?llmChoiceName(llmChoice,inventory):modelName(selected)):id?undefined:local(stage)} remoteAsr={asr&&!!id} view={view} key={stage+String(id)} stage={stage} profile={profile} spec={spec} defaults={draft.defaults} onApply={defaults=>{change({defaults});setOpen(undefined)}}/>
    const readonly=!asrParameters&&!localAsrEditable&&!profile.parameters.length&&!(profile as ThinkingProfile).llm_thinking_parameters?.length
    const canSetParameters=(!llm||!api||!!llmChoice)&&(!asr||!id||!!selected)
    const showParameters=canSetParameters&&open===stage
    const trigger=<Button type="text" aria-label={(readonly?'查看':'设置')+labels[stage]+'参数'} disabled={!canSetParameters}
      icon={<Icon name={readonly?'Eye':'SlidersHorizontal'}/>} onClick={()=>setOpen(stage)}/>
    return <Row key={stage} title={labels[stage]} hint={stage==='judge'?'Judge · 只读':stage.toUpperCase()+(readonly?' · 只读':'')}>
      <div className={streaming?'cfgPick cfgStreaming':'cfgPick'}>
        {editable?<Select aria-label={llm?'语言模型（LLM）':'语音识别（ASR）'} variant="borderless"
          placeholder={llm?llmPlaceholder(llms,id):'选择模型'}
          value={llm?llmChoice?.id:id??''} disabled={llm&&!options.length} options={options} loading={source.isFetching} onChange={select}/>:
          <ModelName empty={local(stage)} identity={raw(stage)}/>}
        {streaming?mobile&&<Tag>STREAM-ASR</Tag>:<Tag>{stage.toUpperCase()}</Tag>}
        {trigger}
        {mobile?<Drawer placement="bottom" height="auto" title={labels[stage]+'参数'} open={showParameters} onClose={()=>setOpen(undefined)}>{showParameters&&parameters}</Drawer>:
          <Dialog title={<div className="title"><strong>{labels[stage]}参数</strong><Button type="text" aria-label="关闭参数" icon={<Icon name="X"/>} onClick={()=>setOpen(undefined)}/></div>} open={showParameters} onCancel={()=>setOpen(undefined)} footer={null} closable={false}>{canSetParameters&&parameters}</Dialog>}
      </div>
    </Row>
  }
  return <section className="panel cfgPipeline" onKeyDown={e=>{if(e.key==='Escape')setOpen(undefined)}}>
    <h2>流水线模型</h2>
    {stages.map(stageRow)}
    {api&&(llms.isError||asrs.isError)&&<Alert type="error" message="模型目录读取失败" action={<Button onClick={()=>{if(llms.isError)void llms.refetch();if(asrs.isError)void asrs.refetch()}}>重试</Button>}/>}
    {api&&llms.isSuccess&&draft.provider_model_id&&!llmChoice&&<Notice>原绑定已不可用，请重新选择。</Notice>}
  </section>
}

export default function ConfigurationPanel({session,app,tab}:{session:Session;app:App;tab:string}){
  const [pending,setPending]=useState<Draft>()
  const [error,setError]=useState('')
  const [busy,setBusy]=useState(false)
  const [confirm,setConfirm]=useState(false)
  const [expanded,setExpanded]=useState<string>()
  const [toolQuery,setToolQuery]=useState('')
  const [toolPage,setToolPage]=useState(1)
  const toolSearch=useRef<ComponentRef<typeof Input>>(null)
  const active=['model','defaults','tools'].includes(tab)
  const supported=isRealtimeModel(app.model)
  const e2e=app.model==='minicpm-o'
  const user=session.user.id
  const base=root+'/'+app.id
  const defaults=useAppDefaults(user,active&&supported?app.id:undefined)
  const catalog=useQuery({queryKey:['model-schema',user],queryFn:()=>request<Catalog>(root+'/model-schema'),enabled:tab==='model'&&supported})
  const grants=useQuery({queryKey:['app-mcp',user,app.id],queryFn:()=>request<Schema['AppTools']>(base+'/mcp'),enabled:tab==='tools'&&supported&&!e2e})
  if(!supported)return active?<Notice>此推理模式尚未开放实时配置，请在管理中编辑应用。</Notice>:null
  const initial=defaults.data
  const service=initial?.service_defaults
  const smartPresets=initial?.smart_turn_presets
  const tuneSmartTurn=app.model==='cascade'&&!!smartPresets
  const draft=pending??{defaults:{...initial?.defaults,smart_turn:initial?.defaults.smart_turn??undefined,allow_override:initial?.inherits_override?undefined:initial?.defaults.allow_override} as Defaults,version:initial?.version??app.version,
    provider_model_id:app.provider_model_id,asr_model_id:app.asr_model_id,tts_model_id:app.tts_model_id,tts_parameters:app.tts_parameters}
  const d=draft.defaults
  const effective={...service,...Object.fromEntries(Object.entries(d).filter(([,v])=>v!=null))} as Defaults
  const state=(value?:boolean|null)=>value==null?'未声明':value?'开':'关'
  const vad=service?.vad_mode==='semantic_vad'?'语义VAD':service?.vad_mode==='server_vad'?'VAD':'未声明'
  const overlap=service?.overlap_policy==='listen_only'?'播放期间聆听':service?.overlap_policy==='barge_in_on_speech'?immediateInterruptLabel:'未声明'
  const change=(patch:Partial<Draft>)=>{setError('');setPending({...draft,...patch})}
  const edit=(fields:Partial<Defaults>)=>change({defaults:{...d,...fields}})
  const selected=draft.tool_ids??grants.data?.tools.filter(t=>t.selected).map(t=>t.id)??[]
  const stale=draft.version!==app.version||(tab==='tools'&&grants.data&&grants.data.version!==draft.version)
  const invalidNumber=([d.history_turns,d.silence_ms,d.max_tool_rounds,d.tool_result_timeout_s]).some((value,i)=>
    value!=null&&(!Number.isFinite(value)||value<[0,32,1,1][i]||value>[1000,8000,5,120][i]||(i!==3&&!Number.isInteger(value))))
  const semanticMode=effective.vad_mode==='semantic_vad'
  const semanticInterruptAvailable=initial?.semantic_interrupt_supported===true&&effective.output_audio!==false
  const semanticInterruptSelected=effective.overlap_policy==='semantic_interrupt'
  const invalidSmartTurn=tuneSmartTurn&&semanticMode&&!!smartTurnIssue(d.smart_turn)
  const invalid=invalidNumber||invalidSmartTurn||(semanticInterruptSelected&&!semanticInterruptAvailable)||(effective.output_audio===false&&effective.output_text===false)||selected.length>32
  async function refresh(){
    await Promise.all([['apps',user],['app-mcp',user,app.id],defaultsKey(user,app.id),['providers'],['provider-app-references']].map(queryKey=>queries.invalidateQueries({queryKey})))
  }
  async function save(){
    if(!pending||busy||stale||invalid)return
    setBusy(true);setError('')
    try{
      // Keep Smart Turn drafts across mode switches, but do not persist an
      // unapplied or hidden draft when saving the app in ordinary VAD mode.
      const submitted=e2e?{...pending,defaults:{instructions:pending.defaults.instructions||null,allow_override:pending.defaults.allow_override}}:semanticMode?pending:{...pending,defaults:{...pending.defaults,smart_turn:initial?.defaults.smart_turn??undefined}}
      const updated=await request<App>(base+'/configuration',session.csrf,submitted,'PATCH')
      queries.setQueryData<App[]>(['apps',user],rows=>rows?.map(row=>row.id===app.id?updated:row))
      queries.setQueryData(defaultsKey(user,app.id),{...initial,version:updated.version,
        inherits_override:submitted.defaults.allow_override==null,
        defaults:{...submitted.defaults,allow_override:submitted.defaults.allow_override??service?.allow_override},model:updated.model})
      setPending(undefined)
      await refresh()
    }catch(e){setError(e instanceof Error?e.message:'保存失败，请重试')}
    finally{setConfirm(false);setBusy(false)}
  }
  function number(key:'history_turns'|'silence_ms'|'max_tool_rounds'|'tool_result_timeout_s',label:string,min:number,max:number){
    return <Row title={label} hint={'默认 '+(service?.[key]??'按上下文容量')+' · '+min+' – '+max}>
      <Input aria-label={label} type="number" min={min} max={max} step={key==='tool_result_timeout_s'?0.1:1}
        value={Number.isNaN(d[key])?'':d[key]??service?.[key]??''}
        onChange={e=>edit({[key]:e.target.valueAsNumber})}
        onBlur={()=>{if(Number.isNaN(d[key]))edit({[key]:null})}}/>
    </Row>
  }
  function conversation(){
    if(e2e)return <div className="appSplit"><section className="panel appForm"><div className="title"><h2>系统提示词</h2><Switch aria-label="自定义系统提示词" checked={d.instructions!=null} onChange={on=>edit({instructions:on?(service?.instructions??''):null})}/></div><small>关闭时沿用模型默认。保存后在新会话生效。</small><Input.TextArea key={d.instructions==null?'inherited':'custom'} aria-label="系统提示词" rows={6} showCount maxLength={8000} disabled={d.instructions==null} value={d.instructions??''} onChange={e=>edit({instructions:e.target.value})}/></section><section className="panel"><h2>客户端权限</h2><Row title="允许客户端覆盖默认值" hint="临时提示词仅用于新会话"><Switch aria-label="允许客户端覆盖默认值" checked={effective.allow_override} onChange={allow_override=>edit({allow_override})}/></Row><Button type="link" onClick={()=>edit({instructions:null,allow_override:undefined})}>恢复默认值</Button></section></div>
    const semantic=semanticMode
    return <div className="appSplit">
      <div className="appForm">
        <section className="panel">
          <div className="title"><h2>系统提示词</h2><Button type="link" onClick={()=>setExpanded(d.instructions??service?.instructions??'')}>展开编辑</Button></div>
          <Input.TextArea aria-label="系统提示词" rows={6} showCount maxLength={8000}
            value={d.instructions??service?.instructions??''} onChange={e=>edit({instructions:e.target.value})}/>
          <Dialog open={expanded!==undefined} title="编辑系统提示词" onCancel={()=>setExpanded(undefined)} onOk={()=>{edit({instructions:expanded||null});setExpanded(undefined)}}>
            <Input.TextArea aria-label="编辑系统提示词" value={expanded} rows={16} maxLength={8000} onChange={e=>setExpanded(e.target.value)}/>
          </Dialog>
        </section>
        <section className="panel"><h2>轮次与打断</h2>
          <Row title="打断策略" hint={'默认 '+overlap+' · '+(semanticInterruptSelected?
            (semanticInterruptAvailable?'开口时先降低旧回复音量，Judge 确认接话后停止旧回复。':'当前路由或输出不支持语义打断，请改选其他策略。'):
            effective.overlap_policy==='listen_only'?'播放时继续聆听，等待当前回复结束。':'用户说话时可中止当前回复。')}>
            <Select aria-label="打断策略" allowClear virtual={false} placeholder={overlap} value={effective.overlap_policy??undefined}
              options={[{value:'barge_in_on_speech',label:immediateInterruptLabel},
                ...((semanticInterruptAvailable||semanticInterruptSelected)?[{value:'semantic_interrupt',label:'语义打断',disabled:!semanticInterruptAvailable}]:[]),
                {value:'listen_only',label:'播放期间聆听'}]} onChange={v=>edit({overlap_policy:v??null})}/>
          </Row>
          <Row title="轮次检测" hint={'默认 '+vad+' · '+(semantic?'VAD 检测人声和停顿；Smart Turn 判断用户是否说完。':'按连续静音判停。')}>
            <Select aria-label="轮次检测" allowClear virtual={false} disabled={!tuneSmartTurn} placeholder={vad} value={effective.vad_mode??undefined}
              options={[{value:'semantic_vad',label:'语义VAD'},{value:'server_vad',label:'VAD'}]} onChange={v=>edit({vad_mode:v??null})}/>
          </Row>
          {!tuneSmartTurn&&<Notice>此路由未确认支持原生语义轮次设置。保留已有配置，不自动切换为 VAD。</Notice>}
          {semantic&&smartPresets&&tuneSmartTurn&&<SmartTurnSettings presets={smartPresets} value={d.smart_turn}
            saved={initial?.smart_turn_saved_parameters}
            legacy={d.silence_ms==null?initial?.smart_turn_legacy:{
              candidate_silence_ms:d.silence_ms,max_silence_ms:Math.max(3000,d.silence_ms),completion_threshold:.5
            }} onChange={smart_turn=>edit({smart_turn})}/>}
          {!semantic&&number('silence_ms','结束静音时长（毫秒）',32,8000)}
        </section>
      </div>
      <div className="appForm"><section className="panel"><h2>上下文与模态</h2>
        <Row title="最大历史轮数" hint={'默认 '+(service?.history_turns??'按上下文容量')}>
          <Select aria-label="最大历史轮数方式" value={d.history_turns==null?'auto':'fixed'}
            options={[{value:'auto',label:service?.history_turns==null?'按上下文容量':'服务默认 · '+service.history_turns},{value:'fixed',label:'指定轮数'}]}
            onChange={mode=>edit({history_turns:mode==='fixed'?effective.history_turns??0:null})}/>
        </Row>
        {d.history_turns!=null&&number('history_turns','指定最大历史轮数',0,1000)}
        <Row title="视频输入" hint={'默认 '+state(service?.video_input)+' · 仍需客户端授权摄像头'}><Switch aria-label="视频输入" checked={!!effective.video_input} onChange={video_input=>edit({video_input})}/></Row>
        <Row title="输出方式" hint={'默认 语音'+state(service?.output_audio)+' · 文本'+state(service?.output_text)}><div className="tools">语音<Switch aria-label="语音输出" checked={!!effective.output_audio} onChange={output_audio=>edit({output_audio})}/>文本<Switch aria-label="文本输出" checked={!!effective.output_text} onChange={output_text=>edit({output_text})}/></div></Row>
        {effective.output_audio===false&&effective.output_text===false&&<Alert type="error" message="至少启用一种输出方式"/>}
      </section>
      <section className="panel"><h2>客户端权限</h2>
        <Row title="允许客户端覆盖默认值" hint={'默认 '+state(service?.allow_override)}><Switch aria-label="允许客户端覆盖默认值" checked={effective.allow_override} onChange={allow_override=>edit({allow_override})}/></Row>
        <details><summary>参数优先级</summary><p>允许覆盖时，客户端会话参数优先于应用默认值，再使用推理服务默认值。服务端限制始终生效。</p></details>
      </section>
      <Button type="link" onClick={()=>edit({instructions:null,history_turns:null,overlap_policy:null,vad_mode:null,silence_ms:null,...(tuneSmartTurn?{smart_turn:undefined}:{}),output_audio:null,output_text:null,video_input:null,allow_override:undefined})}>恢复默认值</Button></div>
    </div>
  }
  function tools(){
    const list=grants.data!
    const term=toolQuery.trim().toLowerCase()
    const matching=term?list.tools.filter(t=>t.name.toLowerCase().includes(term)||t.server.toLowerCase().includes(term)):list.tools
    const pages=Math.max(1,Math.ceil(matching.length/MCP_TOOLS_PAGE_SIZE))
    const page=Math.min(toolPage,pages)
    const visible=matching.slice((page-1)*MCP_TOOLS_PAGE_SIZE,page*MCP_TOOLS_PAGE_SIZE)
    const selectedIds=new Set(selected)
    function search(value:string){setToolQuery(value);setToolPage(1)}
    function clear(){search('');toolSearch.current?.focus({preventScroll:true})}
    function turnPage(next:number){
      setToolPage(next)
      // Restore a useful focus target if the pressed paging button becomes disabled.
      if(next===1||next===pages)toolSearch.current?.focus({preventScroll:true})
    }
    return <div className="appSplit"><section className="panel cfgToolCatalog">
      <div className="title"><h2>MCP 工具</h2><small>已启用 {selected.length} / {list.tools.length}</small></div>
      {!list.executor_enabled&&<Notice>网关执行器未启用，当前仅保存授权。</Notice>}
      <Input ref={toolSearch} aria-label={TOOL_SEARCH} placeholder={TOOL_SEARCH}
        value={toolQuery} prefix={<Icon name="Search" size={16}/>}
        suffix={toolQuery?<Button type="text" size="small" aria-label="清除搜索"
          icon={<Icon name="X" size={16}/>} onClick={clear}/>:null}
        onChange={e=>search(e.target.value)}/>
      <div className="cfgToolResults" aria-label="当前页 MCP 工具">
        {visible.length?visible.map(t=><Row key={t.id} title={t.name} hint={t.server+(t.available?'':' · 不可用')}>
          <Switch aria-label={t.name} checked={selectedIds.has(t.id)}
            disabled={!selectedIds.has(t.id)&&(!t.available||selected.length>=32)}
            onChange={on=>change({tool_ids:on?[...selected,t.id]:selected.filter(v=>v!==t.id)})}/>
        </Row>):<Empty image={<Icon name="Inbox" size={24}/>} description={list.tools.length
          ?<b>没有匹配的工具</b>
          :<><b>暂无可用工具</b><small>请联系管理员注册 MCP。</small></>}>
          {!!list.tools.length&&<Button onClick={clear}>清除搜索</Button>}
        </Empty>}
      </div>
      <div className="title cfgToolPager" role="group" aria-label="工具分页">
        <small role="status">{term?`匹配 ${matching.length} / ${list.tools.length} 项`:`共 ${list.tools.length} 项`}</small>
        {pages>1&&<div className="tools">
          <Button disabled={page===1} onClick={()=>turnPage(page-1)}>上一页</Button>
          <span aria-label="当前页" aria-live="polite">{page} / {pages}</span>
          <Button disabled={page===pages} onClick={()=>turnPage(page+1)}>下一页</Button>
        </div>}
      </div>
    </section><section className="panel"><h2>调用限制</h2>
      {number('max_tool_rounds','最大调用轮数',1,5)}
      {number('tool_result_timeout_s','结果等待（秒）',1,120)}
      <Button type="link" onClick={()=>edit({max_tool_rounds:null,tool_result_timeout_s:null})}>恢复默认值</Button>
    </section></div>
  }
  const failure=defaults.isError||tab==='model'&&catalog.isError||tab==='tools'&&grants.isError
  const loading=!initial||tab==='model'&&!catalog.data||tab==='tools'&&!e2e&&!grants.data
  return <>
    {active&&(failure?<Alert type="error" message="配置读取失败" action={<Button onClick={()=>{void refresh();if(tab==='model')void catalog.refetch()}}>重试</Button>}/>:
      loading?<Spin/>:tab==='defaults'?conversation():tab==='tools'?(e2e?<Notice>当前端到端模型未开放 MCP/FC 工具。</Notice>:tools()):e2e?<section className="panel"><h2>模型配置</h2><div className="appSplit"><section className="panel appForm"><h3>原生端到端模型</h3><b>本地 / {catalog.data!.profiles['minicpm-o']?.models?.[0]??'型号未声明'}</b><div className="tools">{catalog.data!.profiles['minicpm-o']?.features.map(feature=><Tag key={feature}>{feature}</Tag>)}</div><dl><dt>模型来源</dt><dd>推理服务固定部署</dd><dt>输入</dt><dd>语音（PCM16 · 16 kHz）</dd><dt>输出</dt><dd>语音 + 模型文本</dd><dt>参数</dt><dd>沿用模型默认</dd></dl></section><section className="panel"><h3>音色</h3><dl><dt>默认音色</dt><dd>模型默认</dd><dt>参考音频</dt><dd>暂未开放</dd></dl></section></div></section>:<Pipeline view={initial!} app={app} session={session} draft={draft} change={change} spec={catalog.data!}/>)}
    {invalidNumber&&<Alert type="error" message="请检查历史轮数、静音等待和调用限制的取值范围"/>}
    {invalidSmartTurn&&tab!=='defaults'&&<Alert type="error" message="请检查会话配置中的轮次判停参数"/>}
    {error&&<Alert type="error" message={error}/>}
    {active&&stale&&!busy&&<Alert type="warning" message="配置版本已更新，请重新加载后编辑" action={<Button onClick={()=>{setPending(undefined);void refresh()}}>重新加载</Button>}/>}
    {pending&&<div className="panel cfgSave"><small>有未保存的修改 · 跨页保留草稿</small><div className="tools">
      <Button disabled={busy} onClick={()=>{setPending(undefined);setError('')}}>撤销修改</Button>
      <Button type="primary" disabled={!!stale||invalid||failure} loading={busy} onClick={()=>setConfirm(true)}>保存配置</Button></div></div>}
    <Dialog open={confirm} title="保存应用配置" onCancel={()=>setConfirm(false)} onOk={save} confirmLoading={busy} okText="确认保存">
      <p>将一并保存模型、会话和工具的修改。当前连接会断开，请在空闲时操作。</p>
    </Dialog>
  </>
}
