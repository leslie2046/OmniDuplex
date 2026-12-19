import { useEffect, useMemo, useRef, useState, type MouseEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Drawer, Empty, Icon, Input, Select, Spin, Notice, Tag } from './ui'
import { request, type Session } from './client'
import { navigate } from './router'
import type { components } from './api'
import { Call, type Line, type ToolRecord, type PlaygroundOverrides } from './call'
import { useAppDefaults } from './session-defaults'
import { BrowserPlaybackDetails, ms } from './performance'
import { PlaygroundResponse, traceStatus } from './playground-performance'
import {PlaygroundOverrideDialog,usePlaygroundToolGrants} from './playground-settings'
import { recordResponseLink, usePlaygroundTurns, type LiveTrace, type ResponseLinks, type Turn } from './playground-turns'
import type { BrowserPlaybackRecord } from './browser-playback'
import { appModes, isRealtimeModel, canConnectApp, type RealtimeModel } from './app-modes'
import wave from '../.generated/wave.svg?raw'
import './playground.css'

type App=components['schemas']['AppView']
type RealtimeApp=App&{model:RealtimeModel}

export default function Playground({session,appId}:{session:Session,appId?:string}) {
  const list=useQuery({queryKey:['apps',session.user.id],queryFn:()=>request<App[]>('/api/me/apps')})
  const apps=list.data?.filter((a):a is RealtimeApp=>(a.owner_id==null||a.owner_id===session.user.id)&&a.enabled&&isRealtimeModel(a.model)&&canConnectApp(a))??[]
  const current=appId?apps.find(a=>a.id===appId):apps[0]
  return <>
    {list.isPending?<Spin/>:list.error?<Alert type="error" message="无法读取应用"
      action={<Button onClick={()=>list.refetch()}>重试</Button>}/>:
      !apps.length?<><h1>Playground</h1><section className="panel appOnboarding"><div><h2>开始第一次通话</h2><p>请先创建或启用一个本地级联、已绑定模型的 API 级联或 AURA 2 应用。</p><Button type="primary" icon={<Icon name="Plus"/>} href="/apps">管理应用</Button></div><div className="appOnboardingWave" aria-hidden="true" dangerouslySetInnerHTML={{__html:wave}}/></section></>:
      <Studio key={current?current.id+':'+current.model:appId} apps={apps} app={current} csrf={session.csrf} userId={session.user.id}/>}
  </>
}


function Bubble({line,unassociated=false}:{line:Line;unassociated?:boolean}) {
  const user=line.speaker==='我'
  return <div className="pgUtterance" data-speaker={user?'user':'assistant'}>
    <span className="pgAvatar"><Icon name={user?'UserRound':'AudioLines'} size={16}/></span>
    <div className="pgMessage"><small>{line.speaker}{unassociated?' · 未关联轮次':''}</small><p>{line.text}</p></div>
  </div>
}

type Detail={turn:string}|{trace:string}
const callClock=(value:number)=>[Math.floor(value/60),value%60].map(v=>String(v).padStart(2,'0')).join(':')
const turnType=(turn:Turn)=>turn.input.channel==='asr'?'语音':'文字'
function turnState(turn:Turn){
  if(turn.traces.length===1)return traceStatus[turn.traces[0].status]||'未知'
  if(turn.traces.length>1)return turn.traces.length+' 个关联响应'
  if(turn.cancelled)return '已打断'
  return '性能未上报'
}
const latency=(row:LiveTrace)=>'TTFT '+ms(row.ttft_ms)+' · TTFA '+ms(row.ttfa_ms)

