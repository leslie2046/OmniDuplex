import {historyTurns,type HistoryTurn} from './history-turns'
import {Fragment,useLayoutEffect,useRef,useState,type ReactNode} from 'react'
import {useInfiniteQuery,useQueries} from '@tanstack/react-query'
import {Alert,Button,Empty,Icon,Notice,Spin} from './ui'
import {currentConsoleZone,formatTime,request} from './client'
import {zonedClock} from './console-time'
import type {Schema} from './api-contract'
import {formatWaterfallTime as ms} from './waterfall-viewport'
import McpTraces from './mcp-traces'

type Connection=Schema['SessionDetail']

type Pages={
  responses:Schema['TracePage']
  messages:Schema['MessagePage']
  'mcp-calls':Schema['McpCallPage']
}
function useHistory<K extends keyof Pages>(user:number,id:string,kind:K,enabled:boolean,live:boolean){
  const query=useInfiniteQuery({
    queryKey:['session-history',user,id,kind],initialPageParam:1,enabled,gcTime:0,
    queryFn:({pageParam,signal})=>request<Pages[K]>(
      '/api/me/sessions/'+encodeURIComponent(id)+'/'+kind+'?page='+pageParam,undefined,undefined,undefined,signal),
    getNextPageParam:(last,pages)=>last.items.length&&pages.reduce((sum,p)=>sum+p.items.length,0)<last.total?pages.length+1:undefined,
    refetchInterval:live?15000:false
  })
  const items=new Map<string,Pages[K]['items'][number]>()
  if(enabled&&!query.isError)for(const page of query.data?.pages??[])for(const row of page.items)items.set(row.id,row)
  return {...query,items,enabled}
}

export function useConversation(user:number,session?:Connection){
  const id=session?.id??'',live=session?.active===true
  const responses=useHistory(user,id,'responses',!!id,live)
  const messages=useHistory(user,id,'messages',!!session?.can_read_messages,live)
  const meta=responses.data?.pages[0]
  const tools=useHistory(user,id,'mcp-calls',!!meta?.mcp_trace_enabled,live)
  const parts=[responses,messages,tools].filter(q=>q.enabled)
  const partial=parts.some(q=>q.isPending||q.isError||q.hasNextPage)
  const initial=historyTurns(responses.items,messages.items,tools.items)
  // Independent pages may split a turn's responses and tools. Resolve only
  // groups already on screen; do not fetch all remaining pages or infer by time.
  const targets=partial?initial.entries.map(entry=>({
    kind:entry.input?'input_ref':'response_ref',
    ref:entry.input??entry.parts[0]?.trace.id??entry.message?.id
  })).filter((target):target is {kind:string;ref:string}=>!!target.ref):[]
  const roundReads=useQueries({queries:targets.map(target=>({
    queryKey:['session-history-round',user,id,target.kind,target.ref],
    enabled:!!id&&!parts.some(q=>q.isPending||q.isError),gcTime:0,
    queryFn:({signal})=>request<Schema['HistoryRound']>('/api/me/sessions/'+encodeURIComponent(id)+'/history-round?'+target.kind+'='+encodeURIComponent(target.ref),undefined,undefined,undefined,signal),
    refetchInterval:live?15000:false,retry:false
  }))})
  const hydratedResponses=new Map(responses.items),hydratedMessages=new Map(messages.items),hydratedTools=new Map(tools.items)
  const complete=new Set<string>()
  for(const query of roundReads){
    const round=query.data
    if(!round?.complete||query.isError)continue
    complete.add(round.group_id)
    for(const trace of round.responses)hydratedResponses.set(trace.id,trace)
    if(session?.can_read_messages)for(const message of round.messages)hydratedMessages.set(message.id,message)
    for(const call of round.calls)hydratedTools.set(call.id,call)
  }
  const groups=historyTurns(hydratedResponses,hydratedMessages,hydratedTools)
  // A complete visible group does not prove all earlier ignored inputs have
  // been paged in. Don't assign a potentially changing global turn number.
  if(partial)for(const entry of groups.entries)entry.number=undefined
  const isPartial=(entry:HistoryTurn)=>partial&&!complete.has(entry.id)
  return {responses,messages,tools,meta,parts,partial,roundReads,isPartial,...groups,turns:groups.turns.filter(entry=>!isPartial(entry))}
}

type History=ReturnType<typeof useConversation>

function Utterance({content,at,children}:{content:string;at?:string;children?:ReactNode}){
  const [revealed,setRevealed]=useState(false)
  return <div className={'historyUtterance'+(revealed?' revealed':'')}
    onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))setRevealed(false)}}>
    {content&&<div className="historyBubble" tabIndex={0} onPointerUp={e=>{
      if(e.pointerType!=='mouse'){e.currentTarget.focus({preventScroll:true});setRevealed(!revealed)}
    }}>{content}</div>}
    {at&&<time dateTime={at} title={formatTime(at)}>{zonedClock(at,currentConsoleZone())}</time>}
    {children}
  </div>
}

