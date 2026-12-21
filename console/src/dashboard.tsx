import {useMemo,useRef,useState} from 'react'
import {useQuery} from '@tanstack/react-query'
import {Alert,Button,Dialog,Drawer,Empty,HourlyChart,Icon,Input,Notice,Pagination,Select,Spin,Table,UsagePie,type HourlyReading} from './ui'
import {request,type Session} from './client'
import {consoleZone, defaultConsoleZone, relativeConsoleDate, zonedClock, zonedStamp, type ConsoleTimeZone} from './console-time'
import wave from '../.generated/wave.svg?raw'
import './dashboard.css'
import {SessionPerformance} from './performance'
import type {ApiResponse} from './api-contract'

type Dashboard=ApiResponse<'/api/me/dashboard'>
type Row=Dashboard['rows'][number]
const number=new Intl.NumberFormat('zh-CN')
const compact=new Intl.NumberFormat('en-US',{notation:'compact',maximumFractionDigits:1})
const decimal=new Intl.NumberFormat('en-US',{maximumFractionDigits:1})
const channels={browser:'浏览器',sdk:'SDK'}
const intervals=[{value:0,label:'关闭'},{value:30,label:'30 秒'},{value:60,label:'1 分钟'},
  {value:300,label:'5 分钟'},{value:900,label:'15 分钟'},{value:1800,label:'30 分钟'},{value:3600,label:'1 小时'}]
const descriptions={
  sessions:['会话数','会话按连接开始时间计入所选范围。进行中表示网关连接租约有效。已完成表示已有结束记录，包含失败和取消。'],
  turns:['对话轮数','同一会话中，关联同一次用户输入的响应合计一轮。按已记录的输入时间归属小时，历史记录缺少输入时间时使用该轮首个关联响应的时间。'],
  token:['Token 用量','总量合计已上报的输入和输出。K、M、B 分别表示千、百万和十亿。音频尚无独立计数。'],
  duration:['通话时长','累计所选范围内已有结束记录的会话时长。'],
  ttfa:['平均首音延迟','统计已完成且已采集首音的响应样本。'],
  success:['连接成功率','已就绪连接占可判定结果连接的比例。'],
  usage:['用量分布','按浏览器与 SDK 的连接次数统计。点击图例可以固定对应来源的数量和占比。'],
}
type Help=keyof typeof descriptions

const count=(value:number|null|undefined)=>value==null?'—':number.format(value)
const appName=(row:Row)=>row.app_name||row.app_id
const duration=(n:number|null)=>n===null?'—':Math.floor(n/3600)+':'+String(Math.floor(n/60)%60).padStart(2,'0')+':'+String(n%60).padStart(2,'0')
function tokenCount(value:number|null){
  if(value===null||value<1000)return count(value)
  if(value>=1e9)return `${decimal.format(value/1e9)} B`
  return compact.formatToParts(value).map(part=>part.type==='compact'?' '+part.value:part.value).join('')
}
function initialInterval(key:string){
  try {
    const saved=localStorage.getItem(key)
    const interval=saved===null?30:Number(saved)
    return intervals.some(item=>item.value===interval)?interval:30
  } catch { return 30 }
}
function badge(row:Row){
  if(row.status==='open')return <span className={'state '+(row.active?'active':'')}>{row.active?'进行中':'状态未知'}</span>
  return <span className={'state '+(row.status==='failed'?'pending':'dashboardCompleted')}>{row.status==='failed'?'失败':'已完成'}</span>
}
function DashboardTrends({hours,zone}:{hours:Dashboard['hours'];zone:ConsoleTimeZone}){
  const [reading,setReading]=useState<HourlyReading|null>(null)
  const completed=useMemo(()=>hours.map(hour=>({hour:hour.hour,value:hour.completed_sessions??null})),[hours])
  const turns=useMemo(()=>hours.map(hour=>({hour:hour.hour,value:hour.turns??null})),[hours])
  return <div className="dashboardPair">
    <HourlyChart title="每小时会话数" note="按连接开始小时" zone={zone} series="completed" points={completed} reading={reading} onReadingChange={setReading}/>
    <HourlyChart title="每小时对话轮数" zone={zone} series="turns" points={turns} reading={reading} onReadingChange={setReading}/>
  </div>
}

