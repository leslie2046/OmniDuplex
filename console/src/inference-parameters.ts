import type {OverrideRule,OverrideValue} from './ui'
import type {Schema} from './api-contract'
export type ParameterValues=Record<string,OverrideValue>
export type ModelParameter=Omit<Schema['Parameter'],'scope'>&{scope:string}
export type ThinkingProfile=Schema['ModelProfile']
export type ThinkingDefaults=Schema['SessionDefaults']&{llm_thinking_parameters?:ParameterValues|null}
export function modelRule(p:ModelParameter):OverrideRule{
  return {kind:p.type==='boolean'?'boolean':p.type==='int'||p.type==='float'?'number':p.options?.length?'enum':'text',
    default:p.default,options:p.options?.map(value=>({value,label:p.name==='delay'?({low:'低延迟',medium:'均衡',high:'高准确率'}[value]??value):value})),
    min:p.min,max:p.max,step:p.step??(p.type==='int'?1:undefined)}
}
export function invalidParameter(p:ModelParameter,v:OverrideValue|undefined){
  if(v===undefined)return false
  if(p.type==='boolean')return typeof v!=='boolean'
  if(p.type==='int'||p.type==='float')return typeof v!=='number'||!Number.isFinite(v)||v<(p.min??-Infinity)||v>(p.max??Infinity)||(p.type==='int'&&!Number.isInteger(v))
  return typeof v!=='string'||(!!p.options?.length&&!p.options.includes(v))
}
export function editParameters(previous:ParameterValues,name:string,value:OverrideValue|undefined){
  const next={...previous}
  if(value===undefined)delete next[name]
  else next[name]=value
  return next
}

// The backend supplies both validated sampling branches. Never infer model
// capabilities from names/provider aliases, or transmit thinking overrides
// from Playground just to change which controls are visible.
export function effectiveThinkingEnabled(profile:ThinkingProfile,defaults:ThinkingDefaults):boolean{
  const toggle=profile.llm_thinking_parameters?.find(p=>p.name==='enable_thinking')
  return !toggle||(defaults.llm_thinking_parameters?.enable_thinking??toggle.default)===true
}
export function effectiveSampling(profile:ThinkingProfile,defaults:ThinkingDefaults):ThinkingProfile{
  const branches=profile.llm_thinking_sampling
  if(!branches)return profile
  const selected=effectiveThinkingEnabled(profile,defaults)?branches.enabled:branches.disabled
  return {...profile,parameters:selected.parameters,overrides:selected.overrides}
}
export function incompatibleSampling(profile:ThinkingProfile,defaults:ThinkingDefaults):string[]{
  const branches=profile.llm_thinking_sampling
  if(!branches)return []
  const allowed=new Set(effectiveSampling(profile,defaults).parameters)
  return [...new Set([...branches.disabled.parameters,...branches.enabled.parameters])].filter(name=>
    !allowed.has(name)&&defaults[name as keyof ThinkingDefaults]!=null)
}
