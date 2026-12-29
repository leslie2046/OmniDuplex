import {CorrelationId} from './correlation-id-view'
import {localModel,modelName,useLocalModels} from './model-display'
import {useTtsCatalog} from './tts-settings'
import {findLlmChoice,useLlmCatalog} from './llm-catalog'
import {MAX_EVENT_COUNT,MAX_EVENT_HISTORY_BYTES,RealtimeEventHistory,type WireEvent} from './realtime-event-history'
import {immediateInterruptLabel} from './interruption-labels'
import { Fragment, memo, useEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { Alert, Button, Dialog, Drawer, Empty, Icon, Input, Select, NativeSelect, Spin, Notice, Tag, Switch } from './ui'
import { currentConsoleZone, request, type Session } from './client'
import { consoleZone, zonedClock, type ConsoleTimeZone } from './console-time'
import { navigate } from './router'
import type { ApiResponse,Schema } from './api-contract'
import { Call, type InputTiming, type Line, type OutputMode, type PacketTiming,type GatewayLatency, type ToolRecord, type PlaygroundOverrides } from './call'
import { useAppDefaults } from './session-defaults'
import { LatencySummary, PlaygroundResponse } from './playground-performance'
import { PlaygroundOverrideDialog, usePlaygroundToolGrants, turnPreview } from './playground-settings'
import { recordResponseLink, usePlaygroundTurns, type LiveTrace, type ResponseLinks, type Turn } from './playground-turns'
import { LiveBrandWave, type WaveInput } from './playground-wave'
import { DuckVolumeSetting,PlaybackBufferSetting,PlaybackBufferDetails,loadDuckVolume,saveDuckVolume } from './playground-playback-setting'
import { loadPlaybackPreset,savePlaybackPreset,type PlaybackDiagnostics } from './playback-buffer'
import { appModes, isRealtimeModel, canConnectApp, type RealtimeModel } from './app-modes'
import './playground.css'
import type {ReasoningSummary} from './reasoning-summary'

type App = Schema['AppView']
type RealtimeApp = App & { model: RealtimeModel }
type Detail = { turn?: Turn; line: Line }
const settingsTabs=['model','session','client','tools'] as const
type SettingsTab=typeof settingsTabs[number]
const settingsLabels={session:'会话参数',client:'客户端设置',model:'模型配置',tools:'会话工具'}
type Phase = '未连接' | '连接中' | '通话中' | '已结束'

type PositionedTool=ToolRecord & {afterLine?:string}
const EventRow=memo(function EventRow({entry,zone}:{entry:WireEvent;zone:ConsoleTimeZone}){
  const [open,setOpen]=useState(!['input_audio_buffer.append','response.output_audio.delta'].includes(entry.type))
  return <details open={open} onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary><Icon name="ChevronRight" size={16}/><time dateTime={entry.at}>{zonedClock(entry.at,zone,true)}</time><span data-send={entry.direction==='发送'}>{entry.direction}</span>
      <code>{entry.type}</code></summary>
    {open&&<pre>{entry.raw}</pre>}
  </details>
})

function EventLog({events}:{events:RealtimeEventHistory}){
  const [history,setHistory]=useState(()=>({rows:events.snapshot(),dropped:events.dropped}))
  const {rows,dropped}=history
  const [direction,setDirection]=useState<''|WireEvent['direction']>('')
  const [type,setType]=useState('')
  const filtered=Boolean(direction||type)
  const types=useMemo(()=>[...new Set([...rows.map(row=>row.type),...(type?[type]:[])])].sort(),[rows,type])
  const visible=useMemo(()=>filtered?rows.filter(row=>(!direction||row.direction===direction)&&(!type||row.type===type)):rows,[rows,direction,type,filtered])
  const filterFocus=useRef<HTMLSelectElement>(null)
  const [confirmClear,setConfirmClear]=useState(false)
  const count=useRef<HTMLElement>(null)
  const zone=currentConsoleZone()
  useEffect(()=>{
    let revision=-1
    const refresh=()=>{
      if(revision!==events.revision){
        revision=events.revision
        setHistory({rows:events.snapshot(),dropped:events.dropped})
      }
    }
    const timer=window.setInterval(refresh,150)
    return ()=>window.clearInterval(timer)
  },[events])

  function exportEvents(){
    if(!events.length)return
    const contents=JSON.stringify(events.snapshot().map(({at,direction,type,raw})=>({
      at:zonedClock(at,zone,true),direction,type,raw
    })),null,2)
    const url=URL.createObjectURL(new Blob([contents],{type:'application/json'}))
    const stamp=new Date().toISOString().slice(0,19).replaceAll(':','-')
    const link=document.createElement('a')
    link.href=url
    link.download=`realtime-events-${stamp}Z.json`
    document.body.append(link)
    link.click()
    link.remove()
    window.setTimeout(()=>URL.revokeObjectURL(url),1000)
  }

  return <div className="eventPanel">
    <div className="eventToolbar">
      <small ref={count} tabIndex={-1}>{filtered?'显示 '+visible.length+'／保留 '+rows.length:rows.length} 条事件 · {consoleZone(zone).label}</small>
      <div className="eventActions">
        <Button type="text" danger disabled={!rows.length} icon={<Icon name="Trash2" size={16}/>} onClick={()=>setConfirmClear(true)}>清空</Button>
        <Button type="primary" disabled={!rows.length} onClick={exportEvents}>批量导出</Button>
      </div>
    </div>
    <div className="eventFilters">
      <label><small>方向</small><NativeSelect ref={filterFocus} value={direction}
        onChange={event=>setDirection(event.target.value as typeof direction)}>
        <option value="">全部方向</option><option>发送</option><option>接收</option>
      </NativeSelect></label>
      <label><small>事件类型</small><NativeSelect value={type} onChange={event=>setType(event.target.value)}>
        <option value="">全部类型</option>{types.map(value=><option key={value}>{value}</option>)}
      </NativeSelect></label>
      <Button disabled={!filtered} onClick={()=>{setDirection('');setType('');filterFocus.current?.focus()}}>重置筛选</Button>
    </div>
    <small className="eventLimits">最多保留 {MAX_EVENT_COUNT.toLocaleString('en-US')} 条或 {MAX_EVENT_HISTORY_BYTES/1024**2} MiB，先达到的限制生效。媒体只显示占位，导出只包含保留的事件。{dropped>0&&' 已移除 '+dropped+' 条较早事件。'}</small>
    {visible.length?<div className="eventLog" role="region" tabIndex={0} aria-label="Realtime 事件记录">
      {visible.map(entry=><EventRow key={entry.id} entry={entry} zone={zone}/>)}
    </div>:<p className="eventEmpty" role="status">{rows.length?'没有符合条件的事件。可重置筛选。':'暂无连接事件'}</p>}
    <Dialog title="清空 Realtime 事件？" open={confirmClear} danger okText="确认清空"
      onCancel={()=>setConfirmClear(false)}
      onOk={()=>{
        events.clear()
        setHistory({rows:[],dropped:0})
        setDirection('')
        setType('')
        setConfirmClear(false)
      }}
      afterClose={()=>{if(!rows.length)count.current?.focus({preventScroll:true})}}>
      <p>清空当前记录的全部 Realtime 事件，不限于当前筛选结果。对话和通话状态会保留，后续事件会继续记录。</p>
    </Dialog>
  </div>
}

export default function Playground({session,appId}:{session:Session;appId?:string}) {
  const list=useQuery({queryKey:['apps',session.user.id],queryFn:()=>request<App[]>('/api/me/apps')})
  const apps=list.data?.filter((a):a is RealtimeApp=>a.enabled&&isRealtimeModel(a.model)&&canConnectApp(a))??[]
  const current=appId?apps.find(a=>a.id===appId):apps[0]
  if(list.isPending)return <Spin/>
  if(list.error)return <Alert type="error" message="无法读取应用" action={<Button onClick={()=>list.refetch()}>重试</Button>}/>
  if(!apps.length)return <><h1>Playground</h1><section className="panel appOnboarding"><div><h2>开始第一次通话</h2><p>请先创建或启用一个实时语音应用。</p><Button type="primary" icon={<Icon name="Plus"/>} href="/apps">管理应用</Button></div></section></>
  return <Studio key={current?current.id+':'+current.model:appId} apps={apps} app={current} csrf={session.csrf} userId={session.user.id}/>
}

function MessageContent({line,children}:{line:Line;children?:ReactNode}){
  const [copyStatus,setCopyStatus]=useState('')
  return <div className="pgMessageBody">
      <div className="pgBubble">{line.speaker==='我'?line.text:<Markdown skipHtml remarkPlugins={[remarkGfm]}>{line.text}</Markdown>}</div>
      <div className="pgMessageActions">
        <Button type="text" aria-label="复制消息" title="复制消息" icon={<Icon name={copyStatus==='已复制'?'Check':'Copy'} size={16}/>} onClick={async()=>{
          try{await navigator.clipboard.writeText(line.text);setCopyStatus('已复制')}
          catch{setCopyStatus('请手动复制')}
        }}/>
        {children}
        {copyStatus&&<small role="status">{copyStatus}</small>}
      </div>
  </div>
}

function ReasoningCard({record}:{record:ReasoningSummary}){
  const [choice,setChoice]=useState<boolean>()
  const open=choice??record.status==='in_progress'
  const duration=record.duration_ms===undefined?'':'（用时 '+(record.duration_ms/1000).toFixed(1)+' 秒）'
  const title=record.status==='in_progress'?'正在思考':record.status==='completed'?'已思考'+duration:record.status==='cancelled'?'思考已中断':'思考未完成'
  if(record.status==='completed'&&!record.text)return <small className="pgReasoningAbsent" role="status">本轮未收到可展示的思考内容（不是思考失败，也不证明未执行思考）。</small>
  return <div className="pgReasoning" data-state={record.status}>
    <button type="button" className="pgReasoningTitle" aria-label={title} aria-expanded={open} onClick={()=>setChoice(!open)}><span className="pgReasoningIcon"><Icon name="BrainCircuit" size={16}/></span><span role="status">{title}</span><span className="pgReasoningChevron"><Icon name="ChevronRight" size={16}/></span></button>
    {open&&<div className="pgReasoningContent">{record.text||'无公开内容'}</div>}
  </div>
}

function UserMessage({line,children}:{line:Line;children?:ReactNode}){
  return <div className="pgUtterance" data-speaker="user">
    <span className="pgAvatar"><Icon name="UserRound" size={16}/></span>
    <div className="pgMessage"><small>{line.provisional?"我 · 识别中":"我"}</small><MessageContent line={line}>{children}</MessageContent></div>
  </div>
}

function AssistantGroup({children,continuation=false}:{children:ReactNode;continuation?:boolean}){
  return <div className="pgUtterance" data-speaker="assistant">
    {continuation?<span className="pgAvatar pgAvatarSpacer" aria-hidden="true"/>:<span className="pgAvatar"><Icon name="AudioLines" size={16}/></span>}
    <div className="pgMessage pgAssistantContent">{!continuation&&<small>助手</small>}{children}</div>
  </div>
}

function payload(value:string|undefined,empty:string){
  if(value===undefined)return <small>{empty}</small>
  let formatted=value
  try{formatted=JSON.stringify(JSON.parse(value),null,2)}
  catch{/* Plain text is displayed verbatim. */}
  return <pre tabIndex={0}>{formatted}</pre>
}

function ToolCall({record,logo,peers}:{record:ToolRecord;logo?:string|null;peers:ToolRecord[]}){
  const [invalidLogo,setInvalidLogo]=useState<string>()
  const hasLogo=logo&&invalidLogo!==logo&&/^data:image\/(?:png|jpeg|gif|webp|x-icon);base64,[A-Za-z0-9+/=]+$/.test(logo)
  const state=record.status==='running'?'running':record.status==='completed'?'success':'failed'
  const time=record.elapsed_ms===undefined?'':`（${record.elapsed_ms/1000}s）`
  return <details className="pgToolCall">
    <summary>
      <span className="pgToolIcon">{hasLogo?<img alt="" src={logo} onError={()=>setInvalidLogo(logo)} width={20} height={20}/>:<Icon name="Mcp" size={16}/>}</span>
      <span className="pgToolSummary"><code>{record.name}</code><span data-state={state}>
        {state==='running'?'执行中':record.status==='cancelled'?'已打断':(state==='success'?'执行成功':'执行失败')+time}
      </span></span>
      <span className="pgToolChevron"><Icon name="ChevronRight" size={16}/></span>
    </summary>
    <div className="pgToolBody">
      <div><h4>输入</h4>{payload(record.arguments,'未收到工具输入。')}</div>
      <div><h4>输出</h4>{payload(record.output,state==='running'?'等待工具返回…':'未收到工具输出。')}</div>
      <dl>
        <dt>执行耗时</dt><dd>{record.elapsed_ms===undefined?'—':record.elapsed_ms+' ms'}</dd>
        <dt>请求 ID</dt><dd><CorrelationId kind="req" value={record.request_id} peers={peers.map(t=>t.request_id)} copyLabel="复制请求 ID"/></dd>
        <dt>调用 ID</dt><dd><CorrelationId kind="call" value={record.call_id} peers={peers.map(t=>t.call_id)} copyLabel="复制调用 ID"/></dd>
      </dl>
    </div>
  </details>
}

function recordTiming<T extends object>(history:Map<string,T>,id:string,update:T){
  const current=history.get(id)
  if(current&&(Object.keys(update) as (keyof T)[]).every(key=>current[key]!==undefined||update[key]===undefined))return history
  const result=new Map(history)
  const observed=Object.fromEntries(Object.entries(current??{}).filter(([,value])=>value!==undefined))
  result.set(id,{...update,...observed})
  if(result.size>200)result.delete(result.keys().next().value!)
  return result
}

function Studio({apps,app,csrf,userId}:{apps:RealtimeApp[];app?:RealtimeApp;csrf:string;userId:number|string}) {
  const e2e=app?.model==='minicpm-o'
  const e2eSchema=useQuery({queryKey:['model-schema',userId],queryFn:()=>request<Schema['ModelCatalog']>('/api/me/apps/model-schema'),enabled:e2e})
  const e2eProfile=e2eSchema.data?.profiles['minicpm-o']
  const preferences=useAppDefaults(userId,app?.id)
  const inventoryQuery=useLocalModels(userId,Boolean(app))
  const localInventory=inventoryQuery.data
  const llmCatalog=useLlmCatalog(userId,Boolean(app?.provider_model_id))
  const asrCatalog=useQuery({queryKey:['available-api-asr-models',userId],enabled:Boolean(app?.asr_model_id),
    queryFn:()=>request<ApiResponse<'/api/me/apps/available-api-asr-models'>>('/api/me/apps/available-api-asr-models')})
  const ttsCatalog=useTtsCatalog(userId,Boolean(app?.tts_model_id),app?.tts_model_id?app.id:undefined)
  const ttsModel=ttsCatalog.data?.find(item=>item.id===app?.tts_model_id)
  const llmChoice=findLlmChoice(llmCatalog.choices,app?.provider_model_id??null,Boolean(app?.asr_model_id||app?.tts_model_id))
  const asrModel=asrCatalog.data?.find(item=>item.id===app?.asr_model_id)
  const localLabel=(role:Parameters<typeof localModel>[2])=>inventoryQuery.isPending?'读取中…':inventoryQuery.isError?'型号读取失败':localModel(localInventory,app,role)??'型号未上报'
  const llmLabel=app?.provider_model_id&&app.provider_model_id!=='local-llm'
    ?llmChoice?(llmChoice.model_id==='local'?localLabel('llm'):modelName(llmChoice)):llmCatalog.isPending?'读取中…':'当前绑定不可用'
    :localLabel('llm')
  const asrLabel=app?.asr_model_id?asrModel?modelName(asrModel):asrCatalog.isPending?'读取中…':'当前绑定不可用':localLabel('asr')
  const ttsLabel=app?.tts_model_id?ttsModel?modelName(ttsModel):ttsCatalog.isPending?'读取中…':'当前绑定不可用':localLabel('tts')
  const grants=usePlaygroundToolGrants(e2e?undefined:app?.id,userId)
  const authorized=grants.data?.tools.filter(tool=>tool.selected)??[]
  const defaults=preferences.data&&{
    ...preferences.data.service_defaults,
    ...Object.fromEntries(Object.entries(preferences.data.defaults).filter(([,value])=>value!=null))
  } as Schema['SessionDefaults']|undefined
  const thinkingCapability=llmChoice?.profile?.model_properties?.app_thinking
  const thinkingRule=llmChoice?.profile?.llm_thinking_parameters?.find(p=>p.name==='enable_thinking')
  const thinkingConfigured=defaults?.llm_thinking_parameters?.enable_thinking??thinkingRule?.default
  const thinkingLabel=thinkingCapability?.mode==='fixed'?'固定开启（模型声明）':
    thinkingConfigured===true?'开启（配置）':thinkingConfigured===false?'关闭（配置）':'沿用默认'
  const active=useRef<Call|null>(null)
  const level=useRef<WaveInput>({rms:0,sampledAt:-Infinity})
  const [phase,setPhase]=useState<Phase>('未连接')
  const [muted,setMuted]=useState(false)
  const [interruptible,setInterruptible]=useState(false)
  const [overrides,setOverrides]=useState<PlaygroundOverrides>({})
  const [activeTurn,setActiveTurn]=useState<PlaygroundOverrides['turn']>()
  const [adjust,setAdjust]=useState(false)
  const [playbackPreset,setPlaybackPreset]=useState(loadPlaybackPreset)
  const playbackDiagnostics=useRef<PlaybackDiagnostics|undefined>(undefined)
  const [duckVolume,setDuckVolume]=useState(loadDuckVolume)
  const [settingsTab,setSettingsTab]=useState<SettingsTab>('model')
  function navigateSettingsTab(event:KeyboardEvent,active:SettingsTab){
    if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key))return
    event.preventDefault()
    const target=event.key==='Home'?settingsTabs[0]:event.key==='End'?'tools':settingsTabs[(settingsTabs.indexOf(active)+(event.key==='ArrowRight'?1:settingsTabs.length-1))%settingsTabs.length]
    setSettingsTab(target)
    event.currentTarget.parentElement?.querySelector<HTMLElement>('#pg-settings-tab-'+target)?.focus()
  }
  const [textOnly,setTextOnly]=useState(false)
  const [outputDraft,setOutputDraft]=useState<boolean>()
  const [speechEnabled,setSpeechEnabled]=useState(false)
  const [outputMode,setOutputMode]=useState<OutputMode>()
  const [outputNotice,setOutputNotice]=useState('')
  const [soundBlocked,setSoundBlocked]=useState(false)
  const [waiting,setWaiting]=useState(false)
  const [textNotice,setTextNotice]=useState('')
  const [activity,setActivity]=useState('')
  const [draft,setDraft]=useState('')
  const draftRevision=useRef(0)
  const speechDraftRevision=useRef<number|undefined>(undefined)
  const [lines,setLines]=useState<Line[]>([])
  const [conversationNotices,setConversationNotices]=useState<{id:number;afterLine?:string;message:string;kind:'output'|'error' }[]>([])
  const [instructions,setInstructions]=useState<string>()
  const [config,setConfig]=useState(true)
  const [showEvents,setShowEvents]=useState(false)
  const [traces,setTraces]=useState<LiveTrace[]>([])
  const [links,setLinks]=useState<ResponseLinks>({})
  const [detail,setDetail]=useState<Detail>()
  const [tools,setTools]=useState<PositionedTool[]>([])
  const [events]=useState(()=>new RealtimeEventHistory())
  const [inputs,setInputs]=useState(new Map<string,InputTiming>())
  const [packets,setPackets]=useState(new Map<string,PacketTiming>())
  const [gatewayLatencies,setGatewayLatencies]=useState(new Map<string,GatewayLatency>())
  const trigger=useRef<HTMLElement>(null)
  const logRef=useRef<HTMLDivElement>(null)
  const {turns,entries}=usePlaygroundTurns(lines,links,traces)
  const connected=phase==='通话中'
  const busy=connected||phase==='连接中'
  const voice=connected&&!textOnly
  const canOverride=defaults?.allow_override===true
  const effective=canOverride?overrides:{}
  const overlap=effective.overlap_policy??defaults?.overlap_policy
  const prompt=instructions??defaults?.instructions??''
  const semantic=!textOnly&&overlap==='semantic_interrupt'
  const auraText=textOnly&&app?.model==='aura'
  const defaultAudio=e2e?true:auraText&&canOverride?false:defaults?.output_audio??!auraText
  const desiredAudio=canOverride&&app?.model==='cascade'?(outputDraft??defaultAudio):defaultAudio
  const audioOn=connected?outputMode?.audio??desiredAudio:desiredAudio
  const semanticSupported=preferences.data?.semantic_interrupt_supported!==false
  const turnSupported=Boolean(preferences.data?.smart_turn_presets&&preferences.data.semantic_interrupt_supported===true)
  const turnOverride=busy?activeTurn:!textOnly&&turnSupported?effective.turn:undefined
  const turn=turnPreview(preferences.data,defaults,turnOverride)
  const semanticActive=app?.model==='cascade'&&semantic&&semanticSupported
  const showDuck=Boolean(semanticActive&&audioOn)
  const incompatible=e2e?(!preferences.data||preferences.isError):(!textOnly&&!!effective.turn&&!turnSupported)||(!canOverride&&defaults?.output_text===false)||(semantic&&!semanticSupported)||(auraText&&desiredAudio)
  const canChangeOutput=Boolean(app&&canOverride&&(connected?outputMode?.canUpdate:
    phase!=='连接中'&&app.model==='cascade'))
  const speechReason=!app?'应用不可用或无权访问，请重新选择。':!connected?'请先连接语音输出会话':!audioOn?'开启语音输出后可使用文字播报。':
    outputMode?.pending||outputMode?.unknown?'等待语音输出确认':!speechEnabled?'当前会话未确认播报能力。':
      lines.some(line=>line.speech?.active)?'已有播报任务':!draft.trim()?'请先输入要播报的文字':''
  const pendingSend=!connected||(waiting&&app?.model!=='cascade')||outputMode?.pending||outputMode?.unknown
  useEffect(()=>{
    const leave=()=>active.current?.stop()
    window.addEventListener('pagehide',leave)
    return ()=>{window.removeEventListener('pagehide',leave);leave()}
  },[])
  useEffect(()=>{if(logRef.current)logRef.current.scrollTop=logRef.current.scrollHeight},[lines,tools,conversationNotices])

  function start(){
    if(!app||active.current||incompatible)return
    setWaiting(false)
    setTextNotice('')
    setActivity('')
    setActiveTurn(turnOverride)
    setPhase('连接中')
    setMuted(false)
    setInterruptible(false)
    setOutputMode(undefined)
    setOutputNotice('')
    setSoundBlocked(false)
    setLines([])
    setConversationNotices([])
    events.clear()
    setTools([])
    setTraces([])
    setLinks({})
    setInputs(new Map())
    setPackets(new Map())
    setGatewayLatencies(new Map())
    setDetail(undefined)
    playbackDiagnostics.current=undefined
    level.current={rms:0,sampledAt:-Infinity}
    const seenLines=new Set<string>()
    let lastLine:string|undefined
    let nextNotice=0
    function addNotice(message:string,kind:'output'|'error'){
      const notice={id:nextNotice++,afterLine:lastLine,message,kind}
      setConversationNotices(previous=>[...previous,notice])
    }
    const call=new Call({
      waiting:setWaiting,
      textIgnored:ids=>setLines(previous=>previous.map(line=>
        line.speaker==='我'&&line.channel==='text'&&line.inputId&&ids.has(line.inputId)?{...line,ignored:true}:line)),
      textNotice:setTextNotice,
      activity:setActivity,
      speechCapability:setSpeechEnabled,
      // An explicit rejection before a response starts restores only an untouched draft.
      speechRejected:text=>{
        if(speechDraftRevision.current===draftRevision.current)setDraft(previous=>previous||text)
        speechDraftRevision.current=undefined
      },
      playbackDiagnostics:metrics=>{playbackDiagnostics.current=metrics},
      interruptible:setInterruptible,
      level:rms=>{level.current.rms=rms;level.current.sampledAt=performance.now()},
      response:record=>{
        setLinks(previous=>recordResponseLink(previous,record))
        if(record.status==='cancelled'){
          const endedAt=performance.now()
          setTools(previous=>previous.map(t=>t.responseId===record.id&&t.status==='running'
            ?{...t,status:'cancelled',endedAt}:t))
        }
      },
      performance:record=>setTraces(previous=>[...previous.filter(r=>r.id!==record.id).slice(-99),record]),
      inputTiming:(id,row)=>setInputs(previous=>recordTiming(previous,id,row)),
      packetTiming:(id,row)=>setPackets(previous=>recordTiming(previous,id,row)),
      gatewayLatency:(id,row)=>setGatewayLatencies(previous=>{
        const next=new Map(previous);next.set(id,row);if(next.size>200)next.delete(next.keys().next().value!);return next
      }),
      tool:record=>{
        // Capture the first appearance, even when React batches multiple socket callbacks.
        const afterLine=lastLine
        setTools(previous=>{
          const old=previous.find(item=>item.call_id===record.call_id)
          if(!old)return [...previous,{...record,afterLine}]
          if(old.request_id!==record.request_id||old.responseId!==record.responseId||
            old.status!=='running'||record.status==='running')return previous
          const patch=Object.fromEntries(Object.entries(record).filter(([,value])=>value!==undefined))
          return previous.map(item=>item===old?{...item,...patch}:item)
        })
      },
      connected:()=>{
        setPhase('通话中')
      },
      output:mode=>{
        setOutputMode(mode)
        if(!mode.pending&&!mode.unknown)setOutputDraft(mode.audio)
      },
      outputChanged:message=>addNotice(message,'output'),
      turnFailed:message=>addNotice(message,'error'),
      audioBlocked:setSoundBlocked,
      event:(direction,type,payload,characters,binaryBytes)=>events.append(direction,type,payload,characters,binaryBytes),
      ended:message=>{
        const endedAt=performance.now()
        setTools(previous=>previous.map(t=>t.status==='running'?{...t,status:'cancelled',endedAt}:t))
        setSpeechEnabled(false)
        speechDraftRevision.current=undefined
        active.current=null
        setActiveTurn(undefined)
        setPhase('已结束')
        setLines(previous=>previous.filter(line=>!line.provisional))
        if(message)addNotice(message,'error')
      },
      discardTranscript:id=>{seenLines.delete(id);if(lastLine===id)lastLine=undefined;setLines(previous=>previous.filter(row=>row.id!==id||!row.provisional))},
      reasoning:record=>setLines(previous=>{
        const index=previous.findIndex(line=>line.id===record.id&&line.channel==='reasoning')
        const line:Line={id:record.id,speaker:'助手',channel:'reasoning',text:'',responseId:record.responseId,reasoning:record}
        const anchor=index<0?previous.findIndex(row=>row.responseId===record.responseId&&!row.reasoning):-1
        const next=index>=0?previous.map((old,i)=>i===index?line:old):
          anchor>=0?[...previous.slice(0,anchor),line,...previous.slice(anchor)]:[...previous,line]
        const retained=new Set(next.filter(row=>row.reasoning).slice(-32).map(row=>row.id))
        return next.filter(row=>!row.reasoning||retained.has(row.id))
      }),
      transcript:(line,append)=>{
        // Keep whitespace deltas inside a real reply, never create a blank tool bubble.
        if(!seenLines.has(line.id)&&!line.text.trim())return
        if(!seenLines.has(line.id)){
          seenLines.add(line.id)
          lastLine=line.id
        }
        setLines(previous=>{
          const index=previous.findIndex(row=>row.id===line.id)
          if(index<0)return [...previous,line]
          const old=previous[index]
          if(old.channel!==line.channel)return previous
          const next=previous.slice()
          next[index]={...old,...line,inputId:line.inputId??old.inputId,responseId:line.responseId??old.responseId,text:append?old.text+line.text:line.text}
          return next
        })
      },
    },textOnly,playbackPreset,Boolean(thinkingCapability&&(thinkingCapability.mode==='fixed'||thinkingConfigured===true)))
    active.current=call
    void call.start(app.id,app.model,csrf,defaults?.allow_override===false?'':instructions??'',
      desiredAudio,e2e?{}:semanticActive?{...effective,duck_volume:duckVolume}:effective,defaults?.vad_mode??'semantic_vad',
      semantic&&defaults?.overlap_policy==='semantic_interrupt'&&!effective.overlap_policy)
  }

  function submitText(){
    if(pendingSend||!draft.trim())return
    if(active.current?.sendText(draft))setDraft('')
  }

  function submitSpeech(){
    if(speechReason)return
    if(active.current?.speak(draft)){
      speechDraftRevision.current=draftRevision.current
      setDraft('')
    }
  }

  function toggleOutput(){
    if(!canChangeOutput||outputMode?.pending)return
    if(connected){active.current?.changeOutput();return}
    setOutputDraft(!audioOn)
    setOutputMode(undefined)
    setOutputNotice(audioOn?'已切换至文本输出模式':'已切换至语音＋文本输出')
  }

  function timing(line:Line,turn?:Turn){
    const inputId=turn?.input.inputId
    const responses=new Set(line.responseId?[line.responseId]:[])
    if(inputId)for(const [response,link] of Object.entries(links))if(link.inputId===inputId&&!link.conflict)responses.add(response)
    const observed=[...responses].flatMap(response=>packets.get(response)??[])
    function first(key:keyof PacketTiming){
      const values=observed.flatMap(mark=>mark[key]===undefined?[]:[mark[key]])
      return values.length?Math.min(...values):undefined
    }
    const gatewayFirst=(name:keyof GatewayLatency)=>{
      const sample=[...responses].flatMap(id=>{const value=gatewayLatencies.get(id)?.[name];return typeof value==='number'&&Number.isFinite(value)&&value>=0?[value]:[]})
      return sample.length?Math.min(...sample):null
    }
    return {input:inputId?inputs.get(inputId):undefined,packet:{textAt:first('textAt'),audioAt:first('audioAt')},
      gateway:{ttft_ms:gatewayFirst('ttft_ms'),ttfa_ms:gatewayFirst('ttfa_ms')},typed:turn?.input.channel==='text'}
  }

  const visibleTurn=detail?.turn?turns.find(turn=>turn.key===detail.turn?.key):undefined
  const visibleTraces=detail?traces.filter(trace=>trace.responseId&&trace.responseId===detail.line.responseId&&
    (!visibleTurn||!trace.session_id||!trace.input_ref)):[]
  const drawerTraces=visibleTurn?.traces.length?visibleTurn.traces:visibleTraces
  const turnByInput=new Map<string,Turn|null>()
  for(const turn of turns){
    const id=turn.input.inputId
    if(id)turnByInput.set(id,turnByInput.has(id)?null:turn)
  }
  const responseLines=new Map(lines.flatMap(line=>line.responseId&&!line.reasoning?[[line.responseId,line] as const]:[]))
  const toolsByTurn=new Map<string,ToolRecord[]>()
  const toolsAfter=new Map<string|undefined,ToolRecord[]>()
  for(const tool of tools){
    const link=tool.responseId&&Object.hasOwn(links,tool.responseId)?links[tool.responseId]:undefined
    const input=link?.inputId??tool.inputId
    const turn=input?turnByInput.get(input):undefined
    const response=tool.responseId?responseLines.get(tool.responseId):undefined
    const conflicting=link?.conflict||Boolean(link?.inputId&&tool.inputId&&link.inputId!==tool.inputId)
    let anchor=response?.id
    if(turn&&!conflicting){
      const batch=toolsByTurn.get(turn.key)??[]
      batch.push(tool)
      toolsByTurn.set(turn.key,batch)
      const previousReply=turn.messages.find(message=>message.id===tool.afterLine)
      anchor=previousReply?.id??turn.input.id
    }else if(conflicting){
      anchor=undefined
    }
    const group=toolsAfter.get(anchor)
    if(group)group.push(tool)
    else toolsAfter.set(anchor,[tool])
  }
  const noticesAfter=new Map<string|undefined,typeof conversationNotices>()
  for(const notice of conversationNotices){
    const group=noticesAfter.get(notice.afterLine)
    if(group)group.push(notice)
    else noticesAfter.set(notice.afterLine,[notice])
  }
  function noticeRows(after?:string){
    return noticesAfter.get(after)?.map(notice=><small key={'notice:'+notice.id} className="pgSystemNotice" data-kind={notice.kind} role={notice.kind==='error'?'alert':'status'}>{notice.message}</small>)
  }
  function toolRow(tool:ToolRecord){
    const logo=authorized.find(grant=>grant.name===tool.name)?.icon_data
    const record=phase==='已结束'&&tool.status==='running'?{...tool,status:'cancelled'}:tool
    return <ToolCall key={'tool:'+tool.call_id} record={record} logo={logo} peers={tools}/>
  }
  function toolRows(afterLine:string|undefined){
    const group=toolsAfter.get(afterLine)
    return group&&<div key={'tools:'+afterLine} className="pgAssistantTools">{group.map(toolRow)}</div>
  }
  function performanceButton(line:Line,turn?:Turn,label?:string){
    return <Button type="text" className="pgPerfButton" aria-label={turn?'第 '+turn.index+' 轮性能指标':'查看本次回复性能指标'}
      icon={<Icon name="Activity" size={16}/>} onClick={(event:MouseEvent<HTMLElement>)=>{
        trigger.current=event.currentTarget
        setDetail({turn,line})
      }}>{label??<LatencySummary {...timing(line,turn)}/>}</Button>
  }
  function reply(line:Line,turn?:Turn){
    if(line.reasoning)return <ReasoningCard key={line.id} record={line.reasoning}/>
    return <MessageContent key={line.id} line={line}>
      {(!turn||turn.messages.filter(row=>!row.reasoning).at(-1)===line)&&performanceButton(line,turn)}
    </MessageContent>
  }

  function turnReplies(entry:Turn){
    const nodes:ReactNode[]=[]
    let group:ReactNode[]=[]
    let continuation=false
    const initialTools=toolRows(entry.input.id)
    if(initialTools)group.push(initialTools)
    if(!entry.messages.length&&toolsByTurn.has(entry.key)){
      const stopped=entry.cancelled||toolsByTurn.get(entry.key)?.some(t=>t.status==='cancelled')
      group.push(<Fragment key="waiting">{performanceButton(entry.input,entry,stopped?'已打断 · 查看性能':'等待工具 · 查看性能')}</Fragment>)
    }
    let nextGroup=0
    function flush(){
      if(!group.length)return
      nodes.push(<AssistantGroup key={'group:'+nextGroup++} continuation={continuation}>{group}</AssistantGroup>)
      group=[]
      continuation=true
    }
    for(const line of entry.messages){
      group.push(reply(line,entry),toolRows(line.id))
      if(noticesAfter.has(line.id)){
        flush()
        nodes.push(...noticeRows(line.id)!)
      }
    }
    flush()
    return nodes
  }

  return <>
    <div className="title pgHeading">
      <h1>Playground</h1>
      <Button icon={<Icon name="SlidersHorizontal" size={16}/>} aria-expanded={config} aria-controls={config?'labControls':undefined} onClick={()=>setConfig(!config)}>{config?'收起配置':'展开配置'}</Button>
    </div>
    <div className={config?'studio expanded':'studio'}>
      <section className="panel pgChat" aria-label="Playground 对话">
        <div className="pgChatHead">
          <div className="identity labPicker"><i><Icon name="Headset" size={24}/></i><div>
            <Select variant="borderless" aria-label="调试应用" disabled={busy} value={app?.id} placeholder="选择应用"
              options={apps.map(a=>({value:a.id,label:a.name}))} onChange={id=>navigate('/playground/'+id)}/>
            {app&&<small>{appModes[app.model]} · {app.model}</small>}
          </div></div>
          <div className="pgChatWaveSlot" aria-hidden="true">{voice&&!e2e&&<LiveBrandWave level={level} muted={muted}/>}</div>
          <div className="tools pgChatStatus"><span className={'state '+(connected&&!muted?'active':'')} role="status">{connected?(textOnly?'文字会话':muted?'麦克风已静音':'通话中'):phase}</span>
            <Button type="text" aria-label="查看 Realtime 事件" title="Realtime 事件" icon={<Icon name="Terminal" size={16}/>} onClick={()=>setShowEvents(true)}/>
          </div>
        </div>
        <div ref={logRef} className="pgConversation" role="log" aria-label="对话消息" aria-live="off">
          {e2e&&<div className="pgNativeVoice" role="status"><div className="pgNativeWave">{voice?<LiveBrandWave level={level} muted={muted}/>:<Icon name="AudioLines" size={32}/>}</div><b>{connected?(muted?'麦克风已静音':activity||'正在聆听'):'原生端到端语音'}</b><small>{connected?'生成与播放分别跟踪；停止只影响当前响应。':'开始通话，体验原生端到端语音交互。'}</small></div>}{!e2e&&!entries.length&&!tools.length&&!conversationNotices.length&&<Empty description="选择输入方式，然后开始通话。"/>}
          {toolsAfter.has(undefined)&&<AssistantGroup>{toolRows(undefined)}</AssistantGroup>}
          {noticeRows()}
          {entries.map(entry=>{
            if(!('input' in entry)&&entry.speech)return <Fragment key={entry.id}>
              <div className="pgUtterance" data-speaker="assistant">
                <span className="pgAvatar"><Icon name="Volume2" size={16}/></span>
                <div className="pgMessage">
                  <div className="tools"><small>助手 · 文字播报</small><small className="pgSpeechStatus" role="status">{entry.speech.status}</small>
                    {entry.speech.active&&<Button type="text" danger disabled={entry.speech.status==='取消中'}
                      onClick={()=>active.current?.cancelSpeech()}>取消播报</Button>}</div>
                  <div className="pgBubble pgSpeechText">{entry.text}</div>
                </div>
              </div>{noticeRows(entry.id)}
            </Fragment>
            if(!('input' in entry))return <Fragment key={entry.id}>
              <AssistantGroup>{reply(entry)}{toolRows(entry.id)}</AssistantGroup>{noticeRows(entry.id)}
            </Fragment>
            return <article className="pgTurn" key={entry.key} aria-label={'第 '+entry.index+' 轮'}>
              <UserMessage line={entry.input}>
                {!entry.messages.length&&(entry.input.inputId&&inputs.get(entry.input.inputId)?.ignored?
                  performanceButton(entry.input,entry,'已忽略 · 查看判定耗时'):
                  entry.input.ignored&&<small>已忽略</small>)}
              </UserMessage>
              {noticeRows(entry.input.id)}
              {turnReplies(entry)}
            </article>
          })}
        </div>
        <form className="pgComposer" aria-label="消息输入" onSubmit={event=>{event.preventDefault();submitText()}}>
          {!app&&<Alert type="warning" message="应用不可用或无权访问，请重新选择。"/>}
          {!e2e&&<Input.TextArea aria-label="输入消息" rows={2} maxLength={500} value={draft}
            placeholder={connected?'输入消息…':'可先写草稿，开始通话后发送'} onChange={event=>{draftRevision.current++;setDraft(event.target.value)}}
            onKeyDown={event=>{
              if(event.key==='Enter'&&!event.shiftKey&&!event.nativeEvent.isComposing&&event.keyCode!==229){event.preventDefault();submitText()}
            }}/>}
          <div className="pgComposerActions"><div className="tools">
            {!busy&&<Button type="primary" disabled={!app||incompatible} icon={<Icon name="Phone" size={16}/>} onClick={start}>开始通话</Button>}
            {busy&&<Button type="primary" danger icon={<Icon name="PhoneOff" size={16}/>} onClick={()=>active.current?.stop()}>
              {phase==='连接中'?'取消连接':'结束通话'}</Button>}
            {e2e?<Tag>语音输入 · 语音 + 文本输出</Tag>:<Select className="pgInputMode" aria-label="输入模式" disabled={busy} virtual={false}
              value={textOnly?'text':'voice'} options={[{value:'voice',label:'语音＋文本输入'},{value:'text',label:'仅文本输入'}]}
              onChange={value=>{setTextOnly(value==='text');setOutputNotice('')}}/>}
            {voice&&<><Button type="text" aria-label={muted?'取消静音':'静音'} title={muted?'取消静音':'静音'} aria-pressed={muted}
              icon={<Icon name={muted?'MicOff':'Mic'} size={16}/>} onClick={()=>{active.current?.mute(!muted);setMuted(!muted)}}/>
              <Button type="text" aria-label={e2e?'停止当前回复':'打断回复'} title={e2e?'停止当前回复':'打断回复'} disabled={!interruptible} icon={<Icon name="MessageCutoff" size={16}/>} onClick={()=>active.current?.interrupt()}/></>}
          </div>
          {!e2e&&<div className="tools">
            <Button type="text" aria-label="语音输出" aria-pressed={audioOn} aria-busy={outputMode?.pending===true}
              aria-disabled={outputMode?.pending===true||!canChangeOutput} disabled={!canChangeOutput}
              title={!canChangeOutput?'当前配置不支持切换语音输出':audioOn?'关闭语音输出':'开启语音输出'}
              icon={<Icon name={audioOn?'Volume2':'VolumeX'} size={16}/>} onClick={toggleOutput}/>
            <Button type="text" htmlType="button" aria-label="文字播报" title={speechReason||'文字播报（直接朗读输入内容）'} disabled={!!speechReason}
              icon={<Icon name="TextSpeech" size={20}/>} onClick={submitSpeech}/>
            <Button type="primary" htmlType="submit" aria-label="发送文字" title="发送文字" disabled={!app||!draft.trim()||pendingSend} icon={<Icon name="Send" size={16}/>}/>
          </div>}</div>
          <small className="pgOutputNotice" data-connected={connected} role="status">{outputMode?.message||(connected&&soundBlocked?'播放已暂停，请启用声音后继续。':'')||
            (connected&&textNotice)||outputNotice||(connected&&!waiting&&activity)||
            (!busy&&incompatible?'当前输出与已授权的应用输出或语义打断策略不兼容，请先调整配置。':
              connected&&!e2e&&!canChangeOutput&&!outputMode?.unknown?'当前会话未开放语音输出切换。':'')}</small>
          {soundBlocked&&<Button type="link" onClick={()=>void active.current?.enablePlayback()}>启用声音</Button>}
        </form>

      </section>
      {config&&<div className="labConfig" id="labControls">
        <section className="panel">
          <div className="pgSettingsTabs" role="tablist" aria-label="Playground 配置">
            {settingsTabs.map(id=><Button key={id}
              type="text" role="tab" id={'pg-settings-tab-'+id} aria-selected={id===settingsTab}
              aria-controls={'pg-settings-'+id} tabIndex={id===settingsTab?0:-1}
              onClick={()=>setSettingsTab(id)} onKeyDown={event=>navigateSettingsTab(event,id)}>
              {settingsLabels[id]}
            </Button>)}
          </div>
          <div id="pg-settings-session" className="appForm" role="tabpanel" tabIndex={0} hidden={settingsTab!=='session'} aria-labelledby="pg-settings-tab-session">
          <div className="title"><h2>会话参数</h2>{app&&!e2e&&<Button type="link" icon={<Icon name="SlidersHorizontal" size={16}/>} disabled={busy||!canOverride} onClick={()=>setAdjust(true)}>调整</Button>}</div>
          <small>{busy?'会话已连接，结束通话后可调整。':'调整只用于下次调试连接，不改应用默认值。'}</small>
          {!e2e&&<div className="pgSettingsSection"><h3>轮次与打断</h3>
            <dl><dt>打断策略</dt><dd>{auraText?'不适用':overlap==='semantic_interrupt'?'语义打断':overlap==='listen_only'?'播放期间聆听':overlap==='barge_in_on_speech'?immediateInterruptLabel:'服务默认'}</dd>
              <dt>轮次检测</dt><dd>{textOnly?'不适用':turn.mode}</dd>
              {!textOnly&&turn.preset&&<><dt>{turn.mode==='VAD'?'结束静音时长':'轮次判停'}</dt><dd>{turn.preset}</dd></>}
            </dl>
            {!textOnly&&turn.detail&&<details className="pgSettingsSection"><summary>轮次参数</summary><small>{turn.detail}</small></details>}
            {!textOnly&&<small>{turnOverride?(connected?'临时轮次参数 · 已生效':busy?'临时轮次参数 · 等待服务确认':'临时调整 · 下次连接生效'):'应用配置'}</small>}
            {!textOnly&&effective.turn&&!turnSupported&&<Notice>当前路由未确认支持临时轮次调整，请恢复应用轮次设置后连接。<Button type="link" disabled={busy} onClick={()=>setOverrides(previous=>({...previous,turn:undefined}))}>恢复应用轮次设置</Button></Notice>}
          </div>}
          <label className="pgPrompt">对话 · 系统提示词{e2e&&<span className="tools"><Switch aria-label="临时系统提示词" checked={instructions!==undefined} disabled={busy||!canOverride} onChange={on=>setInstructions(on?defaults?.instructions??'':undefined)}/></span>}<Input.TextArea rows={3} maxLength={8000} value={prompt} readOnly={busy||!canOverride||e2e&&instructions===undefined} aria-label="系统提示词"
            onChange={e=>setInstructions(e.target.value)}/></label>
          <small>{defaults?.allow_override===false?'应用禁止客户端覆盖。':instructions===undefined?'应用默认 · 修改后用于下次调试连接':'临时提示词用于下次调试连接。'}</small>
          {!busy&&canOverride&&instructions!==undefined&&<Button type="link" onClick={()=>setInstructions(undefined)}>恢复应用提示词</Button>}
          {preferences.error&&<Notice>暂时无法读取配置预览，实际参数以网关为准。</Notice>}
          </div>
          <div id="pg-settings-client" className="appForm" role="tabpanel" tabIndex={0} hidden={settingsTab!=='client'} aria-labelledby="pg-settings-tab-client">
            <PlaybackBufferSetting preset={playbackPreset} locked={busy} audioOut={audioOn}
              update={value=>{setPlaybackPreset(value);savePlaybackPreset(value)}}/>
            {showDuck&&<DuckVolumeSetting value={duckVolume} locked={busy}
              update={value=>{setDuckVolume(value);saveDuckVolume(value)}}/>}
            <PlaybackBufferDetails preset={playbackPreset}/>
          </div>
          <div id="pg-settings-model" className="appForm pgModels" role="tabpanel" tabIndex={0} hidden={settingsTab!=='model'} aria-labelledby="pg-settings-tab-model">
            <h2>模型配置</h2>
            {e2e?<><dl><dt>推理模式</dt><dd>端到端</dd><dt>本地模型</dt><dd>{e2eProfile?.models?.[0]??'型号未声明'}</dd><dt>音色</dt><dd>模型默认</dd></dl><div className="tools">{e2eProfile?.features.map(feature=><Tag key={feature}>{feature}</Tag>)}</div></>:app?<dl><dt>推理模式</dt><dd>{appModes[app.model]}</dd><dt>语音识别</dt><dd>{asrLabel}{asrModel?.profile?.model_properties?.asr_mode==="streaming"&&<Tag>STREAM-ASR</Tag>}</dd>
              <dt>语言模型</dt><dd>{llmLabel}</dd>{thinkingCapability&&defaults?<><dt>深度思考</dt><dd>{thinkingLabel}</dd></>:null}<dt>语音合成</dt><dd>{ttsLabel}</dd>
              {app.model!=='aura'&&<><dt>响应判定</dt><dd>{localLabel('judge')}</dd></>}
            </dl>:<small>请选择应用。</small>}
          </div>
          <div id="pg-settings-tools" className="appForm" role="tabpanel" tabIndex={0} hidden={settingsTab!=='tools'} aria-labelledby="pg-settings-tab-tools">
          <div className="title"><h2>会话工具</h2>{app&&<small>应用内授权</small>}</div>
          {e2e?<Notice>当前端到端模型未开放 MCP/FC 工具。</Notice>:!app?<small>请选择应用。</small>:grants.isPending?<small>正在加载已授权工具…</small>:grants.isError?<Alert type="error" message="无法读取应用工具授权"
            action={<Button type="link" onClick={()=>void grants.refetch()}>重试</Button>}/>:
            <details className="pgSettingsSection"><summary>已授权工具 <small>{authorized.length} 项</small></summary>
              {authorized.length?<ul className="pgToolGrants" aria-label="已授权工具">{authorized.map(tool=><li key={tool.id}>
                <div><code>{tool.name}</code><small>{tool.server}</small></div>
                <small>{!grants.data?.executor_enabled?'执行器未启用':tool.available?'已授权':'暂不可用'}</small>
              </li>)}</ul>:<small>当前应用未授权云端工具。</small>}
            </details>}
            {!e2e&&<details className="pgSettingsSection"><summary>调用限制</summary><dl><dt>最大调用轮数</dt><dd>{defaults?.max_tool_rounds??'服务默认'}</dd><dt>结果等待</dt><dd>{defaults?.tool_result_timeout_s!=null?defaults.tool_result_timeout_s+' 秒':'服务默认'}</dd></dl>
              <small>显示应用配置，不修改授权或网关独立限制。</small></details>}
          </div>
        </section>
      </div>}
    </div>
    {app&&!e2e&&defaults&&<PlaygroundOverrideDialog app={app} userId={userId} open={adjust} baseline={defaults} semanticSupported={semanticSupported} initial={overrides} preferences={preferences.data} textOnly={textOnly}
      onClose={()=>setAdjust(false)} onApply={value=>{setOverrides(value);setAdjust(false)}}/>}
    <Dialog title="Realtime 事件" width="min(1120px, calc(100% - 2 * var(--od-space-4)))"
      open={showEvents} footer={null} onCancel={()=>setShowEvents(false)}>
      {showEvents&&<EventLog events={events}/>}
    </Dialog>
    <Drawer variant="performance" closable={{placement:'end'}} title={visibleTurn?'第 '+visibleTurn.index+' 轮 · 性能指标':'回复性能指标'}
      open={Boolean(detail)} returnFocus={trigger} onClose={()=>setDetail(undefined)}>
      {detail&&<div className="pgDrawer"><PlaygroundResponse key={visibleTurn?.key??detail.line.id} traces={drawerTraces} model={app?.model}
        turn={visibleTurn} tools={visibleTurn?toolsByTurn.get(visibleTurn.key):undefined}
        {...timing(detail.line,visibleTurn)}/></div>}
    </Drawer>
  </>
}
