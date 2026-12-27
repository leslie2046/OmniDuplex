import {useEffect, useRef, useState, useSyncExternalStore} from 'react'
import {useQuery} from '@tanstack/react-query'
import Markdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import {Button, CopyButton, Dialog, Drawer, Icon, Input, NativeSelect, Notice, Select} from './ui'
import {request, type Session} from './client'
import {canConnectApp} from './app-modes'
import {useAppDefaults} from './session-defaults'
import type {Schema} from './api-contract'
import {navigate} from './router'
import {realtimeGatewayUrl, realtimeSessionFields} from './realtime-wire'
import quickstart from './quickstart.py?raw'
import source from './realtime-api.md?raw'
import './developer-guide.css'

const chapters = source.split(/^<!-- /m).slice(1).map(chunk => {
  const [header, heading, ...lines] = chunk.trim().split(/\r?\n/)
  const [group, id] = header.split(' ')
  return {group, id, title:heading.slice(3), body:lines.join('\n').trim()}
})

function subscribeHash(refresh:()=>void) {
  window.addEventListener('hashchange',refresh)
  return ()=>window.removeEventListener('hashchange',refresh)
}

const opening = [['session.update','配置会话','session'],['session.updated','确认配置','session',true]] as const
const textFlow = [
  ['conversation.item.create','写入用户消息','client'],['conversation.item.added','确认消息','server',true],
  ['response.create','请求生成','client'],
  ['response.output_text.delta','接收文本增量','server',true],
] as const
const voiceFlow = [
  ['input_audio_buffer.append','连续发送语音','audio'],['input_audio_buffer.committed','服务端判停并提交','server',true],
  ['response.output_audio.delta','接收音频分片','server',true],['playback.ack','确认实际播放进度','ack'],
] as const

function Choice({label,value,onChange,options,disabled=false}:{
  label:string; value?:boolean; onChange:(next:boolean)=>void; options:[string,string]; disabled?:boolean
}){
  return <div className="guideChoice" role="group" aria-label={label}>
    {options.map((option,index)=><Button type="text" key={option} disabled={disabled}
      aria-pressed={value===(index===0)} onClick={()=>onChange(index===0)}>{option}</Button>)}
  </div>
}

function Flow({search}:{search:string}){
  const [voice,setVoice]=useState(()=>!!search&&voiceFlow.some(row=>row.join(' ').includes(search)))
  const rows=[...opening,...(voice?voiceFlow:textFlow),['response.done','检查生成状态','server',true] as const]
  return <>
    <div className="title"><h3>一轮对话的事件顺序</h3>
      <Choice label="交互时序" value={!voice} onChange={v=>setVoice(!v)} options={['文本','语音']}/>
    </div>
    <div className="guideFlow">
      <div><b>客户端</b><small>WebSocket</small><b>服务端</b></div>
      {rows.map(([name,help,id,incoming])=><div key={name} className={incoming?'incoming':''}>
        <span>{incoming?<Icon name="ArrowLeft"/>:'发送'}</span>
        <div><a href={'#'+id}>{name}</a><small>{help}</small></div>
        <span>{incoming?'发送':<Icon name="ArrowRight"/>}</span>
      </div>)}
    </div>
    <p>{voice?'图示为自动判停、自动回复的一轮。播放回执与生成可交错，生成结束后仍需确认剩余播放进度。':
      '图示省略部分通知，文本增量可出现多次。点击事件名查看字段和处理方式。'}</p>
  </>
}

function Snippet({label,code,fallback}:{label:string;code:string;fallback:(code:string)=>void}){
  const aria=label==='WebSocket 握手'?'Realtime 接入示例':label.includes('声明函数')?'客户端 Function 注册示例':label
  return <div className="guideSnippet">
    <div className="title"><span>{label==='WebSocket 握手'&&<b>WebSocket　</b>}{label==='WebSocket 握手'?'握手':label}</span>
      <CopyButton key={code} value={code} label="复制" onCopyError={()=>fallback(code)}/></div>
    <pre tabIndex={0} aria-label={aria}>{code.split(/("(?:[^"\\]|\\.)*"|Authorization|Bearer|wss?:\/\/[^\s]+)/g)
      .map((token,i)=>i%2===0?token:<span key={i} className={token.startsWith('"')?'string':'keyword'}>{token}</span>)}</pre>
  </div>
}

