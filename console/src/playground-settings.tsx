import {useCallback,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Dialog,Input,Notice,Select,Spin} from './ui'
import {request} from './client'
import type {ApiResponse,Schema} from './api-contract'
import type {PlaygroundOverrides} from './call'
import {TTSParameters,type TTSChoice,type TTSValues} from './tts-settings'

type App=Schema['AppView']
type Defaults=Schema['SessionDefaults']
type Rule=Schema['ModelCatalog']['rules'][string]
type Keys='temperature'|'max_tokens'|'tts_speaker'
const keys:Keys[]=['temperature','max_tokens','tts_speaker']
const aliases={temperature:'Temperature',max_tokens:'最大输出',tts_speaker:'音色'}
const root='/api/me/apps'
const fieldNames=(value:PlaygroundOverrides):Keys[]=>keys.filter(key=>value[key]!=null)

function Editor({rules,baseline,initial,prompt,locked,tts,appTTS,onApply,onCancel}:{rules:Partial<Record<Keys,Rule>>;baseline:Defaults;
  initial:PlaygroundOverrides;prompt:string;locked:boolean;tts?:TTSChoice;appTTS?:TTSValues;
  onApply:(patch:PlaygroundOverrides,prompt:string)=>void;onCancel:()=>void}) {
  const [values,set]=useState<Record<Keys,string>>({temperature:String(initial.temperature??''),max_tokens:String(initial.max_tokens??''),tts_speaker:initial.tts_speaker??''})
  const [instructions,setInstructions]=useState(prompt)
  const [overlap,setOverlap]=useState<Defaults['overlap_policy']>(initial.overlap_policy)
  const [invalid,setInvalid]=useState<string>()
  const [ttsDraft,setTTS]=useState<TTSValues>(initial.tts_parameters??{})
  const [ttsInvalid,setTTSInvalid]=useState(false)
  const changeTTS=useCallback((values:TTSValues,invalid:boolean)=>{setTTS(values);setTTSInvalid(invalid)},[])
  function apply(){
    const output:PlaygroundOverrides=overlap?{overlap_policy:overlap}:{}
    for(const key of keys){
      if(key==='tts_speaker'&&tts)continue
      const rule=rules[key], value=values[key].trim()
      if(!rule||!value)continue
      if(key==='tts_speaker'){
        if(value.length>(rule.length??128)){setInvalid('请检查音色名称长度。');return}
        output.tts_speaker=value
        continue
      }
      const n=Number(value)
      if(!Number.isFinite(n)||n<(rule.min??0)||n>(rule.max??(key==='temperature'?2:32768))||
         (key==='max_tokens'&&!Number.isInteger(n))||rule.exclude?.includes(n)){
        setInvalid('请检查'+aliases[key]+'的取值范围。')
        return
      }
      output[key]=n
    }
    if(tts&&Object.keys(ttsDraft).length)output.tts_parameters=ttsDraft
    onApply(output,instructions)
  }
  return <div className="appForm pgOverrideFields">
    <small>留空沿用已保存配置。调整仅用于下一次调试连接，不修改应用默认值。</small>
    {keys.filter(key=>key!=='tts_speaker'||!tts).map(key=>{
      const rule=rules[key],missing=!rule
      return <label key={key}>{aliases[key]}{missing?<small>当前模型未声明支持此参数，保持原值。</small>:
        <Input aria-label={'调试'+aliases[key]} value={values[key]} disabled={locked}
          type={key==='tts_speaker'?'text':'number'} min={rule.min??undefined} max={rule.max??undefined} step={rule.step??undefined}
          maxLength={key==='tts_speaker'?rule.length??128:undefined} placeholder={baseline[key]==null?'服务默认':String(baseline[key])}
          onChange={e=>{set({...values,[key]:e.target.value});setInvalid(undefined)}}/>}</label>
    })}
    {tts&&<details><summary>语音合成 · {tts.model_id}</summary>
      <TTSParameters model={tts} values={initial.tts_parameters??{}} inherited={appTTS} onDraft={changeTTS}/></details>}
    <label>打断策略<Select aria-label="调试打断策略" allowClear value={overlap??undefined} onChange={setOverlap}
      placeholder={baseline.overlap_policy==='listen_only'?'播放期间聆听':baseline.overlap_policy==='barge_in_on_speech'?'允许打断':'服务默认'}
      options={[{value:'barge_in_on_speech',label:'允许打断'},{value:'listen_only',label:'播放期间聆听'}]}/><small>仅适用于语音调试。</small></label>
    <label>临时系统提示词<Input.TextArea value={instructions} disabled={locked} rows={3} maxLength={8000}
      placeholder={baseline.instructions??'使用服务默认提示词'} onChange={e=>setInstructions(e.target.value)}/></label>
    {invalid&&<Alert type="error" message={invalid}/>}
    <div className="tools pgOverrideActions"><Button onClick={onCancel}>取消</Button><Button type="primary" disabled={locked||ttsInvalid} onClick={apply}>应用</Button></div>
  </div>
}

