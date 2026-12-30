import {immediateInterruptLabel} from './interruption-labels'
import {Fragment,useCallback,useRef,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Dialog,Input,Notice,OverrideControl,Select,Spin} from './ui'
import {request} from './client'
import type {ApiResponse,Schema} from './api-contract'
import type {PlaygroundOverrides,TurnOverride} from './call'
import {SmartTurnSettings,smartTurnIssue} from './smart-turn-settings'
import {TTSParameters,useTtsCatalog,type TTSChoice,type TTSValues} from './tts-settings'
import {findLlmChoice,useLlmCatalog} from './llm-catalog'
import {LocalTtsFields,localTtsReferenceSpeaker} from './local-tts-fields'
import {effectiveSampling} from './inference-parameters'
import {modelName,localModel,localModelId,useLocalModels} from './model-display'

type App=Schema['AppView']
type Defaults=Schema['SessionDefaults']
type View=Schema['DefaultsView']
type Rule=Schema['ModelCatalog']['rules'][string]
type Keys='temperature'|'max_tokens'
const keys:Keys[]=['temperature','max_tokens']
const aliases={temperature:'Temperature',max_tokens:'最大输出'}
const root='/api/me/apps'
const fieldNames=(value:PlaygroundOverrides):Keys[]=>keys.filter(key=>value[key]!=null)

export function turnPreview(view?: View,baseline?:Defaults,override?:TurnOverride){
  if(override){
    const p=override.parameters
    if(p.type==='server_vad')return {mode:'VAD',preset:p.silence_duration_ms+' ms',detail:'结束静音时长：'+p.silence_duration_ms+' ms'}
    const names={fast:'更快',balanced:'均衡',patient:'更耐心',custom:'自定义'}
    return {mode:'语义VAD',preset:names[override.preset??'custom'],detail:'首次静音 '+p.candidate_silence_ms+' ms / 最大静音 '+p.max_silence_ms+' ms / 完成概率 '+p.completion_threshold}
  }
  if(!baseline||!view)return {mode:'服务默认'}
  const mode=baseline.vad_mode==='server_vad'?'VAD':baseline.vad_mode==='semantic_vad'?'语义VAD':'服务默认'
  if(baseline.vad_mode==='server_vad')return {mode,preset:baseline.silence_ms!=null?baseline.silence_ms+' ms':undefined,detail:baseline.silence_ms!=null?'结束静音时长：'+baseline.silence_ms+' ms':'由推理服务决定'}
  if(baseline.vad_mode!=='semantic_vad')return {mode}
  const labels={fast:'更快',balanced:'均衡',patient:'更耐心',custom:'自定义'}
  const saved=baseline.smart_turn?view.smart_turn_saved_parameters:view.smart_turn_legacy
  const setting=baseline.smart_turn
  const preset=setting?labels[setting.preset]+(setting.preset!=='custom'&&setting.preset_version==null?'（原设置）':''):'未设置档位'
  return {mode,preset,detail:saved?'首次静音 '+saved.candidate_silence_ms+' ms / 最大静音 '+saved.max_silence_ms+' ms / 完成概率 '+saved.completion_threshold:'轮次参数由推理服务决定'}
}
const advancedKeys=['top_p','top_k','min_p','presence_penalty','repetition_penalty'] as const