function Studio({apps,app,csrf,userId}:{apps:RealtimeApp[],app?:RealtimeApp,csrf:string,userId:number|string}) {
  const preferences=useAppDefaults(userId,app?.id)
  const grants=usePlaygroundToolGrants(app?.id,userId)
  const authorized=grants.data?.tools.filter(tool=>tool.selected)??[]
  const preferencesData=preferences.data
  const defaults=preferencesData&&{
    ...preferencesData.service_defaults,
    ...Object.fromEntries(Object.entries(preferencesData.defaults).filter(([,value])=>value!=null))
  } as typeof preferencesData.defaults
  const promptLocked=Boolean(defaults?.instructions&&!defaults.allow_override)
  const active=useRef<Call|null>(null)
  const [phase,setPhase]=useState<'未连接'|'连接中'|'通话中'|'已结束'>('未连接')
  const [error,setError]=useState<string>()
  const [muted,setMuted]=useState(false)
  const [interruptible,setInterruptible]=useState(false)
  const [speaking,setSpeaking]=useState(false)
  const [overrides,setOverrides]=useState<PlaygroundOverrides>({})
  const overlap=(defaults?.allow_override===true?overrides.overlap_policy:undefined)??defaults?.overlap_policy
  const [adjust,setAdjust]=useState(false)
  const [textOnly,setTextOnly]=useState(false)
  const [waiting,setWaiting]=useState(false)
  const [draft,setDraft]=useState('')
  const [seconds,setSeconds]=useState(0)
  const [lines,setLines]=useState<Line[]>([])
  const [instructions,setInstructions]=useState('')
  const [config,setConfig]=useState(true)
  const [view,setView]=useState<'transcript'|'tools'|'events'|'performance'>('transcript')
  const [traces,setTraces]=useState<LiveTrace[]>([])
  const [links,setLinks]=useState<ResponseLinks>({})
  const [detail,setDetail]=useState<Detail>()
  const trigger=useRef<HTMLElement>(null)
  const unassociatedHeading=useRef<HTMLHeadingElement>(null)
  const focusUnassociated=useRef(false)
  const {turns,entries,unassociated}=usePlaygroundTurns(lines,links,traces)

  const [playbacks,setPlaybacks]=useState<BrowserPlaybackRecord[]>([])
  const playbackByTrace=useMemo(()=>new Map(playbacks.flatMap(p=>p.response_ref?[[p.response_ref,p] as const]:[])),[playbacks])
  const shownTurn=detail&&'turn' in detail?turns.find(t=>t.key===detail.turn):undefined
  const shownResponse=detail&&'trace' in detail?traces.find(r=>r.id===detail.trace):undefined
  const drawerRows=(shownTurn?.traces??(shownResponse?[shownResponse]:[])).map(r=>({...r,...playbackByTrace.get(r.id)}))
  function showDetail(event:MouseEvent<HTMLElement>,value:Detail) {
    trigger.current=event.currentTarget
    setDetail(value)
  }
  const [toolRecords,setToolRecords]=useState<ToolRecord[]>([])
  const [events,setEvents]=useState<{at:string;direction:string;type:string}[]>([])
  const [connectMs,setConnectMs]=useState<number>()
  const [started,setStarted]=useState(false)
  const tabs=[['transcript','实时转写'],['tools','工具记录'],['events','Realtime 事件'],['performance','性能']] as const
  const logRef=useRef<HTMLDivElement>(null)
  useEffect(()=>{if(logRef.current)logRef.current.scrollTop=logRef.current.scrollHeight},[lines,view])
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
    setInterruptible(false)
    setSpeaking(false)
    setLines([])
    setEvents([])
    setToolRecords([])
    setTraces([])
    setLinks({})
    setDetail(undefined)
    setPlaybacks([])
    setView('transcript')
    setConnectMs(undefined)
    setStarted(true)
    const connectionStart=performance.now()
    let sessionStart=connectionStart
    const call=new Call({
      waiting:setWaiting,
      interruptible:setInterruptible,
      speaking:setSpeaking,
      response:record=>setLinks(previous=>recordResponseLink(previous,record)),
      performance:record=>setTraces(previous=>[...previous.filter(r=>r.id!==record.id).slice(-99),record]),
      playback:record=>setPlaybacks(previous=>[...previous.filter(r=>r.response_id!==record.response_id).slice(-99),record]),
      tool:record=>setToolRecords(previous=>[...previous.slice(-199),record]),
      connected:()=>{sessionStart=performance.now();setConnectMs(Math.round(sessionStart-connectionStart));setPhase('通话中')},
      event:(direction,type)=>setEvents(previous=>[...previous.slice(-199),{at:callClock(Math.floor(Math.max(0,performance.now()-sessionStart)/1000)),direction,type}]),
      ended:message=>{
        active.current=null
        setPhase('已结束')
        setError(message)
      },
      transcript:(line,append)=>setLines(previous=>{
        const index=previous.findIndex(row=>row.id===line.id)
        if(index<0) return [...previous,{...line,at:callClock(Math.floor(Math.max(0,performance.now()-sessionStart)/1000))}]
        const old=previous[index]
        if(old.channel!==line.channel) return previous
        const next=previous.slice()
        next[index]={...old,...line,at:old.at,inputId:line.inputId??old.inputId,responseId:line.responseId??old.responseId,text:append?old.text+line.text:line.text}
        return next
      })
    },text)
    active.current=call
    void call.start(app.id,app.model,csrf,defaults?.allow_override===false?'':instructions,
      defaults?.output_audio!=null||defaults?.output_text!=null,defaults?.allow_override===true?overrides:{})
  }

  return <><div className="title"><h1>Playground</h1><Button icon={<Icon name="SlidersHorizontal" size={16}/>} aria-expanded={config} aria-controls={config?'labControls':undefined} onClick={()=>setConfig(!config)}>{config?'收起配置':'展开配置'}</Button></div><div className={config?'studio expanded':'studio'}>
    <div className="studioMain">
      <section className="panel playgroundCall">
        <div className="title">
          <div className="identity labPicker"><i><Icon name="Headset" size={24}/></i><Select variant="borderless" aria-label="调试应用" disabled={busy} value={app?.id} placeholder="选择应用"
            options={apps.map(a=>({value:a.id,label:a.name}))}
            onChange={id=>{navigate('/playground/'+id)}}/></div>
          <span className={'state '+(phase==='通话中'?'active':'')}>{textOnly&&phase==='通话中'?'已连接':muted&&phase==='通话中'?'已静音':phase}</span>
        </div>
        {!app&&<Alert type="warning" message="应用不可用或无权访问，请重新选择。"/>}
        {error&&<Alert type="error" message={error}/>}
        <div className="callRoom"><small>{app?appModes[app.model]+'　·　'+app.model:'请选择调试应用'}</small><time className="callClock">{callClock(seconds)}</time>
        {(!textOnly||!busy)&&<div className={'callWave '+(phase==='通话中'&&!muted&&speaking?'live':'')} aria-hidden="true" dangerouslySetInnerHTML={{__html:wave}}/>}
        <div className="tools callControls">
          {!textOnly&&phase==='通话中'&&<Button shape="round" icon={<Icon name={muted?'MicOff':'Mic'} size={24}/>}
            onClick={()=>{active.current?.mute(!muted);setMuted(!muted)}}>{muted?'取消静音':'静音'}</Button>}
          {!textOnly&&phase==='通话中'&&<Button shape="round" disabled={!interruptible} icon={<Icon name="AudioLines" size={24}/>}
            onClick={()=>active.current?.interrupt()}>打断</Button>}
          {busy?<Button danger shape="round" icon={<Icon name="PhoneOff" size={24}/>}
            onClick={()=>active.current?.stop()}>{phase==='连接中'?'取消连接':textOnly?'结束对话':'结束通话'}</Button>:<>
            <Button type={textOnly?'default':'primary'} shape="round" disabled={!app} icon={<Icon name="Phone" size={24}/>}
              onClick={()=>start(false)}>{phase==='已结束'&&!textOnly?'重新连接':'开始通话'}</Button>
            <Button type={textOnly?'primary':'default'} shape="round" disabled={!app} icon={<Icon name="Send"/>}
              onClick={()=>start(true)}>{textOnly?'重新连接文本对话':'文本对话'}</Button>
          </>}
        </div></div>
        <small className="labNote">使用短期票据连接真实推理服务。仅语音通话需要麦克风权限；重新连接会清空记录。</small>
      </section>
      <section className="panel studioTranscript">
        <nav className="labTabs" aria-label="调试记录">{tabs.map(([key,label])=><button key={key} type="button" aria-pressed={view===key} onClick={()=>setView(key)}>{label}</button>)}</nav>
        {view==='transcript'?(!lines.length?<Empty description="开始通话后，用户和助手的消息会显示在这里。"/>:
          <div ref={logRef} role="log" aria-label="实时转写" className="playgroundViewport">
            {entries.map(entry=>'input' in entry?<article className="pgTurn" key={entry.key} aria-label={'第 '+entry.index+' 轮'}>
              <div className="pgTurnMeta"><small>第 {entry.index} 轮 · {turnType(entry)}{entry.input.at&&<> · <time>{entry.input.at}</time></>}</small><small>{turnState(entry)}</small></div>
              <Bubble line={entry.input}/>
              {entry.messages.map(line=><Bubble key={line.id} line={line}/>)}
              <div className="pgTurnActions"><Button type="link" icon={<Icon name="Activity" size={16}/>} aria-label={'第 '+entry.index+' 轮性能指标'}
                onClick={e=>showDetail(e,{turn:entry.key})}>性能指标</Button></div>
            </article>:<div className="pgUnmatched" key={entry.id}><Bubble line={entry} unassociated/></div>)}
          </div>):view==='tools'?(!toolRecords.length?<Empty description="暂无云端工具执行记录"/>:
          <div className="transcript">{toolRecords.map((r,i)=><div key={r.request_id+':'+i}><div className="title"><b>{r.name}</b><span className={'state '+(r.status==='completed'?'active':'pending')}>{r.status==='completed'?'已完成':r.status}</span></div><small>{r.elapsed_ms} ms · {r.request_id}</small></div>)}<small>仅展示当前连接的工具状态和耗时，不记录参数或结果正文。</small></div>
        ):view==='events'?(!events.length?<Empty description="暂无连接事件"/>:
          <><pre className="snippet eventLog" tabIndex={0} aria-label="Realtime 事件记录">{events.map(e=>e.at+'  '+e.direction+'  '+e.type).join('\n')}</pre><small>仅保留最近 200 条非增量事件的时间、方向和类型，不记录消息正文、音频或凭证。</small></>
        ):!started?<Empty description="开始连接后显示本次调试的实际统计。"/>:<>
          <div className="labMetrics"><div><small>连接耗时</small><b>{ms(connectMs)}</b></div><div><small>通话时长</small><b>{seconds} s</b></div><div><small>对话轮数</small><b>{turns.length}</b></div></div>
          <Notice>连接耗时包含语音模式的麦克风初始化。网关、原生请求与浏览器使用独立时间轴。只展示已观测指标，不补估算值。</Notice>
          {turns.length>0&&<div className="pgMetricsList"><h3>逐轮性能</h3>{turns.map(turn=><article key={turn.key}>
            <div><b>第 {turn.index} 轮 · {turnType(turn)}</b><small>{turnState(turn)}{turn.input.at?' · '+turn.input.at:''}</small></div>
            {turn.traces.length===1&&<small>{latency(turn.traces[0])}</small>}
            <Button type="link" icon={<Icon name="Activity" size={16}/>} aria-label={'第 '+turn.index+' 轮性能指标'}
              onClick={e=>showDetail(e,{turn:turn.key})}>性能指标</Button>
          </article>)}</div>}
          {unassociated.length>0&&<div className="pgMetricsList"><h3 ref={unassociatedHeading} tabIndex={-1}>未关联的响应</h3>{unassociated.map(r=><article key={r.id}>
            <div><b>{traceStatus[r.status]||'未知'}</b><small>未关联轮次 · <code title={r.id}>{r.id.slice(0,12)}…</code></small></div>
            <Button type="link" onClick={e=>showDetail(e,{trace:r.id})}>{latency(r)}</Button>
          </article>)}</div>}
          {playbacks.filter(p=>!traces.some(r=>r.id===p.response_ref)).map(p=><section key={p.response_id} className="perfResponse">
            <small>本地响应 · {p.response_id.slice(0,12)}…（尚未关联网关记录）</small><BrowserPlaybackDetails row={p}/>
          </section>)}
          {!turns.length&&!traces.length&&!playbacks.length&&<Empty description="暂无已结束响应性能记录"/>}
        </>}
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
    {config&&<div className="labConfig" id="labControls"><section className="panel appForm">
      <div className="title"><h2>会话参数</h2>{app&&<Button type="link" icon={<Icon name="SlidersHorizontal" size={16}/>} disabled={busy||defaults?.allow_override!==true} onClick={()=>setAdjust(true)}>调整</Button>}</div>
      <dl><dt>Temperature</dt><dd>{(defaults?.allow_override===true?overrides.temperature:undefined)??defaults?.temperature??'服务默认'}</dd>
        <dt>最大输出</dt><dd>{(defaults?.allow_override===true?overrides.max_tokens:undefined)??defaults?.max_tokens??'服务默认'}</dd>
        <dt>音色</dt><dd>{app?.tts_model_id?(overrides.tts_parameters?.voice??app.tts_parameters?.voice??'模型默认'):
          ((defaults?.allow_override===true?overrides.tts_speaker:undefined)??defaults?.tts_speaker??'服务默认')}</dd>
        <dt>打断策略</dt><dd>{overlap==='listen_only'?'播放期间聆听':overlap==='barge_in_on_speech'?'允许打断':'服务默认'}</dd></dl>
      {defaults?.allow_override===false?<small>应用禁止客户端覆盖。</small>:busy?<small>本次会话已连接；结束后可调整下一次调试配置。</small>:
        Object.keys(overrides).length>0?<small>临时覆盖将在下次调试连接时请求；不写入应用。</small>:null}
      <label className="pgPrompt">系统提示词{busy||promptLocked?<Input.TextArea className="pgPromptPreview" autoSize={{minRows:2,maxRows:4}} readOnly disabled aria-label="系统提示词" value={promptLocked?defaults?.instructions||'':instructions||defaults?.instructions||'使用服务默认提示词'}/>:
        <Input.TextArea rows={3} maxLength={8000} value={instructions}
          onChange={e=>setInstructions(e.target.value)} placeholder={defaults?.instructions||'留空继承应用或服务默认提示词'}/>}</label>
      <small>{promptLocked?'应用提示词已锁定。':'留空继承应用默认值；临时提示词不更改应用配置。'}</small>{preferences.error&&<Notice>暂时无法读取配置预览，实际参数以网关为准。</Notice>}
    </section><section className="panel"><div className="title"><h2>会话工具</h2>{app&&<Button type="link" href={'/apps/'+app.id+'/tools'}>授权</Button>}</div>
      {grants.isPending&&app?<small>正在加载已授权工具…</small>:grants.isError?<Alert type="error" message="无法读取应用工具授权"
        action={<Button type="link" onClick={()=>void grants.refetch()}>重试</Button>}/>:authorized.length?
        <ul className="pgToolGrants" aria-label="已授权工具">{authorized.map(tool=><li key={tool.id}>
          <div><code>{tool.name}</code><small>{tool.server}</small></div>
          <small>{!grants.data?.executor_enabled?'执行器未启用':tool.available?'已授权':'暂不可用'}</small>
        </li>)}</ul>:<small>当前应用未授权云端工具。</small>}
      <small>仅展示应用已授权的云端工具；不会从这里执行工具。客户端 Function 仍需 SDK 注册。</small>
    </section>{app&&<Button href={'/apps/'+app.id} icon={<Icon name="ArrowUpRight"/>}>查看应用配置</Button>}</div>}
  </div>
  {app&&defaults&&<PlaygroundOverrideDialog app={app} userId={userId} open={adjust} baseline={defaults} initial={overrides} prompt={instructions}
    onClose={()=>setAdjust(false)} onApply={(value,prompt)=>{setOverrides(value);setInstructions(prompt);setAdjust(false)}}/>}
  <Drawer variant="performance" closable={{placement:'end'}} title={shownTurn?'第 '+shownTurn.index+' 轮 · 性能指标':'未关联响应 · 性能指标'}
    open={Boolean(shownTurn||shownResponse)} returnFocus={trigger} onClose={()=>setDetail(undefined)}
    afterOpenChange={open=>{if(!open&&focusUnassociated.current){focusUnassociated.current=false;unassociatedHeading.current?.focus()}}}>
    {(shownTurn||shownResponse)&&<div className="pgDrawer">
      {shownTurn&&<>
        <div className="turnDrawerMeta"><div className="tools"><Tag>{turnType(shownTurn)}</Tag><small>{turnState(shownTurn)}{shownTurn.input.at?' · '+shownTurn.input.at:''}</small></div>
          <Select virtual={false} aria-label="选择轮次" getPopupContainer={(node:HTMLElement)=>node.closest<HTMLElement>('.pgDrawer')??document.body} value={shownTurn.key} onChange={turn=>setDetail({turn})}
            options={turns.map(turn=>({value:turn.key,label:'第 '+turn.index+' 轮 · '+turnType(turn)}))}/>
        </div>
        <p className="turnDrawerPrompt">{shownTurn.input.text}</p>
      </>}
      <PlaygroundResponse traces={drawerRows} model={app?.model} showStatus={!shownTurn} unassociated={unassociated.length}
        onUnassociated={()=>{focusUnassociated.current=true;trigger.current=null;setDetail(undefined);setView('performance')}}/>
    </div>}
  </Drawer></>
}
