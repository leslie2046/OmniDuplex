import {useCallback,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Dialog,Input,Notice,Select,Slider,Spin} from './ui'
import {request} from './client'
import type {ApiResponse,Schema} from './api-contract'
import type {PlaygroundOverrides} from './call'
import {TTSParameters,useTtsCatalog,type TTSChoice,type TTSValues} from './tts-settings'
import {findLlmChoice,useLlmCatalog} from './llm-catalog'
import {LocalTtsFields,localTtsPrompt} from './local-tts-fields'

type App=Schema['AppView']
type Defaults=Schema['SessionDefaults']
type Rule=Schema['ModelCatalog']['rules'][string]
type Keys='temperature'|'max_tokens'
const keys:Keys[]=['temperature','max_tokens']
const aliases={temperature:'Temperature',max_tokens:'最大输出'}
const root='/api/me/apps'
const fieldNames=(value:PlaygroundOverrides):Keys[]=>keys.filter(key=>value[key]!=null)

function Editor({rules,baseline,initial,prompt,locked,tts,appTTS,semantic,onApply,onCancel}:{rules:Partial<Record<Keys,Rule>>;baseline:Defaults;
  initial:PlaygroundOverrides;prompt:string;locked:boolean;tts?:TTSChoice;appTTS?:TTSValues;
  semantic:boolean;
  onApply:(patch:PlaygroundOverrides,prompt:string)=>void;onCancel:()=>void}) {
  const [values,set]=useState<Record<Keys,string>>({
    temperature:String(initial.temperature??baseline.temperature??''),max_tokens:String(initial.max_tokens??baseline.max_tokens??''),
  })
  const [instructions,setInstructions]=useState(prompt||baseline.instructions||'')
  const savedOverlap=initial.overlap_policy==='semantic_interrupt'&&!semantic?undefined:initial.overlap_policy
  const [overlap,setOverlap]=useState<PlaygroundOverrides['overlap_policy']>(savedOverlap??baseline.overlap_policy??undefined)
  const [duckVolume,setDuckVolume]=useState(initial.duck_volume??30)
  const [speaker,setSpeaker]=useState(initial.tts_speaker??baseline.tts_speaker??undefined)
  const defaultInstruct=localTtsPrompt(baseline.tts_instruct)
  const [instruct,setInstruct]=useState(()=>initial.tts_instruct?.trim()?initial.tts_instruct:defaultInstruct)
  const [invalid,setInvalid]=useState<string>()
  const [ttsDraft,setTTS]=useState<TTSValues>(initial.tts_parameters??{})
  const [ttsReset,setTTSReset]=useState(0)
  const [ttsInvalid,setTTSInvalid]=useState(false)
  const changeTTS=useCallback((values:TTSValues,invalid:boolean)=>{setTTS(values);setTTSInvalid(invalid)},[])
  function restore(){
    set({temperature:String(baseline.temperature??''),max_tokens:String(baseline.max_tokens??'')})
    setInstructions(baseline.instructions??'')
    setOverlap(baseline.overlap_policy??undefined)
    setDuckVolume(30)
    setSpeaker(baseline.tts_speaker??undefined)
    setInstruct(defaultInstruct)
    setTTS({})
    setTTSReset(value=>value+1)
    setInvalid(undefined)
  }

  function apply(){
    const output:PlaygroundOverrides=overlap&&overlap!==baseline.overlap_policy?{overlap_policy:overlap}:{}
    if(overlap==='semantic_interrupt'&&semantic)output.duck_volume=duckVolume
    for(const key of keys){
      const rule=rules[key], value=values[key].trim()
      if(!rule||!value)continue
      const n=Number(value)
      if(!Number.isFinite(n)||n<(rule.min??0)||n>(rule.max??(key==='temperature'?2:32768))||
         (key==='max_tokens'&&!Number.isInteger(n))||rule.exclude?.includes(n)){
        setInvalid('请检查'+aliases[key]+'的取值范围。')
        return
      }
      if(n!==baseline[key])output[key]=n
    }
    if(tts&&Object.keys(ttsDraft).length)output.tts_parameters=ttsDraft
    if(!tts&&speaker&&speaker!==baseline.tts_speaker)output.tts_speaker=speaker
    const ttsPrompt=instruct.trim()?instruct:defaultInstruct
    if(!tts&&ttsPrompt!==baseline.tts_instruct)output.tts_instruct=ttsPrompt
    onApply(output,instructions===baseline.instructions?'':instructions)
  }
  return <div className="appForm pgOverrideFields">
    <small>当前值已填入。调整仅用于下次调试连接。</small>
    {keys.map(key=>{
      const rule=rules[key]
      return <label key={key}>{aliases[key]}{!rule?<small>当前模型未声明支持此参数，保持原值。</small>:
        <Input aria-label={'调试'+aliases[key]} value={values[key]} disabled={locked} type="number"
          min={rule.min??undefined} max={rule.max??undefined} step={rule.step??undefined}
          onChange={e=>{set({...values,[key]:e.target.value});setInvalid(undefined)}}/>}</label>
    })}
    <label>打断策略<Select aria-label="调试打断策略" virtual={false} allowClear
      value={overlap} placeholder="沿用应用配置" onChange={setOverlap}
      options={[{value:'barge_in_on_speech',label:'立即打断'},
        ...(semantic?[{value:'semantic_interrupt',label:'语义打断'}]:[]),
        {value:'listen_only',label:'播放期间聆听'}]}/><small>仅适用于语音调试。</small></label>
    {overlap==='semantic_interrupt'&&semantic&&<div>
      <label htmlFor="pg-duck-volume">降低音量至 {duckVolume}%</label>
      <Slider id="pg-duck-volume" ariaLabelForHandle="降低音量至" min={0} max={100} value={duckVolume} onChange={setDuckVolume}/>
      <small>检测到你开口时先降低正在播放的音量；服务确认需要接话才停止旧回复。</small>
    </div>}
    <label>系统提示词<Input.TextArea value={instructions} disabled={locked} rows={3} maxLength={8000}
      onChange={e=>setInstructions(e.target.value)}/></label>
    {tts?<details><summary>语音合成 · {tts.model_id}</summary>
      <TTSParameters key={ttsReset} model={tts} values={ttsDraft} inherited={appTTS} onDraft={changeTTS}/></details>:
      <><h3>语音合成 · 本地 TTS</h3><LocalTtsFields speaker={speaker} instruct={instruct} onSpeaker={setSpeaker} onInstruct={setInstruct}/></>}
    {invalid&&<Alert type="error" message={invalid}/>}
    <div className="tools pgOverrideActions"><Button type="link" onClick={restore}>恢复应用配置</Button><Button onClick={onCancel}>取消</Button><Button type="primary" disabled={locked||ttsInvalid} onClick={apply}>应用</Button></div>
  </div>
}