function Bubble({entry,selected,onSelect,partial}:{entry:HistoryTurn;selected:boolean;partial:boolean;onSelect:(id:string,trigger:HTMLElement)=>void}){
  const message=useRef<HTMLElement>(null)
  useLayoutEffect(()=>{
    if(selected)message.current?.scrollIntoView({block:'nearest'})
  },[selected])
  const last=entry.parts.at(-1)
  const terminal=last?.trace.status
  const foot=<div className="historyFootnote">
    {entry.ignored?<small>已忽略 · 没有生成回复</small>:entry.input&&!partial?
      <small>首字 {ms(entry.firstText)}　首音 {ms(entry.firstAudio)}</small>:null}
    {partial?<small>整轮指标待加载</small>:<Button type="link" size="small" aria-label="性能详情" aria-expanded={selected}
      title={entry.ignored?'查看判定耗时':entry.input?'整轮性能':'本次回复性能'}
      icon={<Icon name="Activity" size={16}/>} onClick={e=>onSelect(entry.id,e.currentTarget)}/>}
  </div>
  return <article className="historyTurn" ref={message}>
    <div className="title">{(!entry.input||partial||entry.number===undefined)&&<b>{entry.input?'用户输入':'未关联回复'}</b>}
      <small>{formatTime(entry.at)}{last?.trace.origin==='text'?' · 文字输入':last?.trace.origin==='asr'?' · 语音输入':''}</small></div>
    {entry.input&&<div className="historyMessage right" aria-label="用户">
      <span className="historySpeaker"><Icon name="UserRound"/></span>
      <Utterance at={entry.message?.observed_at} content={entry.message?.content??(last?.trace.origin==='asr'?'用户语音输入':'用户输入')}/>
    </div>}
    {entry.ignored&&foot}
    {(last||!entry.input)&&<div className="historyMessage" aria-label="助手">
      <span className="historySpeaker"><Icon name="AudioLines"/></span>
      <div className="historyResponse">
        {!last&&entry.message&&<Utterance content={entry.message.content} at={entry.at}/>}
        {entry.parts.map(part=><Fragment key={part.trace.id}>
          <McpTraces calls={part.calls}/>
          {part.reply?.content.trim()&&<Utterance content={part.reply.content} at={part.reply.observed_at}/>}
        </Fragment>)}
        {last&&!entry.parts.some(p=>p.reply?.content.trim())&&(entry.firstText!=null||!entry.parts.some(p=>p.calls.length))&&
          <Utterance content="助手回复" at={last.trace.started_at}/>}
        {entry.interrupted&&<small>工具调用已打断</small>}
        {terminal==='cancelled'&&<small>回复已取消</small>}
        {terminal==='failed'&&<small>回复失败</small>}
        {last&&foot}
      </div>
    </div>}
  </article>
}

export function Conversation({session,history,selected,onSelect,onRefresh,children}:{
  session:Connection;history:History;selected?:string;onSelect:(id:string,trigger:HTMLElement)=>void
  onRefresh:()=>void;children?:ReactNode
}){
  const {entries,unlinked,parts}=history
  const busy=parts.some(q=>q.isFetching),loading=parts.some(q=>q.isPending)
  const failed=parts.some(q=>q.isError)
  const more=parts.some(q=>q.hasNextPage)
  const refresh=()=>{onRefresh();parts.forEach(q=>void q.refetch());history.roundReads.forEach(q=>void q.refetch())}
  return <div className="sessionChat">
    {children}
    <div className="title historyHeading"><div className="tools"><h2>对话记录</h2>
      {!loading&&!failed&&<small>{more?'已加载 ':''}{entries.length} 组记录{history.meta?.mcp_trace_enabled?' · '+history.tools.items.size+' 次工具调用':''}</small>}
    </div><Button type="text" size="small" loading={busy} onClick={refresh} icon={<Icon name="RotateCcw" size={16}/>}>刷新</Button></div>
    {history.roundReads.some(q=>q.isError)&&<Alert type="warning" message="部分轮次指标加载失败" action={<Button onClick={refresh}>重试</Button>}/>}
    {failed&&<Alert type="warning" message="部分会话记录加载失败" action={<Button onClick={refresh}>重试</Button>}/>}
    {loading?<Spin/>:<>
      {!!entries.length&&!history.messages.items.size&&!history.messages.isError&&<Notice>
        {session.can_read_messages===false?'你可以查看追踪信息，对话正文不可见。':'本次会话未留存正文，可查看已有的工具调用和性能。'}
      </Notice>}
      {!entries.length&&!failed&&!unlinked.length&&<Empty description={history.meta?.trace_enabled===false?'此历史连接未启用性能采集':'暂无对话记录'}/>}
      {entries.map(entry=><Bubble partial={history.isPartial(entry)} key={entry.id} entry={entry} selected={entry.id===selected} onSelect={onSelect}/>)}
      {!!unlinked.length&&<div><h3>{history.responses.hasNextPage?'尚未匹配已加载回复的调用':'未关联回复的调用'}</h3><McpTraces calls={unlinked}/></div>}
      {more&&<Button loading={busy} onClick={()=>parts.forEach(q=>{if(q.hasNextPage)void q.fetchNextPage()})}>加载更多</Button>}
    </>}
  </div>
}
