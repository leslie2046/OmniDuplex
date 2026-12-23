import {useRef} from 'react'
import {Button,Input,Select} from './ui'
import type {Schema} from './api-contract'

type Settings=Schema['SmartTurnOverride']
type Params=Schema['SmartTurnParameters']
type Mode=Settings['preset']|'inherit'
type Presets=NonNullable<Schema['DefaultsView']['smart_turn_presets']>
type Field=keyof Params

const options:{value:Mode;label:string}[]=[
  {value:'inherit',label:'沿用当前'},{value:'fast',label:'更快'},{value:'balanced',label:'均衡'},
  {value:'patient',label:'更耐心'},{value:'custom',label:'自定义'}
]
const hints:Record<Mode,string>={
  inherit:'保留此应用现有轮次设置，不写入新的 Smart Turn 参数。',
  fast:'更快确认短停顿，适合短指令。',
  balanced:'兼顾回复速度和表达完整性。',
  patient:'容许更长停顿，适合慢速表达。',
  custom:'按下方三个值判断语音是否说完。'
}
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

export function SmartTurnSettings({presets,legacy,value,onChange}:{
  presets:Presets;legacy?:Params|null;value?:Settings|null;onChange:(value?:Settings)=>void
}){
  const advanced=useRef<HTMLDetailsElement>(null)
  const mode=value?.preset??'inherit'
  const resolved=mode==='inherit'?legacy:mode==='custom'?value?.parameters:presets[mode]
  const error=smartTurnIssue(value)
  function select(next:Mode){
    if(next==='inherit')onChange(undefined)
    else if(next==='custom'){
      onChange({preset:next,parameters:{...(resolved??presets.balanced)}})
      if(advanced.current)advanced.current.open=true
    }else onChange({preset:next})
  }
  return <div className="cfgSmartTurn">
    <label>轮次判停档位<Select<Mode> aria-label="轮次判停档位" virtual={false} value={mode}
      options={options} onChange={select}/></label>
    <small>{hints[mode]}{mode==='inherit'&&!legacy?' 当前数值由推理服务决定。':''}</small>
    <dl className="cfgSmartReadings" aria-label="当前轮次参数">
      {fields.map(f=><div key={f.key}><dt>{f.label}</dt><dd>
        {resolved&&Number.isFinite(resolved[f.key])?resolved[f.key]+(f.unit==='ms'?' ms':''):'—'}
      </dd></div>)}
    </dl>
    <details ref={advanced} className="cfgSmartAdvanced">
      <summary>高级参数</summary>
      <small>仅在自定义档可编辑。模型版本和音频窗口由部署决定。</small>
      {mode!=='custom'&&<Button type="link" onClick={()=>{select('custom');requestAnimationFrame(()=>advanced.current?.querySelector('input')?.focus())}}>
        {resolved?'按当前值自定义':'按均衡建议值自定义'}
      </Button>}
      {fields.map(f=><label key={f.key}>{f.label}（{f.unit}）
        <Input aria-describedby={'smart-description-'+f.key} type="number" min={f.bounds[0]} max={f.bounds[1]}
          inputMode={f.unit==='ms'?'numeric':'decimal'} step={f.unit==='ms'?'1':'any'} readOnly={mode!=='custom'}
          value={resolved&&Number.isFinite(resolved[f.key])?resolved[f.key]:''}
          onChange={e=>{if(mode==='custom'&&resolved)onChange({preset:'custom',parameters:{...resolved,[f.key]:e.target.valueAsNumber}})}}/>
        <small id={'smart-description-'+f.key}>{f.hint}</small>
      </label>)}
      {error&&<small role="alert" className="cfgSmartError">{error}</small>}
    </details>
  </div>
}
