import {useState} from 'react'
import {CopyButton} from './ui'
import {correlationLabel,type CorrelationKind} from './correlation-id'

// Same existing copy affordance and full raw value, including fallback when
// the browser denies clipboard access.
export function CorrelationId({kind,value,peers=[],copyLabel}:{kind:CorrelationKind;value:string|null|undefined;peers?:readonly (string|null|undefined)[];copyLabel?:string}){
  const [revealed,setRevealed]=useState<string>()
  if(!value)return <code>—</code>
  return <><code title={value}>{revealed===value?value:correlationLabel(kind,value,peers)}</code>
    {copyLabel&&<CopyButton key={value} label={copyLabel} value={value} iconOnly onCopyError={()=>setRevealed(value)}/>}</>
}