function Editor({cascade,rules,baseline,preferences,profile,initial,locked,tts,localTTS,referenceSpeaker,appTTS,supportsInstructions,semantic,textOnly,onApply,onCancel}:{cascade:boolean;rules:Partial<Record<Keys,Rule>>;baseline:Defaults;preferences?:View;
  profile?:Schema['ModelProfile']|null;initial:PlaygroundOverrides;locked:boolean;tts?:TTSChoice;localTTS?:string;referenceSpeaker?:string;supportsInstructions:boolean;appTTS?:TTSValues;
  semantic:boolean;textOnly:boolean;
  onApply:(patch:PlaygroundOverrides)=>void;onCancel:()=>void}) {
  const generation=useRef<HTMLDetailsElement>(null)
  const turn=turnPreview(preferences,baseline)
  // These view fields describe the configured route, not the selected interruption strategy.
  // The actual detector must still confirm the temporary values on connection.
  const turnAvailable=Boolean(preferences?.smart_turn_presets&&preferences.semantic_interrupt_supported===true)
  const presets=preferences?.smart_turn_presets
  const [turnOverride,setTurnOverride]=useState<TurnOverride|undefined>(initial.turn)
  const turnDrafts=useRef<Partial<Record<'server_vad'|'semantic_vad',TurnOverride>>>(initial.turn?{[initial.turn.parameters.type]:initial.turn}:{})
  function changeTurn(value?:TurnOverride){
    if(value)turnDrafts.current[value.parameters.type]=value
    else turnDrafts.current={}
    setTurnOverride(value)
  }
  const mode=turnOverride?.parameters.type??baseline.vad_mode??undefined
  const smart=turnOverride?.parameters.type==='semantic_vad'?
    {preset:turnOverride.preset??'custom',parameters:turnOverride.parameters} as Schema['SmartTurnOverride']:baseline.smart_turn
  const smartIssue=turnOverride?.parameters.type==='semantic_vad'?
    smartTurnIssue({preset:'custom',parameters:turnOverride.parameters}):undefined
  const silence=turnOverride?.parameters.type==='server_vad'?turnOverride.parameters.silence_duration_ms:baseline.silence_ms
  const silenceInvalid=turnOverride?.parameters.type==='server_vad'&&(!Number.isInteger(silence)||Number(silence)<32||Number(silence)>8000)
  function chooseMode(value:'server_vad'|'semantic_vad'){
    if(value===mode)return
    if(turnDrafts.current[value]){setTurnOverride(turnDrafts.current[value]);return}
    if(value===baseline.vad_mode){setTurnOverride(undefined);return}
    if(value==='server_vad')changeTurn({parameters:{type:value,silence_duration_ms:baseline.silence_ms??500}})
    else if(presets)changeTurn({preset:'balanced',parameters:{type:value,...presets.balanced}})
  }
  function chooseSmart(value?:Schema['SmartTurnOverride']){
    if(!value||!presets)return
    const params=value.preset==='custom'?value.parameters:presets[value.preset]
    if(params)changeTurn({preset:value.preset,parameters:{type:'semantic_vad',...params}})
  }
  const supportedKeys=keys.filter(key=>rules[key])
  const advanced=advancedKeys.filter(key=>profile?.parameters.includes(key))
  const [values,set]=useState<Partial<Record<Keys,number>>>({temperature:initial.temperature,max_tokens:initial.max_tokens})
  const savedOverlap=initial.overlap_policy==='semantic_interrupt'&&!semantic?undefined:initial.overlap_policy
  const [overlap,setOverlap]=useState<PlaygroundOverrides['overlap_policy']>(savedOverlap??baseline.overlap_policy??undefined)
  const [speaker,setSpeaker]=useState(initial.tts_speaker??undefined)
  const [instruct,setInstruct]=useState(initial.tts_instruct??undefined)
  const [invalid,setInvalid]=useState<string>()
  const [ttsDraft,setTTS]=useState<TTSValues>(initial.tts_parameters??{})
  const [ttsReset,setTTSReset]=useState(0)
  const [ttsInvalid,setTTSInvalid]=useState(false)
  const changeTTS=useCallback((values:TTSValues,invalid:boolean)=>{setTTS(values);setTTSInvalid(invalid)},[])
  function restore(){
    set({})
    setOverlap(baseline.overlap_policy??undefined)
    changeTurn(undefined)
    setSpeaker(undefined)
    setInstruct(undefined)
    setTTS({})
    setTTSReset(value=>value+1)
    setInvalid(undefined)
  }

  function apply(){
    if(!textOnly&&turnAvailable&&(smartIssue||silenceInvalid)){setInvalid(smartIssue??'结束静音时长须为 32–8000 ms 的整数。');return}
    const output:PlaygroundOverrides=overlap&&overlap!==baseline.overlap_policy?{overlap_policy:overlap}:{}
    if(turnOverride&&(textOnly||turnAvailable))output.turn=turnOverride
    for(const key of keys){
      const rule=rules[key], n=values[key]
      if(!rule||n===undefined)continue
      if(!Number.isFinite(n)||n<(rule.min??0)||n>(rule.max??(key==='temperature'?2:32768))||
         (key==='max_tokens'&&!Number.isInteger(n))||rule.exclude?.includes(n)){
        if(generation.current)generation.current.open=true
        setInvalid('请检查'+aliases[key]+'的取值范围。')
        return
      }
      output[key]=n
    }
    if(tts&&Object.keys(ttsDraft).length)output.tts_parameters=ttsDraft
    if(!tts&&speaker!==undefined)output.tts_speaker=speaker
    if(!tts&&instruct?.trim())output.tts_instruct=instruct
    onApply(output)
  }
  return <div className="appForm pgOverrideFields">
    <small>只用于下次调试连接，不改应用默认值。</small>
    <label>打断策略<Select aria-label="调试打断策略" virtual={false} allowClear disabled={locked||textOnly&&!cascade}
      value={overlap} placeholder="沿用应用配置" onChange={setOverlap}
      options={[{value:'barge_in_on_speech',label:immediateInterruptLabel},
        ...(semantic?[{value:'semantic_interrupt',label:'语义打断'}]:[]),
        {value:'listen_only',label:'播放期间聆听'}]}/><small>{textOnly&&!cascade?'不适用':textOnly?'文字输入按所选策略处理，无需开启麦克风。':'文字和语音输入共用打断策略。'}</small></label>
    {!textOnly&&(turnAvailable&&presets?<div className="pgSettingsSection pgAdvancedBody">
      <label>轮次检测<Select aria-label="调试轮次检测" virtual={false} value={mode} placeholder="沿用应用配置"
        options={[{value:'server_vad',label:'VAD'},{value:'semantic_vad',label:'语义VAD'}]} onChange={chooseMode}/></label>
      {mode==='server_vad'&&<label>结束静音时长（ms）<Input aria-label="调试结束静音时长" type="number" min={32} max={8000} step={1}
        value={silence!=null&&Number.isFinite(silence)?silence:''} placeholder="由推理服务决定"
        onChange={e=>changeTurn({parameters:{type:'server_vad',silence_duration_ms:e.target.valueAsNumber}})}/></label>}
      {mode==='semantic_vad'&&<SmartTurnSettings presets={presets}
        value={turnOverride?.parameters.type==='semantic_vad'&&turnOverride.preset!=='custom'?{preset:turnOverride.preset??'custom',preset_version:'console_v1'}:smart}
        saved={turnOverride?undefined:preferences?.smart_turn_saved_parameters} legacy={preferences?.smart_turn_legacy}
        onChange={chooseSmart}/>}
      <small>{turnOverride?'临时调整 · 下次连接生效':'应用配置'}</small>
      {turnOverride&&<Button type="link" onClick={()=>{changeTurn(undefined);setInvalid(undefined)}}>恢复应用轮次设置</Button>}
    </div>:<details className="pgSettingsSection"><summary>应用轮次参数</summary><small>{turn.mode}{turn.preset?' · '+turn.preset:''}{turn.detail?'：'+turn.detail:''}</small><small>当前路由未确认支持临时轮次调整。</small></details>)}
    <details className="pgSettingsSection" ref={generation}><summary>生成与上下文 <small>{supportedKeys.map(key=>values[key]??baseline[key]??'服务默认').join(' / ')}{rules.max_tokens?' tokens':''}</small></summary>
      <div className="pgAdvancedBody">
        <div className="pgSamplingFields">{supportedKeys.map(key=>{const rule=rules[key]!;return <label key={key}>{key==='max_tokens'?'最大输出 Token':aliases[key]}
          <OverrideControl label={'调试'+aliases[key]} switchLabel={'自定义调试'+aliases[key]} value={values[key]} locked={locked}
            rule={{kind:'number',default:baseline[key]??rule.default,min:rule.min,max:rule.max,step:rule.step}}
            onChange={value=>{set({...values,[key]:value as number|undefined});setInvalid(undefined)}}/></label>})}</div>
        {advanced.length>0&&<details className="pgSettingsSection"><summary>高级采样</summary><dl>{advanced.map(key=><Fragment key={key}><dt>{({top_p:'Top P',top_k:'Top K',min_p:'Min P',presence_penalty:'Presence Penalty',repetition_penalty:'Repetition Penalty'})[key]}</dt><dd>{baseline[key]??'服务默认'}</dd></Fragment>)}</dl></details>}
        <dl><dt>最大历史轮数</dt><dd>{baseline.history_turns??'按上下文容量'}</dd></dl>
      </div>
    </details>
    <details className="pgSettingsSection"><summary>语音合成 <small>{tts?modelName(tts)+' · '+String(ttsDraft.voice??appTTS?.voice??tts.default_voice??'模型默认'):(localTTS??'本地 TTS')+' · '+(speaker??baseline.tts_speaker??referenceSpeaker??'服务默认')}</small></summary>
      <div className="pgAdvancedBody">{tts?<TTSParameters key={ttsReset} model={tts} values={ttsDraft} inherited={appTTS} onDraft={changeTTS} groupAdvanced/>:
      <LocalTtsFields supportsInstructions={supportsInstructions} speaker={speaker} instruct={instruct} inheritedSpeaker={baseline.tts_speaker??referenceSpeaker} inheritedInstruct={baseline.tts_instruct} onSpeaker={setSpeaker} onInstruct={setInstruct}/>}</div></details>
    {invalid&&<Alert type="error" message={invalid}/>}
    <div className="tools pgOverrideActions"><Button type="link" onClick={restore}>恢复本弹窗默认</Button><Button onClick={onCancel}>取消</Button><Button type="primary" disabled={locked||ttsInvalid||(!tts&&!supportsInstructions&&!!instruct?.trim())} onClick={apply}>应用</Button></div>
  </div>
}