function SessionExample({userId,appId,fallback}:{userId:number|string;appId?:string;fallback:(s:string)=>void}){
  const settings=useAppDefaults(userId,appId)
  const [allow,setAllow]=useState(true)
  const [mic,setMic]=useState(true)
  const [speaker,setSpeaker]=useState(true)
  const [strategy,setStrategy]=useState('semantic_interrupt')
  const defaults=settings.data
  const unavailable=!!appId&&(!defaults||settings.isError)
  const fixed=!!appId&&(unavailable||!defaults?.defaults.allow_override)
  const locked=fixed||!allow
  const supported=!appId||defaults?.semantic_interrupt_supported===true
  const canJudge=mic&&speaker&&supported
  const previewListen=mic&&!speaker&&strategy==='semantic_interrupt'
  const policy=locked||!mic?'':previewListen?'listen_only':!supported&&strategy==='semantic_interrupt'?'':strategy
  const semantic=policy==='semantic_interrupt'
  const inherited=defaults?.defaults.overlap_policy??defaults?.service_defaults.overlap_policy
  const conflict=!locked&&mic&&!policy&&inherited==='semantic_interrupt'&&!canJudge
  const base=realtimeSessionFields('cascade',!locked&&!mic,speaker)
  // PCM format is transport negotiation, independent of app-controlled modalities.
  const session=locked?{type:base.type,audio:base.audio}:{
    ...base,
    input_modalities:mic?['text','audio']:['text'],
    overlap_policy:policy||undefined,
    turn_detection:!mic?null:policy&&!semantic?{
      type:'server_vad',create_response:true,interrupt_response:policy==='barge_in_on_speech',
    }:undefined,
    extra_body:mic?undefined:{auto_response:false},
  }
  const code=JSON.stringify({type:'session.update',session},null,2)
    .replace(/\[\s+"text"(,\s+"audio")?\s+\]/g,v=>JSON.stringify(JSON.parse(v)))
  const note=unavailable?(settings.isError?'无法读取应用权限，仅展示继承配置的示例。':'正在读取应用权限…'):
    locked?'沿用应用配置。禁止覆盖时，网关拒绝显式指定 input_modalities 或请求 semantic_interrupt。':
    !mic?'仅文本输入关闭自动判停，无需麦克风。语音打断不适用。':
    conflict?'当前应用默认启用语义打断，请明确选择其他打断策略，或使用支持语义打断的语音输出。':
    !speaker?'仅文本输出仍可接收语音输入。此组合不支持语义打断。'+(previewListen?'示例改为播放期间聆听，请确认后使用。':''):
    !supported?'应用未开放语义打断，可选择立即打断或播放期间聆听。':
    !policy?'沿用应用的打断与判停策略。':
    semantic?'语义打断需要语音输入、语音输出和实际播放回执。发送音频前请等待服务端确认。':
    policy==='listen_only'?'用户插话时继续播放。示例使用普通 VAD，保留新输入。':'达到发声条件后自动打断。示例使用普通 VAD。'
  return <>
    <div className="title"><h3>首帧示例</h3><small>仅预览，不修改应用</small></div>
    <div className="guideOptions">
      <div><strong>应用权限</strong><Choice label="允许客户端覆盖" options={['允许覆盖','禁止覆盖']}
        value={unavailable?undefined:!locked} onChange={setAllow} disabled={fixed}/></div>
      <div><strong>输入模态</strong><Choice label="输入模态" options={['语音＋文本','仅文本']}
        value={locked?undefined:mic} onChange={setMic} disabled={locked}/></div>
      <div><strong>输出模态</strong><Choice label="输出模态" options={['语音＋文本','仅文本']}
        value={locked?undefined:speaker} onChange={setSpeaker} disabled={locked}/></div>
      <div><strong>打断策略</strong><NativeSelect aria-label="打断策略" value={policy} disabled={locked||!mic}
        onChange={event=>setStrategy(event.target.value)}>
        <option value="">{!locked&&!mic?'不适用':'沿用应用设置'}</option>
        <option disabled={!canJudge} value="semantic_interrupt">语义打断</option>
        <option value="barge_in_on_speech">立即打断</option>
        <option value="listen_only">播放期间聆听</option>
      </NativeSelect></div>
    </div>
    <div aria-live="polite">{locked||!mic||!speaker||!supported?<Notice>{note}</Notice>:<p>{note}</p>}</div>
    {appId&&settings.isError&&<Button onClick={()=>settings.refetch()}>重新加载</Button>}
    {!conflict&&<>
      <Snippet code={code} label="JSON · 客户端发送" fallback={fallback}/>
      <h3>收到 session.updated 之后</h3>
      {locked?<p>按应用的实际设置接入。发送音频前先核对 16 kHz 输入格式。启用语义打断时，先等待<a href="#interrupt">能力确认</a>再送音频。</p>:<>
        <p>核对返回的输入和输出模态。{mic&&(policy==='semantic_interrupt'||!policy)&&<>若启用语义打断，先确认 <code>session.omniduplex_semantic_interrupt</code> 为 true。<a href="#interrupt">查看服务端确认示例 →</a></>}</p>
        {mic&&<p>确认 16 kHz 输入格式后，按<a href="#audio">音频分片示例</a>发送 <code>input_audio_buffer.append</code>。自动回复时不重复发送 <code>response.create</code>。</p>}
        <p>文字消息用 <a href="#client">conversation.item.create</a> 写入，收到匹配的 <code>conversation.item.added</code> 后，在手动回复模式下再发一次 <code>response.create</code>。</p>
        <p>{speaker?<>按已播放的进度发送 <a href="#ack">playback.ack</a>。</>:'纯文本输出无需播放回执。'}</p>
      </>}
    </>}
  </>
}

