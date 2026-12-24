import {historyModel} from './model-display'
import {immediateInterruptLabel} from './interruption-labels'
import {useEffect,useLayoutEffect,useRef,useState,type RefObject} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Drawer,Icon,Notice,Spin} from './ui'
import {currentConsoleZone,request,formatTime,ApiError} from './client'
import {consoleZone} from './console-time'
import type {Schema} from './api-contract'
import {HistoryPerformance} from './performance'
import {Conversation,useConversation} from './session-conversation'
import './session-history.css'

type Detail=Schema['SessionDetail']
type DrawerOptions={onClose:()=>void;returnFocus:RefObject<HTMLElement|null>}
const reasons:Record<string,string> = {
  client_closed:'客户端关闭',upstream_closed:'推理服务关闭',revoked:'访问权限失效',lease_expired:'连接租约过期（异常回收）',
  invalid_frame:'消息格式或参数不受支持',upstream_error:'推理服务异常',authorization_error:'权限复核异常'
}
const source=(d:Detail)=>d.source==='browser'?'浏览器':'SDK'
const mode=(d:Detail)=>d.model==='cascade'?'全级联':d.model==='aura'?'AURA 2':d.model||'未记录'
const stamp=(s:string|null)=>s?formatTime(s):'未记录'
function duration(d:Detail){
  const n=d.duration_seconds
  if(n==null)return '未记录'
  return [Math.floor(n/3600),Math.floor(n/60)%60,n%60].map(v=>String(v).padStart(2,'0')).join(':')
}

function Status({data:d}:{data?:Detail}){
  if(!d)return null
  return <span className={'state '+(d.active?'active':d.status==='failed'?'pending':'')}>
    {d.status==='open'?(d.active?'进行中':'状态未知'):d.status==='ended'?'已结束':'失败'}</span>
}

function SessionId({id}:{id:string}){
  const [result,setResult]=useState('')
  return <div className="sessionId"><code>{id}</code>
    <Button type="text" aria-label="复制会话 ID" icon={<Icon name="Copy" size={16}/>} onClick={async()=>{
      try{await navigator.clipboard.writeText(id);setResult('已复制')}catch{setResult('请手动复制')}
    }}/><small role="status">{result}</small></div>
}

function Parameters({data:d}:{data:Detail}){
  const p=d.parameters
  return <div className="sessionParameters">
    <h2><Icon name="SlidersHorizontal"/>连接参数</h2>
    <dl><dt>应用</dt><dd>{d.app_name||d.app_id}{d.app_version!=null?' · v'+d.app_version:''}</dd>
      <dt>接入方式</dt><dd>{source(d)}</dd><dt>用户</dt><dd>{d.user_username||'—'}</dd>
      <dt>推理模式</dt><dd>{mode(d)}</dd><dt>连接时长</dt><dd>{duration(d)}</dd></dl>
    <h3>连接时生效的配置</h3>
    {!p?<Notice>这次连接未记录参数快照。</Notice>:<dl>
      <dt>语音识别</dt><dd>{historyModel(p.model_names?.asr,p.asr,'asr')}</dd><dt>语言模型</dt><dd>{historyModel(p.model_names?.llm,p.llm,'llm')}</dd>
      <dt>语音合成</dt><dd>{historyModel(p.model_names?.tts,p.tts,'tts')}</dd><dt>发音人</dt><dd>{p.speaker||'未记录'}</dd>
      <dt>温度</dt><dd>{p.temperature??'未记录'}</dd><dt>最大输出</dt><dd>{p.max_tokens==null?'未记录':p.max_tokens.toLocaleString()+' Token'}</dd>
      <dt>轮次检测</dt><dd>{p.detection?{semantic_vad:'语义检测',server_vad:'VAD',manual:'手动'}[p.detection]:'未记录'}</dd>
      <dt>打断策略</dt><dd>{p.overlap?{barge_in_on_speech:immediateInterruptLabel,listen_only:'只听不打断',semantic_interrupt:'语义打断'}[p.overlap]:'未记录'}</dd>
      <dt>输出方式</dt><dd>{p.modalities.map(m=>m==='audio'?'语音':'文本').join('、')||'未记录'}</dd>
    </dl>}
    <h3>连接事件<small>{consoleZone(currentConsoleZone()).label}</small></h3>
    <dl><dt>开始</dt><dd>{stamp(d.started_at)}</dd><dt>就绪</dt><dd>{stamp(d.ready_at)}</dd>
      <dt>结束</dt><dd>{stamp(d.ended_at)}</dd><dt>结束原因</dt><dd>{d.end_reason?reasons[d.end_reason]||'未知':'未记录'}</dd></dl>
    {!d.ended_at&&<Notice>时长截至最近刷新。{!d.active&&'缺少结束记录且没有有效的网关租约。'}</Notice>}
  </div>
}

function CompactParameters({data:d}:{data:Detail}){
  return <details className="sessionBrief"><summary>
    <span><b>{d.app_name||d.app_id}</b><small>{source(d)} · {mode(d)} · {duration(d)}</small></span>
    <span>连接参数 <Icon name="ChevronDown" size={16}/></span></summary><Parameters data={d}/>
  </details>
}

