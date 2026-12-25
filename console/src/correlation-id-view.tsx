import {useRef,useState} from 'react'
import {CopyButton} from './ui'
import {correlationLabel,type CorrelationKind} from './correlation-id'

// Same existing copy affordance and full raw value, including fallback when
// the browser denies clipboard access.
export function CorrelationId({kind,value,peers=[],copyLabel,clickToCopy=false}:{kind:CorrelationKind;value:string|null|undefined;peers?:readonly (string|null|undefined)[];copyLabel?:string;clickToCopy?:boolean}){
  const [revealed,setRevealed]=useState<string>()
  const [status,setStatus]=useState('')
  const code=useRef<HTMLElement>(null)
  if(!value)return <code>—</code>
  if(clickToCopy)return <><button type="button" className="correlationIdCopy" aria-label={copyLabel} title={value} onClick={async()=>{
    try {await navigator.clipboard.writeText(value);setStatus('已复制')}
    catch {setRevealed(value);setStatus('请手动复制');requestAnimationFrame(()=>{if(code.current){const range=document.createRange();range.selectNodeContents(code.current);window.getSelection()?.removeAllRanges();window.getSelection()?.addRange(range)}})}
  }}><code ref={code} title={value}>{revealed===value?value:correlationLabel(kind,value,peers)}</code></button><small role="status">{status}</small></>
  return <><code title={value}>{revealed===value?value:correlationLabel(kind,value,peers)}</code>
    {copyLabel&&<CopyButton key={value} label={copyLabel} value={value} iconOnly onCopyError={()=>setRevealed(value)}/>}</>
}
