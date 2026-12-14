import { useEffect, useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Empty, Icon, Input, Select, Spin } from './ui'
import { request, type Session } from './client'
import type { components } from './api'
import { Call, type Line } from './call'
import { appModes, isRealtimeModel, type RealtimeModel } from './app-modes'
import wave from '../.generated/wave.svg?raw'
import './playground.css'

type App=components['schemas']['AppView']
type RealtimeApp=App&{model:RealtimeModel}

export default function Playground({session,appId}:{session:Session,appId?:string}) {
  const list=useQuery({queryKey:['apps',session.user.id],queryFn:()=>request<App[]>('/api/me/apps')})
  const apps=list.data?.filter((a):a is RealtimeApp=>a.enabled&&isRealtimeModel(a.model))??[]
  const current=appId?apps.find(a=>a.id===appId):apps[0]
  return <>
    <div className="title"><h1>Playground</h1><Button href="#apps">管理应用</Button></div>
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="无法读取应用"
      action={<Button onClick={()=>list.refetch()}>重试</Button>}/>:
      !apps.length?<section className="panel"><Empty description="请先创建或启用一个本地级联或 AURA 2 应用。"/></section>:
      <Studio key={current?current.id+':'+current.model:appId} apps={apps} app={current} csrf={session.csrf}/>}
  </>
}

function Studio({apps,app,csrf}:{apps:RealtimeApp[],app?:RealtimeApp,csrf:string}) {
  const active=useRef<Call|null>(null)
  const [phase,setPhase]=useState<'未连接'|'连接中'|'通话中'|'已结束'>('未连接')
  const [error,setError]=useState<string>()
  const [muted,setMuted]=useState(false)
  const [textOnly,setTextOnly]=useState(false)
  const [waiting,setWaiting]=useState(false)
  const [draft,setDraft]=useState('')
  const [seconds,setSeconds]=useState(0)
  const [lines,setLines]=useState<Line[]>([])
  const [instructions,setInstructions]=useState('')
  const [config,setConfig]=useState(true)
  const busy=phase==='连接中'||phase==='通话中'
  useEffect(()=>{
    const leave=()=>active.current?.stop()
    window.addEventListener('pagehide',leave)
    return ()=>{
      window.removeEventListener('pagehide',leave)
      leave()
    }
  },[])
  useEffect(()=>{
    if(phase!=='通话中') return
    const start=performance.now()
    const timer=setInterval(()=>setSeconds(Math.floor((performance.now()-start)/1000)),1000)
    return ()=>clearInterval(timer)
  },[phase])

  function start(text:boolean) {
    if(!app||active.current) return
    setTextOnly(text)
    setDraft('')
    setWaiting(false)
    setError(undefined)
    setPhase('连接中')
    setSeconds(0)
    setMuted(false)
    setLines([])
    const call=new Call({
      waiting:setWaiting,
      connected:()=>setPhase('通话中'),
      ended:message=>{
        active.current=null
        setPhase('已结束')
        setError(message)
      },
      transcript:(line,append)=>setLines(previous=>{
        const index=previous.findIndex(row=>row.id===line.id)
        if(index<0) return [...previous,line]
        const old=previous[index]
        if(old.channel!==line.channel) return previous
        const next=previous.slice()
        next[index]=append?{...line,text:old.text+line.text}:line
        return next
      })
    },text)
    active.current=call
    void call.start(app.id,app.model,csrf,instructions)
  }

  return <div className={config?'studio expanded':'studio'}>
    <div className="studioMain">
      <section className="panel">
        <div className="title">
          <Select aria-label="调试应用" disabled={busy} value={app?.id} placeholder="选择应用"
            options={apps.map(a=>({value:a.id,label:a.name}))}
            onChange={id=>{location.hash='#playground/'+id}}/>
          <span className={'state '+(phase==='通话中'?'active':'')}>{textOnly&&phase==='通话中'?'已连接':phase}</span>
        </div>
        {!app&&<Alert type="warning" message="应用不可用或无权访问，请重新选择。"/>}
        {error&&<Alert type="error" message={error}/>}
        <div className="callClock">{[Math.floor(seconds/60),seconds%60].map(v=>String(v).padStart(2,'0')).join(':')}</div>
        {(!textOnly||!busy)&&<div className="callWave" aria-hidden="true" dangerouslySetInnerHTML={{__html:wave}}/>}
        <div className="tools callControls">
          {!textOnly&&phase==='通话中'&&<Button shape="round" icon={<Icon name={muted?'MicOff':'Mic'} size={24}/>}
            onClick={()=>{active.current?.mute(!muted);setMuted(!muted)}}>{muted?'取消静音':'静音'}</Button>}
          {busy?<Button danger shape="round" icon={<Icon name="PhoneOff" size={24}/>}
            onClick={()=>active.current?.stop()}>{phase==='连接中'?'取消连接':textOnly?'结束对话':'结束通话'}</Button>:<>
            <Button type={textOnly?'default':'primary'} shape="round" disabled={!app} icon={<Icon name="Phone" size={24}/>}
              onClick={()=>start(false)}>{phase==='已结束'&&!textOnly?'重新连接':'开始通话'}</Button>
            <Button type={textOnly?'primary':'default'} shape="round" disabled={!app} icon={<Icon name="Send"/>}
              onClick={()=>start(true)}>{textOnly?'重新连接文本对话':'文本对话'}</Button>
          </>}
          <Button type="text" aria-expanded={config} onClick={()=>setConfig(!config)}>{config?'收起配置':'展开配置'}</Button>
        </div>
        <small>仅语音通话需要麦克风权限。重新连接或切换应用会清空当前对话。</small>
      </section>
      <section className="panel">
        <h2>{textOnly?'文本对话':'实时转写'}</h2>
        {!lines.length?<p>{textOnly?'发送消息后，助手的回复会显示在这里。':'通话中的对话会显示在这里。'}</p>:<div role="log" className="transcript">
          {lines.map(line=><div key={line.id}><small>{line.speaker}</small>{line.text}</div>)}
        </div>}
        {textOnly&&phase==='通话中'&&<form className="composer" onSubmit={event=>{
          event.preventDefault()
          if(active.current?.sendText(draft)) setDraft('')
        }}>
          <Input autoFocus aria-label="文本消息" maxLength={500} value={draft}
            placeholder="输入文本消息…" onChange={event=>setDraft(event.target.value)}/>
          <Button type="primary" htmlType="submit" icon={<Icon name="Send"/>}
            disabled={!draft.trim()||waiting}>{waiting?'回复中':'发送'}</Button>
        </form>}
      </section>
    </div>
    {config&&<section className="panel appForm">
      <h2>会话参数</h2>
      {app&&<p>{appModes[app.model]} · {app.model}</p>}
      <label>系统提示词<Input.TextArea rows={5} maxLength={2000} disabled={busy} value={instructions}
        onChange={e=>setInstructions(e.target.value)} placeholder="可选，例如请用中文简短回答"/></label>
      <small>仅在本页发起的会话中生效，不更改应用默认配置。</small>
    </section>}
  </div>
}
