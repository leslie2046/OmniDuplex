import {useLayoutEffect,useRef,useState,type ReactNode} from 'react'
import {useInfiniteQuery} from '@tanstack/react-query'
import {Alert,Button,Empty,Icon,Notice,Spin} from './ui'
import {currentConsoleZone,formatTime,request} from './client'
import {zonedClock} from './console-time'
import type {Schema} from './api-contract'
import {AsrAttempts,ms} from './performance'
import McpTraces from './mcp-traces'

type Trace=Schema['ResponseTrace']
type Call=Schema['McpCallTrace']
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
  return {responses,messages,tools,meta,rows:Array.from(responses.items.values())}
}

type History=ReturnType<typeof useConversation>
type Entry={id:string;role:'assistant'|'user';at?:string;content:string;trace?:Trace;calls?:Call[]}

// Only explicit session-scoped IDs establish a relationship. An input may
// produce several responses, and a tool-only response may have no text.
function conversationEntries({rows,messages,tools,responses}:History){
  const entries:Entry[]=[]
  const inputTimes=new Map<string,string>()
  const calls=new Map<string,Call[]>(),unlinked:Call[]=[]
  for(const call of tools.items.values()){
    const id=call.response_ref
    if(!id||!responses.items.has(id)){unlinked.push(call);continue}
    const list=calls.get(id)??[]
    list.push(call)
    calls.set(id,list)
  }
  for(const trace of rows){
    const input=trace.input_ref
    if(input&&!inputTimes.has(input)){
      const message=messages.items.get(input)
      entries.push({id:input,role:'user',at:message?.observed_at,content:message?.content??
        (trace.origin==='asr'?'用户语音输入':'用户输入')})
      inputTimes.set(input,trace.started_at)
    }
    const reply=messages.items.get(trace.id)
    entries.push({id:trace.id,role:'assistant',trace,at:reply?.observed_at??trace.started_at,
      content:reply?.content??(trace.status==='cancelled'?'回复已取消':trace.status==='failed'?'回复失败':
        calls.has(trace.id)?'工具调用':'助手回复'),calls:calls.get(trace.id)})
  }
  for(const m of messages.items.values()){
    if(!inputTimes.has(m.id)&&!responses.items.has(m.id)){
      const entry={id:m.id,role:m.role,content:m.content,at:m.observed_at}
      entries.push(entry)
    }
  }
  // Keep legacy inputs without timestamps immediately before their known response.
  const time=(e:Entry)=>Date.parse(e.at??inputTimes.get(e.id)??'')
  entries.sort((a,b)=>time(a)-time(b))
  return {entries,unlinked}
}

function Bubble({entry,selected,onSelect}:{entry:Entry;selected:boolean;onSelect:(id:string,trigger:HTMLElement)=>void}){
  const {at,trace,content}=entry
  const [revealed,setRevealed]=useState(false)
  const user=entry.role==='user'
  const message=useRef<HTMLDivElement>(null)
  useLayoutEffect(()=>{
    if(selected)message.current?.scrollIntoView({block:'nearest'})
  },[selected])
  const bubble=<div className={'historyUtterance'+(revealed?' revealed':'')}
    onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget))setRevealed(false)}}>
    <div className="historyBubble" tabIndex={0} onPointerUp={e=>{
      if(e.pointerType!=='mouse'){
        e.currentTarget.focus({preventScroll:true})
        setRevealed(!revealed)
      }
    }}>{content}</div>
    <div className="historyFootnote">
      {at?<time dateTime={at} title={formatTime(at)}>{zonedClock(at,currentConsoleZone())}</time>:<small>时间未记录</small>}
      {trace&&<>
        <small>首字 {ms(trace.ttft_ms)}　首音 {ms(trace.ttfa_ms)}</small>
        <Button type="link" size="small" aria-expanded={selected} icon={<Icon name="Activity" size={16}/>}
          onClick={e=>onSelect(trace.id,e.currentTarget)}>性能详情<Icon name="ChevronRight" size={16}/></Button>
      </>}
    </div>
  </div>
  return <div ref={message} className={'historyMessage'+(user?' right':'')} aria-label={user?'用户':'助手'}>
    <span className="historySpeaker"><Icon name={user?'UserRound':'AudioLines'}/></span>
    {user?bubble:<div className="historyResponse">
      <McpTraces calls={entry.calls??[]}/>{bubble}
    </div>}
  </div>
}

export function Conversation({session,history,selected,onSelect,onRefresh,children}:{
  session:Connection;history:History;selected?:string;onSelect:(id:string,trigger:HTMLElement)=>void
  onRefresh:()=>void;children?:ReactNode
}){
  const {entries,unlinked}=conversationEntries(history)
  const [showAsr,setShowAsr]=useState(false)
  const parts=[history.responses,history.messages,history.tools].filter(q=>q.enabled)
  const busy=parts.some(q=>q.isFetching),loading=parts.some(q=>q.isPending)
  const failed=parts.some(q=>q.isError)
  const more=parts.some(q=>q.hasNextPage)
  const refresh=()=>{onRefresh();parts.forEach(q=>void q.refetch())}
  return <div className="sessionChat">
    {children}
    <div className="title historyHeading"><div className="tools"><h2>对话记录</h2>
      {!loading&&!failed&&<small>{more?'已加载 ':''}{entries.length} 条消息{history.meta?.mcp_trace_enabled?' · '+history.tools.items.size+' 次工具调用':''}</small>}
    </div><Button type="text" size="small" loading={busy} onClick={refresh} icon={<Icon name="RotateCcw" size={16}/>}>刷新</Button></div>
    {failed&&<Alert type="warning" message="部分会话记录加载失败" action={<Button onClick={refresh}>重试</Button>}/>}
    {loading?<Spin/>:<>
      {!!entries.length&&!history.messages.items.size&&!history.messages.isError&&<Notice>
        {session.can_read_messages===false?'你可以查看追踪信息，对话正文不可见。':'本次会话未留存正文，可查看已有的工具调用和性能。'}
      </Notice>}
      {!entries.length&&!failed&&!unlinked.length&&<Empty description={history.meta?.trace_enabled===false?'此历史连接未启用性能采集':'暂无对话记录'}/>}
      {entries.map(entry=><Bubble key={entry.id} entry={entry} selected={entry.id===selected} onSelect={onSelect}/>)}
      {!!unlinked.length&&<div><h3>{history.responses.hasNextPage?'尚未匹配已加载回复的调用':'未关联回复的调用'}</h3><McpTraces calls={unlinked}/></div>}
      {more&&<Button loading={busy} onClick={()=>parts.forEach(q=>{if(q.hasNextPage)void q.fetchNextPage()})}>加载更多</Button>}
      {history.meta?.model==='cascade'&&<details className="historyAsr" onToggle={e=>setShowAsr(e.currentTarget.open)}><summary>ASR 识别记录<Icon name="ChevronDown"/></summary>
        {showAsr&&<AsrAttempts sessionId={session.id}/>}</details>}
    </>}
  </div>
}
