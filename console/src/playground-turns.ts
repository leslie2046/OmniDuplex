import {useEffect,useMemo,useState} from 'react'
import type {Line} from './call'
import type {ResponseTrace} from './performance'
import {realtimeId} from './realtime-input-reference'

export type RealtimeResponseLink={id:string,inputId?:string,status?:string,conflict?:boolean}
type ResponseLink={inputId?:string,status?:string,conflict?:boolean}
export type ResponseLinks=Record<string,ResponseLink>
export type LiveTrace=ResponseTrace & {session_id?:unknown;responseId?:string}
export type Turn={key:string;index:number;input:Line;messages:Line[];traces:LiveTrace[];cancelled:boolean}

export function recordResponseLink(links:ResponseLinks,event:RealtimeResponseLink):ResponseLinks {
  const existing=Object.hasOwn(links,event.id)?links[event.id]:undefined
  const conflict=Boolean(event.conflict||existing?.conflict||(existing?.inputId&&event.inputId&&existing.inputId!==event.inputId))
  const inputId=conflict?undefined:event.inputId??existing?.inputId
  const status=event.status??existing?.status
  if(existing&&existing.inputId===inputId&&existing.status===status&&Boolean(existing.conflict)===conflict)return links
  const entries=Object.entries(links).filter(([id])=>id!==event.id).slice(-127)
  return Object.fromEntries([...entries,[event.id,{inputId,status,conflict}]])
}

// The gateway persists only this session-scoped SHA-256, not the raw input ID.
// An unavailable Web Crypto implementation or an older gateway leaves the trace unassociated.
async function reference(session:string,input:string) {
  const data=new TextEncoder().encode(session+'\0input\0'+input)
  const value=await globalThis.crypto.subtle.digest('SHA-256',data)
  return Array.from(new Uint8Array(value),b=>b.toString(16).padStart(2,'0')).join('')
}

export function usePlaygroundTurns(lines:Line[],links:ResponseLinks,traces:LiveTrace[]) {
  const inputIds=JSON.stringify([...new Set(lines.flatMap(l=>l.speaker==='我'&&l.inputId?[l.inputId]:[]))].slice(-128))
  const sessionIds=JSON.stringify([...new Set(traces.flatMap(r=>{
    const id=realtimeId(r.session_id)
    return id&&typeof r.input_ref==='string'&&/^[a-f0-9]{64}$/.test(r.input_ref)?[id]:[]
  }))])
  const visibleRefs=JSON.stringify(traces.flatMap(r=>r.input_ref?[r.input_ref]:[]))
  const [references,setReferences]=useState<{sessions:string;values:Map<string,string>}>()
  useEffect(()=>{
    let active=true
    const inputs:string[]=JSON.parse(inputIds),sessions:string[]=JSON.parse(sessionIds)
    if(!globalThis.crypto?.subtle||sessions.length!==1||!inputs.length)return
    void Promise.all(inputs.map(async input=>[await reference(sessions[0],input),input] as const))
      .then(values=>{
        if(!active)return
        setReferences(previous=>{
          const merged=new Map(values)
          // Keep known associations while their responses are still shown, even
          // if another input is being hashed or the gateway input window moved.
          if(previous?.sessions===sessionIds)for(const ref of JSON.parse(visibleRefs) as string[]){
            const input=previous.values.get(ref)
            if(input&&!merged.has(ref))merged.set(ref,input)
          }
          return {sessions:sessionIds,values:merged}
        })
      }).catch(()=>{})
    return ()=>{active=false}
  },[inputIds,sessionIds,visibleRefs])

  return useMemo(()=>{
    const indexed=new Map<string,Turn>(), byInput=new Map<string,Turn>()
    const entries:(Turn|Line)[]=[]
    const hasInput=new Set<string>()
    for(const line of lines){
      if(line.speaker!=='我')continue
      if(line.inputId&&byInput.has(line.inputId)){
        hasInput.add(line.inputId)
      }
      const turn:Turn={key:line.id,index:indexed.size+1,input:line,messages:[],traces:[],cancelled:false}
      indexed.set(line.id,turn)
      if(line.inputId)byInput.set(line.inputId,turn)
    }
    for(const id of hasInput)byInput.delete(id)
    for(const line of lines){
      const turn=indexed.get(line.id)
      if(turn){entries.push(turn);continue}
      const link=line.responseId&&Object.hasOwn(links,line.responseId)?links[line.responseId]:undefined
      const associated=link?.inputId?byInput.get(link.inputId):undefined
      if(associated)associated.messages.push(line)
      else entries.push(line)
    }
    for(const link of Object.values(links)){
      if(link.inputId&&link.status==='cancelled'){
        const turn=byInput.get(link.inputId)
        if(turn)turn.cancelled=true
      }
    }
    const unassociated:LiveTrace[]=[]
    for(const trace of traces){
      const input=sessionIds===references?.sessions&&trace.input_ref?references.values.get(trace.input_ref):undefined
      const link=trace.responseId&&Object.hasOwn(links,trace.responseId)?links[trace.responseId]:undefined
      const turn=input?byInput.get(input):undefined
      if(!turn||link?.conflict||(link?.inputId&&link.inputId!==input)){unassociated.push(trace);continue}
      turn.traces.push(trace)
    }
    return {turns:[...indexed.values()],entries,unassociated}
  },[lines,links,traces,sessionIds,references])
}
