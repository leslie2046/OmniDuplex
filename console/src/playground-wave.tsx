import {useEffect,useId,useRef,type RefObject} from 'react'
import art from '../.generated/wave.svg?raw'

const markup={__html:art}
export function LiveBrandWave({level,voice}:{level:RefObject<number>;voice:boolean}){
  const container=useRef<HTMLDivElement>(null)
  const id=useId()
  useEffect(()=>{
    const svg=container.current?.querySelector('svg')
    if(!svg)return
    // Each mounted wave owns its gradient IDs.
    const gradient=svg.querySelector('linearGradient')
    if(gradient){
      gradient.id=id+'-brand'
      svg.querySelectorAll('polyline').forEach(node=>node.setAttribute('stroke','url(#'+gradient.id+')'))
    }
    const lines=Array.from(svg.querySelectorAll('polyline'))
    if(!voice||!lines.length)return
    const make=(name:string)=>document.createElementNS(svg.namespaceURI,name)
    const root=make('g')
    root.append(...lines)
    const mask=make('mask'), bar=make('rect'), history=make('linearGradient')
    mask.id=id+'-input'
    history.id=id+'-history'
    mask.setAttribute('mask-type','alpha')
    mask.setAttribute('maskUnits','userSpaceOnUse')
    bar.setAttribute('width','680')
    bar.setAttribute('height','220')
    bar.setAttribute('fill','url(#'+history.id+')')
    mask.append(bar)
    const stops=Array.from({length:41},(_,index)=>{
      const stop=make('stop')
      stop.setAttribute('offset',String(index/40))
      stop.setAttribute('stop-color','currentColor')
      history.append(stop)
      return stop
    })
    svg.querySelector('defs')?.append(history,mask)
    root.setAttribute('mask','url(#'+mask.id+')')
    svg.append(root)
    const recent=new Float32Array(120)
    let amplitude=.54
    function draw(){
      const energy=Math.max(0,(20*Math.log10(level.current)+60)/60)**1.5
      recent.copyWithin(0,1)
      recent[recent.length-1]=energy
      const target=.54+.58*energy
      amplitude+=(target-amplitude)*(target>amplitude?.32:.14)
      root.setAttribute('transform','translate(0 110) scale(1 '+amplitude.toFixed(3)+') translate(0 -110)')
      stops.forEach((stop,index)=>stop.setAttribute('stop-opacity',String(.44+.56*recent[Math.round(index/40*(recent.length-1))])))
    }
    draw()
    const timer=window.setInterval(draw,50)
    return ()=>{
      clearInterval(timer)
      svg.append(...lines)
      root.remove()
      mask.remove()
      history.remove()
    }
  },[id,level,voice])
  return <div ref={container} className="pgBrandWave" aria-hidden="true" dangerouslySetInnerHTML={markup}/>
}