function Directory({id,onSelect}:{id:string;onSelect:(match:string)=>void}){
  const [query,setQuery]=useState('')
  const term=query.trim().toLowerCase()
  const results=chapters.flatMap(chapter=>{
    const text=chapter.body.replace('[[quickstart]]',quickstart).replace('[[flow]]',[...opening,...voiceFlow,...textFlow].flat().join(' '))
      .replace('[[config]]','首帧示例 应用权限 允许覆盖 禁止覆盖 输入模态 输出模态 打断策略 semantic_interrupt')
    const offset=text.toLowerCase().indexOf(term)
    if(offset<0&&!(chapter.group+chapter.title).toLowerCase().includes(term))return []
    return [{...chapter,excerpt:term&&offset>=0?text.slice(offset,offset+27).replace(/[`|#\n]/g,' '):''}]
  })
  return <>
    <Input aria-label="搜索文档" allowClear placeholder="搜索事件或参数" prefix={<Icon name="Search"/>}
      value={query} onChange={e=>setQuery(e.target.value)}
      onPressEnter={e=>{if(!e.nativeEvent.isComposing&&results.length){location.hash=results[0].id;onSelect(term);setQuery('')}}}/>
    <nav aria-label="文档目录">
      {results.map((chapter,i)=><div key={chapter.id}>
        {chapter.group!==results[i-1]?.group&&<h4>{chapter.group}</h4>}
        <a aria-current={id===chapter.id?'page':undefined} href={'#'+chapter.id} onClick={()=>{onSelect(term);setQuery('')}}>
          {chapter.title}{chapter.excerpt&&<small>{chapter.excerpt}…</small>}
        </a>
      </div>)}
      {!results.length&&<><p>未找到匹配内容</p><Button onClick={()=>setQuery('')}>清除搜索</Button></>}
    </nav>
  </>
}

export default function DeveloperGuide({session,appId}:{session:Session;appId?:string}){
  const userId=session.user.id
  const list=useQuery({queryKey:['apps',userId],queryFn:()=>request<Schema['AppView'][]>('/api/me/apps')})
  const apps=list.isError?[]:list.data??[]
  const current=appId?apps.find(app=>app.id===appId):apps.find(app=>app.owner_id===userId)??apps[0]
  const live=current?.enabled&&canConnectApp(current)
  const cascade=live&&current.model==='cascade'
  const endpoint=realtimeGatewayUrl(location.origin,'cascade')
  const hash=useSyncExternalStore(subscribeHash,()=>location.hash.slice(1))
  const index=Math.max(0,chapters.findIndex(ch=>ch.id===hash))
  const {group,id,title,body}=chapters[index]
  const [menu,setMenu]=useState(false)
  const [manual,setManual]=useState('')
  const [search,setSearch]=useState('')
  const trigger=useRef<HTMLButtonElement>(null)
  const article=useRef<HTMLElement>(null)
  const select=(term:string)=>{setSearch(term);setMenu(false)}
  const chapterURL=new URL('/guide'+(current?'/'+encodeURIComponent(current.id):''),location.origin)
  chapterURL.hash=id
  useEffect(()=>{
    const node=article.current
    if(!node)return
    const target=search&&Array.from(node.querySelectorAll('h3,p,tr,pre,.guideFlow>div')).find(
      el=>el.textContent?.toLowerCase().includes(search))
    if(target){
      target.scrollIntoView({block:'center'})
      target.classList.add('guideMatch')
      const timer=setTimeout(()=>target.classList.remove('guideMatch'),2200)
      return ()=>{clearTimeout(timer);target.classList.remove('guideMatch')}
    }
    window.scrollTo(0,0)
  },[id,search])
  const status=list.isPending?'正在加载应用，可先阅读通用示例。':list.isError?'未能加载应用，当前展示通用示例。':
    !current?appId?'应用不存在或无权访问':'还没有应用，可先阅读通用示例。':
    !current.enabled?'应用已停用，以下为通用示例。':!cascade?'当前应用不适用全级联示例，以下仅展示通用配置。':''
  return <>
    <div className="title guideHeading"><h1>API 文档</h1>
      <Button className="guideMobile" icon={<Icon name="BookOpen"/>} onClick={e=>{trigger.current=e.currentTarget as HTMLButtonElement;setMenu(true)}}>目录与搜索</Button>
      <div className="tools">
        {!!apps.length&&<Select aria-label="切换应用" placeholder="选择应用" value={current?.id}
          options={apps.map(app=>({value:app.id,label:app.name}))} onChange={(next:string)=>{
            navigate('/guide/'+encodeURIComponent(next))
            if(id!=='intro')history.replaceState(history.state,'',location.pathname+'#'+id)
          }}/>}
        {current?.owner_id===userId&&<Button aria-label="管理当前应用密钥" href={'/apps/'+encodeURIComponent(current.id)+'/keys'}
          icon={<Icon name="KeyRound"/>}><span className="guideKeyLabel">管理密钥</span></Button>}
        {live&&<Button type="primary" href={'/playground/'+encodeURIComponent(current.id)} icon={<Icon name="Mic"/>}>在线调试</Button>}
      </div>
    </div>
    {status&&<div className="title panel guideStatus"><span>{status}</span>
      {list.isError?<Button onClick={()=>list.refetch()}>重新加载</Button>:!list.isPending&&!current&&<Button href="/apps">返回应用</Button>}
    </div>}
    <div className="guideLayout">
      <div className="panel guideDirectory"><Directory id={id} onSelect={select}/></div>
      <article className="panel guideArticle" ref={article} key={id}>
        <div className="title"><small>Realtime API　/　{group}</small>
          <CopyButton key={chapterURL.href} label="复制链接" value={chapterURL.href} onCopyError={()=>setManual(chapterURL.href)}/></div>
        <h2>{title}</h2>
        {body.split(/(^```[^\n]+\n[\s\S]*?^```$|^\[\[(?:flow|config|quickstart|speech)\]\]$)/gm).map((part,i)=>{
          if(part==='[[flow]]')return <Flow key={search} search={search}/>
          if(part==='[[speech]]')return <SpeechExample key={i} fallback={setManual}/>
          if(part==='[[config]]')return <SessionExample key={current?.id??'generic'} appId={cascade?current.id:undefined} userId={userId} fallback={setManual}/>
          if(part==='[[quickstart]]'){
            const code=quickstart.trim().replace(/\r\n/g,'\n').replace(/^url = ".*"$/m,'url = "'+endpoint.href+'"')
            return <Snippet key={i} label="Python · hello.py" code={code} fallback={setManual}/>
          }
          if(part.startsWith('```')){
            const label=part.slice(part.indexOf(' ')+1,part.indexOf('\n'))
            const code=part.slice(part.indexOf('\n')+1,-4).replace('wss://console.example.com/v1/realtime?model=cascade&protocol=od-v2',endpoint.href)
            return <Snippet key={i} label={label} code={code} fallback={setManual}/>
          }
          return <Markdown key={i} remarkPlugins={[remarkGfm]} components={{
            a:({href,children})=><a href={href} onClick={()=>setSearch('')}>{children}</a>
          }}>{part}</Markdown>
        })}
        <div className="title guidePager"><span>{index>0&&<a href={'#'+chapters[index-1].id} onClick={()=>select('')}>← {chapters[index-1].title}</a>}</span>
          <a href={'#'+(chapters[index+1]?.id??'intro')} onClick={()=>select('')}>{chapters[index+1]?.title??'接入必读'} →</a></div>
      </article>
    </div>
    <Drawer title="文档目录" open={menu} onClose={()=>setMenu(false)} returnFocus={trigger}>
      <div className="guideDirectory"><Directory id={id} onSelect={select}/></div>
    </Drawer>
    <Dialog title="请手动复制" open={!!manual} onCancel={()=>setManual('')} footer={null}>
      <p>浏览器未允许访问剪贴板，请选中下方内容复制。</p>
      <Input.TextArea rows={6} aria-label="复制内容" readOnly onFocus={e=>e.target.select()} value={manual}/>
    </Dialog>
  </>
}
const examples = [
  ['整段','追加一次，再提交。本例使用 buffered 模式，提交后开始合成。'],
  ['流式追加','按顺序追加两片文字，最后提交。incremental 模式可能在提交前返回首音。'],
  ['排队','在首片指定 wait。可在排队期间提交，最多等 10 秒，不打断当前回复。'],
  ['取消','本例在排队时撤销请求。若已开始播放，请同时停掉本地音源，清空对应响应的音频队列。'],
]

function SpeechExample({fallback}:{fallback:(value:string)=>void}){
  const [index,select]=useState(0)
  const request_id='notice_'+(index+1)
  const stream=index===1,waiting=index>=2,clear=index===3
  const parts=stream?['您好。','请在提示音后留言。']:['欢迎来电。']
  const frames=[
    ...parts.map((text,seq)=>({type:'speech_text_buffer.append',request_id,seq,text,...(waiting?{busy:'wait'}:{})})),
    clear?{type:'speech_text_buffer.clear',request_id}:{type:'speech_text_buffer.commit',request_id,seq:parts.length},
  ]
  const created=['response.created','分配响应 ID，开始本次回复','in']
  const audio=['response.output_audio.delta','接收音频分片','in']
  const commit=['speech_text_buffer.commit','结束文字上传']
  const rows=[
    ['speech_text_buffer.append','追加首片'],
    ['speech_text_buffer.updated',waiting?'queued · 等待当前回复播完':'buffering · 已接收首片','in'],
    ...(clear?[['speech_text_buffer.clear','按请求 ID 撤销'],['speech_text_buffer.updated','cleared · 已撤销','in']]:[
      ...(stream?[created,audio,['speech_text_buffer.append','追加第二片'],commit]:
        [commit,...(waiting?[['speech_text_buffer.updated','queued · 已提交，继续等待','in']]:[]),created]),
      ['speech_text_buffer.updated','synthesizing · 正在合成，已提交','in'],audio,
      ['response.done','completed · 生成结束','in'],['playback.ack','确认实际播放的累计时长'],
      ['playback.acknowledged','确认最终播放进度','in'],
    ]),
  ]
  return <>
    <div className="title"><h3>发送示例</h3><div className="guideChoice guideSpeech" role="group" aria-label="播报场景">
      {examples.map(([title],i)=><Button type="text" key={title} aria-pressed={i===index} onClick={()=>select(i)}>{title}</Button>)}
    </div></div>
    <p aria-live="polite">{examples[index][1]}</p>
    <Snippet label="JSON · 每行单独发送一帧" code={frames.map(frame=>JSON.stringify(frame)).join('\n')} fallback={fallback}/>
    <h3>事件顺序</h3>
    <div className="guideFlow">
      <div><b>客户端</b><small>WebSocket</small><b>服务端</b></div>
      {rows.map(([name,label,incoming],i)=><div key={i} className={incoming?'incoming':''}>
        <span>{incoming?<Icon name="ArrowLeft"/>:'发送'}</span>
        <div><code>{name}</code><small>{label}</small></div>
        <span>{incoming?'发送':<Icon name="ArrowRight"/>}</span>
      </div>)}
    </div>
    <p>{clear?'响应创建前撤销不产生 response.done。已创建的响应若在生成期间被取消，会收到 cancelled 终态。':
      '图中省略部分逐帧确认、字幕和音频。播放回执可与生成交错，生成结束后仍需确认剩余播放进度。'}</p>
  </>
}