function SessionView({sessionId,userId,fromApp,drawer}:{
  sessionId:string;userId:number;fromApp?:boolean;drawer?:DrawerOptions
}){
  const [selected,setSelected]=useState<string>()
  const [narrow,setNarrow]=useState(()=>matchMedia('(max-width:900px)').matches)
  const trigger=useRef<HTMLElement|null>(null)
  const panel=useRef<HTMLDivElement>(null)
  const query=useQuery({queryKey:['session-detail',userId,sessionId],gcTime:0,
    queryFn:()=>request<Detail>('/api/me/sessions/'+encodeURIComponent(sessionId)),
    refetchInterval:q=>q.state.data?.active?15000:false})
  const data=query.isError?undefined:query.data
  const history=useConversation(userId,data)
  const index=history.turns.findIndex(row=>row.id===selected)
  const appHref=data?.app_name?'/apps/'+encodeURIComponent(data.app_id)+'/logs':null
  const back=fromApp&&appHref?appHref:'/dashboard'
  const closePerf=()=>{
    setSelected(undefined)
    const target=trigger.current
    requestAnimationFrame(()=>target?.focus({preventScroll:true}))
  }
  useEffect(()=>{
    const media=matchMedia('(max-width:900px)')
    const change=()=>setNarrow(media.matches)
    media.addEventListener('change',change)
    return ()=>media.removeEventListener('change',change)
  },[])
  useLayoutEffect(()=>{
    if(index<0)return
    const scroll=drawer?panel.current:panel.current?.parentElement
    scroll?.scrollTo(0,0)
    panel.current?.querySelector('h2')?.focus({preventScroll:true})
  },[index,narrow,selected])
  useEffect(()=>{
    if(index<0||drawer||narrow)return
    const escape=(e:KeyboardEvent)=>{if(e.key==='Escape')closePerf()}
    document.addEventListener('keydown',escape)
    return ()=>document.removeEventListener('keydown',escape)
  },[index,drawer,narrow])
  const performance=index>=0?<div className="sessionInspector" ref={panel}>
    <HistoryPerformance rows={history.turns} index={index} model={history.meta?.model}
      onSelect={row=>setSelected(row.id)} onClose={closePerf}/>
  </div>:null
  const appLink=!fromApp&&appHref&&<Button type="link" href={appHref}>查看应用日志</Button>
  const chat=data?<Conversation session={data} history={history} selected={selected}
    onSelect={(id,button)=>{trigger.current=button;setSelected(id)}} onRefresh={()=>void query.refetch()}>
    {(drawer||narrow)&&<CompactParameters data={data}/>}
  </Conversation>:query.isPending?<Spin/>:<Alert type="warning"
    message={query.error instanceof ApiError&&query.error.status===403?'无权查看该会话':'会话不存在、无权访问或暂时无法读取'}
    action={<Button onClick={()=>query.refetch()}>重试</Button>}/>
  if(drawer)return <Drawer open rootClassName={'historyDrawer'+(performance?' inspecting':'')}
    title={<div className="tools">会话详情<Status data={data}/></div>}
    returnFocus={drawer.returnFocus} onClose={event=>{
      if(performance&&'key' in event&&event.key==='Escape')closePerf()
      else drawer.onClose()
    }}>
    <div className="sessionBody">{data&&<SessionId id={data.id}/>}{chat}{appLink}</div>
    {performance}
  </Drawer>
  return <>
    <div className="title sessionHeading"><div><div className="tools"><h1>会话详情</h1><Status data={data}/></div>
      {data&&<SessionId id={data.id}/>}</div>
      <div className="tools">{appLink}<Button href={back} icon={<Icon name="ArrowLeft"/>}>返回{fromApp&&appHref?'应用日志':'仪表盘'}</Button></div></div>
    <div className="sessionLayout"><section className="panel">{chat}</section>
      {data&&!narrow&&<section className="panel">{performance||<Parameters data={data}/>}</section>}
    </div>
    {narrow&&<Drawer variant="trace" rootClassName="historyTrace" open={!!performance} closable={false}
      aria-label="性能详情" onClose={closePerf}>{performance}</Drawer>}
  </>
}

export function SessionDrawer({sessionId,userId,fromApp,...drawer}:DrawerOptions&{
  sessionId?:string;userId:number;fromApp?:boolean
}){
  // Preserve the list and its scroll position while the detail surface is open.
  useLayoutEffect(()=>{
    if(!sessionId){
      drawer.returnFocus.current?.focus({preventScroll:true})
      drawer.returnFocus.current=null
    }
  },[sessionId,drawer.returnFocus])
  return sessionId?<SessionView key={sessionId} sessionId={sessionId} userId={userId} fromApp={fromApp} drawer={drawer}/>:null
}

export default function SessionDetailPage(props:{sessionId:string;userId:number}){
  return <SessionView {...props} fromApp={new URLSearchParams(location.search).get('from')==='app'}/>
}