export function PlaygroundOverrideDialog({app,userId,open,baseline,initial,prompt,onClose,onApply}:{app:App;userId:number|string;open:boolean;baseline:Defaults;
  initial:PlaygroundOverrides;prompt:string;onClose:()=>void;onApply:(value:PlaygroundOverrides,prompt:string)=>void}) {
  const schema=useQuery({queryKey:['pg-model-schema',userId],enabled:open,queryFn:()=>request<Schema['ModelCatalog']>(root+'/model-schema')})
  const cascade=app.model==='cascade'
  const choices=useLlmCatalog(userId,open&&cascade)
  const tts=useTtsCatalog(userId,open&&Boolean(app.tts_model_id),app.tts_model_id?app.id:undefined)
  const catalog=schema.data
  const selected=findLlmChoice(choices.choices,app.provider_model_id??null,!!(app.asr_model_id||app.tts_model_id))
  const profile=cascade?selected?.profile:catalog?.profiles[app.model]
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
  const semantic=cascade&&baseline.output_audio!==false
  return <Dialog title="调整会话参数" open={open} footer={null} onCancel={onClose}>{loading?<Spin/>:unavailable?
    <Alert type="error" message="无法确认当前模型支持的参数，暂不应用覆盖。" action={<Button onClick={()=>{void schema.refetch();if(cascade)void choices.refetch();if(app.tts_model_id)void tts.refetch()}}>重试</Button>}/>:
    locked?<Notice>应用已禁止客户端覆盖，继续使用已保存配置。</Notice>:
    <Editor rules={rules} baseline={baseline} initial={{...Object.fromEntries(fieldNames(initial).filter(key=>rules[key]).map(key=>[key,initial[key]])),overlap_policy:initial.overlap_policy,duck_volume:initial.duck_volume,tts_speaker:initial.tts_speaker,tts_instruct:initial.tts_instruct,tts_parameters:initial.tts_parameters}}
      prompt={prompt} locked={locked} tts={ttsModel} appTTS={app.tts_parameters} semantic={semantic}
      onApply={onApply} onCancel={onClose}/>}</Dialog>
}

export function usePlaygroundToolGrants(id:string|undefined,userId:number|string) {
  return useQuery({queryKey:['app-mcp',userId,id],enabled:Boolean(id),
    queryFn:()=>request<ApiResponse<'/api/me/apps/{aid}/mcp'>>(root+'/'+id+'/mcp'),refetchInterval:30000})
}
