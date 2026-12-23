import {useId,useLayoutEffect,useMemo,useRef,type RefObject} from 'react'
import art from '../.generated/wave.svg?raw'
import {PLAYGROUND_ACTIVE_INPUT_RMS} from './call'

export type WaveInput = {rms:number;sampledAt:number}

const idleAmplitude=.46
const idleShape='translate(0 110) scale(1 '+idleAmplitude+') translate(0 -110)'
const drawEveryMs=50
const staleAfterMs=100

export function LiveBrandWave({level,muted}:{level:RefObject<WaveInput>;muted:boolean}){
  const container=useRef<HTMLDivElement>(null)
  const id=useId()
  const markup=useMemo(()=>({__html:art.replaceAll('od-wave-gradient',id+'-brand')
    .replace('</defs>','</defs><g data-wave-line transform="'+idleShape+'">').replace('</svg>','</g></svg>')}),[id])

  useLayoutEffect(()=>{
    const element=container.current
    const line=element?.querySelector<SVGGElement>('[data-wave-line]')
    if(!element||!line)return
    let lastShape=idleShape
    const reducedMotion=window.matchMedia('(prefers-reduced-motion: reduce)')
    const draw=(speaking:boolean,rms=0)=>{
      const energy=speaking?Math.min(1,Math.max(0,(20*Math.log10(rms)+60)/60))**1.5:0
      const height=speaking?(reducedMotion.matches?.9:idleAmplitude+.72*energy):idleAmplitude
      const shape=speaking?'translate(0 110) scale(1 '+height.toFixed(3)+') translate(0 -110)':idleShape
      if(lastShape!==shape){
        line.setAttribute('transform',shape)
        lastShape=shape
      }
      if(element.dataset.active!==String(speaking))element.dataset.active=String(speaking)
    }
    if(muted){
      line.setAttribute('transform',idleShape)
      draw(false)
      return
    }
    const tick=()=>{
      const {rms,sampledAt}=level.current
      draw(rms>=PLAYGROUND_ACTIVE_INPUT_RMS&&performance.now()-sampledAt<=staleAfterMs,rms)
    }
    tick()
    const timer=window.setInterval(tick,drawEveryMs)
    return ()=>{
      window.clearInterval(timer)
      line.setAttribute('transform',idleShape)
    }
  },[id,level,muted])

  return <div ref={container} className="pgBrandWave" data-muted={muted} aria-hidden="true" dangerouslySetInnerHTML={markup}/>
}