export function PlaygroundOverrideDialog({app,userId,open,baseline,initial,prompt,onClose,onApply}:{app:App;userId:number|string;open:boolean;baseline:Defaults;
  initial:PlaygroundOverrides;prompt:string;onClose:()=>void;onApply:(value:PlaygroundOverrides,prompt:string)=>void}) {
  const schema=useQuery({queryKey:['pg-model-schema',userId],enabled:open,queryFn:()=>request<Schema['ModelCatalog']>(root+'/model-schema')})
  const choices=useQuery({queryKey:['available-api-models',userId],enabled:open&&app.model==='cascade-api',
    queryFn:()=>request<Schema['ApiModelChoice'][]>(root+'/available-api-models')})
  const tts=useQuery({queryKey:['available-api-tts-models',userId],enabled:open&&Boolean(app.tts_model_id),
    queryFn:()=>request<TTSChoice[]>(root+'/available-api-tts-models')})
  const catalog=schema.data
  const selected=choices.data?.find(r=>r.id===app.provider_model_id)
  const profile=app.model==='cascade-api'?selected?.profile:catalog?.profiles[app.model]
  const rules:Partial<Record<Keys,Rule>>={}
  for(const key of keys){
    const source=key==='tts_speaker'?catalog?.profiles.tts:profile
    if(source?.parameters.includes(key)){
      const rule=source.overrides?.[key]??catalog?.rules[key]
      if(rule)rules[key]=rule
    }
  }
  const ttsModel=tts.data?.find(item=>item.id===app.tts_model_id)
  const loading=schema.isPending||(app.model==='cascade-api'&&choices.isPending)||(Boolean(app.tts_model_id)&&tts.isPending)
  const unavailable=schema.isError||(app.model==='cascade-api'&&choices.isError)||(Boolean(app.tts_model_id)&&!ttsModel)
  const locked=!baseline.allow_override
  return <Dialog title="调整会话参数" open={open} footer={null} onCancel={onClose}>{loading?<Spin/>:unavailable?
    <Alert type="error" message="无法确认当前模型支持的参数，暂不应用覆盖。" action={<Button onClick={()=>{void schema.refetch();if(app.model==='cascade-api')void choices.refetch();if(app.tts_model_id)void tts.refetch()}}>重试</Button>}/>:
    locked?<Notice>应用已禁止客户端覆盖，继续使用已保存配置。</Notice>:
    <Editor rules={rules} baseline={baseline} initial={{...Object.fromEntries(fieldNames(initial).filter(key=>rules[key]).map(key=>[key,initial[key]])),overlap_policy:initial.overlap_policy,tts_parameters:initial.tts_parameters}}
      prompt={prompt} locked={locked} tts={ttsModel} appTTS={app.tts_parameters} onApply={onApply} onCancel={onClose}/>}</Dialog>
}

export function usePlaygroundToolGrants(id:string|undefined,userId:number|string) {
  return useQuery({queryKey:['app-mcp',userId,id],enabled:Boolean(id),
    queryFn:()=>request<ApiResponse<'/api/me/apps/{aid}/mcp'>>(root+'/'+id+'/mcp'),refetchInterval:30000})
}