export function PlaygroundOverrideDialog({app,userId,open,baseline,semanticSupported,initial,preferences,textOnly,onClose,onApply}:{app:App;userId:number|string;open:boolean;baseline:Defaults;semanticSupported:boolean;
  initial:PlaygroundOverrides;preferences?:View;textOnly:boolean;onClose:()=>void;onApply:(value:PlaygroundOverrides)=>void}) {
  const schema=useQuery({queryKey:['pg-model-schema',userId],enabled:open,queryFn:()=>request<Schema['ModelCatalog']>(root+'/model-schema')})
  const cascade=app.model==='cascade'
  const choices=useLlmCatalog(userId,open&&cascade)
  const tts=useTtsCatalog(userId,open&&Boolean(app.tts_model_id),app.tts_model_id?app.id:undefined)
  const inventory=useLocalModels(userId,open).data
  const catalog=schema.data
  const selected=findLlmChoice(choices.choices,app.provider_model_id??null,!!(app.asr_model_id||app.tts_model_id))
  const configuredProfile=cascade?selected?.profile:catalog?.profiles[app.model]
  const profile=configuredProfile?effectiveSampling(configuredProfile,baseline):undefined
  const rules:Partial<Record<Keys,Rule>>={}
  for(const key of keys){
    const source=profile
    if(source?.parameters.includes(key)){
      const rule=source.overrides?.[key]??catalog?.rules[key]
      if(rule)rules[key]=rule
    }
  }
  const ttsModel=tts.data?.find(item=>item.id===app.tts_model_id)
  const loading=schema.isPending||(cascade&&choices.isPending)||(Boolean(app.tts_model_id)&&tts.isPending)
  const unavailable=schema.isError||(cascade&&!selected)||(Boolean(app.tts_model_id)&&!ttsModel)
  const locked=!baseline.allow_override
  // The Gateway gates API ASR audio on actual route and semantic-support ACKs.
  const semantic=cascade&&semanticSupported
  return <Dialog title="调整会话参数" open={open} footer={null} onCancel={onClose}>{!open?null:loading?<Spin/>:unavailable?
    <Alert type="error" message="无法确认当前模型支持的参数，暂不应用覆盖。" action={<Button onClick={()=>{void schema.refetch();if(cascade)void choices.refetch();if(app.tts_model_id)void tts.refetch()}}>重试</Button>}/>:
    locked?<Notice>应用已禁止客户端覆盖，继续使用已保存配置。</Notice>:
    <Editor cascade={cascade} rules={rules} baseline={baseline} initial={{...Object.fromEntries(fieldNames(initial).filter(key=>rules[key]).map(key=>[key,initial[key]])),overlap_policy:initial.overlap_policy,turn:initial.turn,tts_speaker:initial.tts_speaker,tts_instruct:initial.tts_instruct,tts_parameters:initial.tts_parameters}}
      preferences={preferences} profile={profile} textOnly={textOnly} locked={locked} tts={ttsModel} localTTS={localModel(inventory,app,'tts')} referenceSpeaker={localTtsReferenceSpeaker(catalog?.local_tts_default_voices,localModelId(inventory,app,'tts'))} appTTS={app.tts_parameters} supportsInstructions={(catalog?.profiles[cascade?"cascade_tts":"tts"]??catalog?.profiles.tts)?.parameters.includes("tts_instruct")??true} semantic={semantic}
      onApply={onApply} onCancel={onClose}/>}</Dialog>
}

export function usePlaygroundToolGrants(id:string|undefined,userId:number|string) {
  return useQuery({queryKey:['app-mcp',userId,id],enabled:Boolean(id),
    queryFn:()=>request<ApiResponse<'/api/me/apps/{aid}/mcp'>>(root+'/'+id+'/mcp'),refetchInterval:30000})
}