export default function DashboardPanel({session}:{session:Session}){
  const admin=session.user.role==='admin'
  const zone=session.time_zone??defaultConsoleZone
  const zoneLabel=consoleZone(zone).label
  const [app,setApp]=useState('')
  const [period,setPeriod]=useState('1')
  const [start,setStart]=useState(relativeConsoleDate(zone))
  const [end,setEnd]=useState(relativeConsoleDate(zone))
  const [page,setPage]=useState(1)
  const [q,setQuery]=useState('')
  const [opened,setOpened]=useState<Row>()
  const [help,setHelp]=useState<Help>()
  const trigger=useRef<HTMLElement|null>(null)
  const refreshKey=`od-dashboard-refresh:${session.user.id}`
  const [interval,setInterval]=useState(()=>initialInterval(refreshKey))
  const today=relativeConsoleDate(zone)
  const lower=period==='custom'?start:relativeConsoleDate(zone,Number(period)-1)
  const upper=period==='custom'?end:today
  const valid=Boolean(lower&&upper&&lower<=upper&&upper<=today&&Date.parse(upper)-Date.parse(lower)<=30*86400000)
  const params=new URLSearchParams({start:lower,end:upper,page:String(page)})
  if(app)params.set('app_id',app)
  if(q.trim())params.set('q',q.trim())
  const query=useQuery({queryKey:['dashboard',session.user.id,session.user.role,zone,params.toString()],
    queryFn:()=>request<Dashboard>('/api/me/dashboard?'+params),enabled:valid,
    refetchInterval:interval>0?interval*1000:false,refetchOnWindowFocus:false,refetchOnReconnect:false})
  const data=query.data
  const detail=opened&&(data?.rows.find(row=>row.id===opened.id)??opened)
  const active=data?.active_sessions, completed=data?.completed_sessions
  const unknown=active==null||completed==null?0:Math.max(0,(data?.sessions??0)-active-completed)
  const tokenInput=data?.input_tokens??null, tokenOutput=data?.output_tokens??null
  const tokenTotal=tokenInput===null&&tokenOutput===null?null:(tokenInput??0)+(tokenOutput??0)
  const tokenItems=[['总量',tokenTotal],['输入',tokenInput],['输出',tokenOutput],['音频',null]] as const
  const platformHistory=data?.session_history_scope==='issuer'
  const clear=()=>{setApp('');setPeriod('1');setStart(today);setEnd(today);setPage(1);setQuery('')}
  const action=(row:Row)=><Button type="link" icon={<Icon name="ChevronRight" size={16}/>} onClick={event=>{trigger.current=event.currentTarget;setOpened(row)}}>详情</Button>
  const info=(key:Help)=><Button type="text" size="small" icon={<Icon name="Info" size={16}/>} aria-label={`${descriptions[key][0]}口径`} onClick={()=>setHelp(key)}/>
  const changeInterval=(value:number)=>{
    setInterval(value)
    try {localStorage.setItem(refreshKey,String(value))} catch { /* Storage is optional. */ }
  }

  return <>
    <div className="title"><div><h1>仪表盘</h1><small>平台汇总 · 当前身份域</small></div><div className="tools"><Button href="/apps/create" icon={<Icon name="Plus"/>}>创建应用</Button><Button type="primary" href="/playground" icon={<Icon name="Mic"/>}>在线调试</Button></div></div>
    <div className="title dashboardFilters"><h2>会话与用量</h2><div className="filters">
      <Select aria-label="筛选平台用量应用" value={app} options={[{value:'',label:'平台 · 全部应用'},...(data?.platform_apps??[]).map(a=>({value:a.id,label:a.name})),...(app&&!(data?.platform_apps??[]).some(a=>a.id===app)?[{value:app,label:'已选应用不可用'}]:[])]} onChange={setApp}/>
      <Select aria-label="时间范围" value={period} options={[{value:'1',label:'今天'},{value:'7',label:'近 7 天'},{value:'30',label:'近 30 天'},{value:'custom',label:'自定义日期'}]} onChange={value=>{setPeriod(value);setPage(1)}}/>
      <Button type="link" onClick={clear}>重置</Button>
      <div className="dashboardRefresh"><Button aria-label="刷新仪表盘" icon={<Icon name="RotateCcw" size={16}/>} disabled={!valid} loading={query.isFetching} onClick={()=>void query.refetch()}>刷新</Button>
      <Select aria-label="自动刷新频率" value={interval} options={intervals} onChange={changeInterval}/></div>
    </div></div>
    {period==='custom'&&<div className="filters dashboardDates"><label>开始日期<Input type="date" value={start} max={today} onChange={e=>{setStart(e.target.value);setPage(1)}}/></label><label>结束日期<Input type="date" value={end} max={today} onChange={e=>{setEnd(e.target.value);setPage(1)}}/></label></div>}
    <div className="title dashboardFreshness"><small>统计时区 <b>{zoneLabel}</b></small><small role="status">{query.isFetching?'刷新中…':query.dataUpdatedAt?`${query.isRefetchError?'最近成功更新':'最近更新'} ${zonedClock(query.dataUpdatedAt,zone)}`:''}</small></div>
    {!valid?<Alert type="warning" message="请选择有效日期，范围不超过 31 天且不得晚于今天。"/>:query.isPending?<Spin/>:!data?<Alert type="error" message="无法读取仪表盘数据" action={<Button onClick={()=>void query.refetch()}>重试</Button>}/>:<>
      {query.isRefetchError&&<Alert type="warning" message="刷新失败，仍显示上次成功采样。"/>}
      {!admin&&!data.apps.length?<section className="panel appOnboarding"><div><h2>开始第一次通话</h2><p>创建应用后即可在 Playground 测试语音和文本对话。</p><Button type="primary" href="/apps/create" icon={<Icon name="Plus"/>}>创建应用</Button></div><div className="appOnboardingWave" aria-hidden="true" dangerouslySetInnerHTML={{__html:wave}}/></section>:null}
      {!Array.isArray(data.platform_apps)?<Alert type="warning" message="当前 Console API 版本不支持平台汇总，请同步更新 Console API 和 Web。"/>:<>
        <div className="dashboardStats" aria-label="平台核心指标">
          <section className="panel dashboardKpi" aria-label="会话数">
            <div className="dashboardMetricTitle"><small>会话数</small>{info('sessions')}</div><strong className="dashboardNumber">{count(data.sessions)}</strong>
            <dl className="dashboardSessionSplit"><div><dt>进行中</dt><dd className="dashboardActive">{count(active)}</dd></div>
              <div><dt>已完成</dt><dd className="dashboardCompleted">{count(completed)}</dd></div>{unknown>0&&<div><dt>状态未知</dt><dd>{count(unknown)}</dd></div>}</dl>
          </section>
          <section className="panel dashboardKpi" aria-label="对话轮数"><div className="dashboardMetricTitle"><small>对话轮数</small>{info('turns')}</div><strong className="dashboardNumber">{count(data.turns)} <small>轮</small></strong></section>
          <section className="panel dashboardKpi dashboardTokens" aria-label="Token 用量"><div className="dashboardMetricTitle"><small>Token 用量</small>{info('token')}</div>
            <dl>{tokenItems.map(([label,value])=><div key={label}><dt>{label}</dt><dd className="dashboardNumber" title={count(value)} aria-label={value===null?`${label} Token 暂无计数`:`${count(value)} Token`}>{tokenCount(value)}</dd></div>)}</dl>
          </section>
          <section className="panel dashboardKpi dashboardUsage" aria-label="用量分布">
            <div className="dashboardMetricTitle"><small>用量分布</small>{info('usage')}</div>
            <UsagePie compact browser={data.browser_sessions} sdk={data.sdk_sessions}/>
          </section>
        </div>
        <div className="dashboardMiniStats" aria-label="通话表现">
          {([
            ['duration',count(Math.round(data.closed_duration_seconds/60)),'分钟'],
            ['ttfa',count(data.avg_ttfa_ms),'ms'],
            ['success',data.measured_attempts?count(Math.round(100*(data.ready_sessions??0)/data.measured_attempts)):'—','%'],
          ] as const).map(([key,value,unit])=><section className="panel dashboardKpi" key={key}><div className="dashboardMetricTitle"><small>{descriptions[key][0]}</small>{info(key)}</div><strong className="dashboardNumber">{value} {value!=='—'&&<small>{unit}</small>}</strong></section>)}
        </div>
        <DashboardTrends key={`${app}:${zone}:${lower}:${upper}`} hours={data.hours} zone={zone}/>
          </>}
      <section className="panel dashboardRecords" aria-labelledby="dashboard-records-title"><div className="title"><h2 id="dashboard-records-title">{platformHistory||admin?'会话记录':'我的应用会话'}</h2><div className="filters"><Input allowClear prefix={<Icon name="Search"/>} placeholder="搜索会话 ID 或应用"
        aria-label="搜索会话 ID 或应用" value={q} maxLength={100} onChange={event=>{setQuery(event.target.value);setPage(1)}}/></div></div>
        {!platformHistory&&<Notice>当前 Console API 版本未提供平台会话记录，请同步更新 Console API 和 Web。</Notice>}
        {!data.rows.length?<Empty description="没有匹配的会话"/>:<>
          <div className="wide"><Table<Row> flat rowKey="id" dataSource={data.rows} pagination={false} columns={[
            {title:'会话 ID',render:(_,r)=><code title={r.id}>{r.id.slice(0,12)}…{r.id.slice(-6)}</code>},
            {title:'应用',render:(_,r)=>appName(r)},
            {title:'用户',render:(_,r)=>r.user_username??'—'},
            {title:'状态',render:(_,r)=>badge(r)},
            {title:'开始时间',render:(_,r)=>zonedStamp(r.started_at,zone)},
            {title:'结束时间',render:(_,r)=>zonedStamp(r.ended_at,zone)},
            {title:'操作',render:(_,r)=>action(r)},
          ]}/></div>
          <div className="narrow">{data.rows.map(r=><article key={r.id}><code title={r.id}>{r.id.slice(0,12)}…{r.id.slice(-6)}</code>
            <dl className="dashboardRecordFacts">
              <div><dt>应用</dt><dd>{appName(r)}</dd></div><div><dt>用户</dt><dd>{r.user_username??'—'}</dd></div>
              <div><dt>状态</dt><dd>{badge(r)}</dd></div><div><dt>开始时间</dt><dd>{zonedStamp(r.started_at,zone)}</dd></div>
              <div><dt>结束时间</dt><dd>{zonedStamp(r.ended_at,zone)}</dd></div><div className="dashboardRecordAction">{action(r)}</div>
            </dl></article>)}</div>
        </>}
        <div className="title"><small>共 {data.total} 条</small><Pagination simple current={page} total={data.total} pageSize={10} hideOnSinglePage showSizeChanger={false} onChange={setPage}/></div>
      </section>
    </>}
    <Dialog open={!!help} title={help?descriptions[help][0]:''} footer={null} onCancel={()=>setHelp(undefined)}>
      {help&&<p>{descriptions[help][1]}</p>}
      {help==='token'&&<dl>{tokenItems.map(([label,value])=><div key={label}><dt>{label}</dt><dd>{count(value)}</dd></div>)}</dl>}
    </Dialog>
    <Drawer title="会话详情" open={!!detail} returnFocus={trigger} onClose={()=>setOpened(undefined)}>{detail&&<div className="userDetail"><code>{detail.id}</code><dl>
      <dt>应用</dt><dd>{appName(detail)}</dd><dt>状态</dt><dd>{badge(detail)}</dd><dt>接入方式</dt><dd>{channels[detail.source]}</dd><dt>用户</dt><dd>{detail.user_username??'—'}</dd><dt>时区</dt><dd>{zoneLabel}</dd>
      <dt>开始时间</dt><dd>{zonedStamp(detail.started_at,zone)}</dd><dt>结束时间</dt><dd>{zonedStamp(detail.ended_at,zone)}</dd><dt>时长</dt><dd>{duration(detail.duration_seconds)}</dd></dl>
      {!detail.ended_at&&!detail.active&&<Notice>这条会话没有结束记录，也没有有效的网关连接租约。</Notice>}
      <SessionPerformance key={detail.id} sessionId={detail.id}/><Button href={'/sessions/'+encodeURIComponent(detail.id)}>打开详情页</Button>{(detail.owned||platformHistory)&&detail.app_name&&<Button href={'/apps/'+encodeURIComponent(detail.app_id)+'/logs'}>查看应用日志</Button>}
    </div>}</Drawer>
  </>
}
