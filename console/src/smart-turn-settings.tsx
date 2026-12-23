import {useRef} from 'react'
import {Input,Select} from './ui'
import type {Schema} from './api-contract'

type Settings=Schema['SmartTurnOverride']
type Params=Schema['SmartTurnParameters']
type Mode=Settings['preset']
type Presets=NonNullable<Schema['DefaultsView']['smart_turn_presets']>
type Field=keyof Params

const options:{value:Mode;label:string}[]=[
  {value:'fast',label:'更快'},{value:'balanced',label:'均衡'},
  {value:'patient',label:'更耐心'},{value:'custom',label:'自定义'}
]
const emptyParameters=():Params=>({candidate_silence_ms:NaN,max_silence_ms:NaN,completion_threshold:NaN})
const fields:{key:Field;label:string;unit:string;hint:string;bounds:[number,number]}[]=[
  {key:'candidate_silence_ms',label:'首次静音阈值',unit:'ms',bounds:[32,8000],
    hint:'连续静音达到这个时长时，才由 Smart Turn 判断用户是否说完。'},
  {key:'max_silence_ms',label:'最大静音等待',unit:'ms',bounds:[32,30000],
    hint:'从同一次停顿开始计时；即使未判定完成，到上限也提交。不得小于首次阈值。'},
  {key:'completion_threshold',label:'完成概率阈值',unit:'0–1',bounds:[0,1],
    hint:'越高越保守，必须大于 0。这不是 VAD 的人声概率阈值。'}
]
export function smartTurnIssue(settings?:Settings|null):string|undefined {
  if(settings?.preset!=='custom')return
  const values=settings.parameters
  if(!values)return '请填写三个自定义参数。'
  const {candidate_silence_ms:first,max_silence_ms:max,completion_threshold:p}=values
  if(!Number.isInteger(first)||first<32||first>8000)return '首次静音阈值须为 32–8000 ms 的整数。'
  if(!Number.isInteger(max)||max<first||max>30000)return '最大静音等待不能小于首次阈值，且不能超过 30000 ms。'
  if(!Number.isFinite(p)||p<=0||p>1)return '完成概率阈值须大于 0 且不超过 1。'
}

const consolePresetVersion='console_v1' satisfies NonNullable<Settings['preset_version']>
export function SmartTurnSettings({presets,legacy,saved,value,onChange}:{
  presets:Presets;legacy?:Params|null;saved?:Params|null;value?:Settings|null;onChange:(value?:Settings)=>void
}){
  const details=useRef<HTMLDetailsElement>(null)
  const mode=value?.preset
  const keepsOldPreset=!!mode&&mode!=='custom'&&!value?.preset_version&&!!saved&&
    fields.some(({key})=>saved[key]!==presets[mode][key])
  const oldLabel=keepsOldPreset?options.find(option=>option.value===mode)?.label:undefined
  const resolved=!mode?legacy:mode==='custom'?value?.parameters:keepsOldPreset?saved:presets[mode]
  const error=smartTurnIssue(value)
  function select(next:Mode){
    if(next===mode&&!keepsOldPreset)return
    if(next==='custom'){
      onChange({preset:next,parameters:{...(resolved??emptyParameters())}})
      if(details.current)details.current.open=true
    }else onChange({preset:next,preset_version:consolePresetVersion})
  }
  function edit(key:Field,next:number){
    const base=resolved??emptyParameters()
    if(Object.is(base[key],next))return
    onChange({preset:'custom',parameters:{...base,[key]:next}})
  }
  return <div className="cfgSmartTurn">
    <label>轮次判停档位<Select<Mode> aria-label="轮次判停档位" virtual={false} value={keepsOldPreset?undefined:mode}
      placeholder={oldLabel?oldLabel+'（原设置）':'未设置档位'} options={options} onChange={select}/></label>
    {keepsOldPreset&&<small>当前保留旧参数；重新选择「{oldLabel}」并保存后，才使用新档位参数。</small>}
    <details ref={details} className="cfgSmartAdvanced">
      <summary>轮次判停参数</summary>
      {fields.map(f=><label key={f.key}>{f.label}（{f.unit}）
        <Input aria-describedby={'smart-description-'+f.key} type="number" min={f.bounds[0]} max={f.bounds[1]}
          inputMode={f.unit==='ms'?'numeric':'decimal'} step={f.unit==='ms'?'1':'any'}
          placeholder={!mode&&!legacy?'由推理服务决定':undefined}
          value={resolved&&Number.isFinite(resolved[f.key])?resolved[f.key]:''}
          onChange={e=>edit(f.key,e.target.valueAsNumber)}/>
        <small id={'smart-description-'+f.key}>{f.hint}</small>
      </label>)}
      {error&&<small role="alert" className="cfgSmartError">{error}</small>}
    </details>
  </div>
}
