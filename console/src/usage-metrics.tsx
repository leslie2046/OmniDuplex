import {useId,useMemo,useState} from 'react'
import {Button,Dialog,HourlyChart,Icon,UsagePie,type HourlyReading} from './ui'
import type {ConsoleTimeZone} from './console-time'
import type {Schema} from './api-contract'
import './dashboard.css'

type Usage=Omit<Schema['AppMonitor'],'app_id'>
type Comparison=NonNullable<Schema['DashboardView']['comparison']>
const comparisonNumber=new Intl.NumberFormat('zh-CN',{minimumFractionDigits:1,maximumFractionDigits:1})
function ComparisonChange({value,kind='volume',id}:{id?:string;value?:number|null;kind?:'volume'|'latency'|'success'}){
  if(value==null||!Number.isFinite(value))return null
  const direction=value>0?'up':value<0?'down':'flat'
  const tone=direction==='flat'||kind==='volume'?'neutral':((kind==='latency'?value<0:value>0)?'positive':'negative')
  const magnitude=Math.abs(value)
  const amount=(value>0?'+':value<0?'−':'')+(magnitude>0&&magnitude<.05?'<0.1':comparisonNumber.format(magnitude))
  const label=amount+(kind==='success'?' 个百分点':'%')
  return <span id={id} className="dashboardComparison" data-direction={direction} data-tone={tone}>
    {direction!=='flat'&&<Icon name={direction==='up'?'TrendingUp':'TrendingDown'} size={16}/>}<span>{label}</span>
  </span>
}
const descriptions={
  sessions:['会话数','会话按连接开始时间计入所选范围。进行中表示网关连接租约有效。已完成表示已有结束记录，包含失败和取消。'],
  turns:['对话轮数','同一会话中，关联同一次用户输入的响应合计一轮。按已记录的输入时间归属小时，历史记录缺少输入时间时使用该轮首个关联响应的时间。'],
  token:['Token 用量','总量合计已上报的输入和输出。K、M、B 分别表示千、百万和十亿。音频尚无独立计数。'],
  duration:['通话时长','累计所选范围内已有结束记录的会话时长。'],
  ttfa:['平均首音延迟','按轮次完成时间统计每个已完成轮次的最早有效首音（网关收到 ASR 最终转写或文字提交，到收到首音频包）；缺测不计。'],
  success:['连接成功率','已就绪连接占可判定结果连接的比例。'],
  users:['活跃用户数','按所选范围内的连接开始时间统计。Console 账号去重，SDK user_id 在各应用内去重；未传或传 defaultUser 时每个应用计一个默认用户组。不同渠道不会自动合并，不代表独立自然人数。'],
  usage:['用量分布','按浏览器与 SDK 的连接次数统计。点击图例可以固定对应来源的数量和占比。'],
}
type Help=keyof typeof descriptions

const count=(value:number|null|undefined)=>value==null?'—':number.format(value)
const number=new Intl.NumberFormat('zh-CN')
const compact=new Intl.NumberFormat('en-US',{notation:'compact',maximumFractionDigits:1})
const decimal=new Intl.NumberFormat('en-US',{maximumFractionDigits:1})
function tokenCount(value:number|null){
  if(value===null||value<1000)return {number:count(value)}
  if(value>=1e9)return {number:decimal.format(value/1e9),unit:'B'}
  const parts=compact.formatToParts(value)
  return {number:parts.filter(part=>part.type!=='compact').map(part=>part.value).join(''),
    unit:parts.find(part=>part.type==='compact')?.value}
}
function DashboardTrends({hours,zone,monitor}:{hours:Usage['hours'];zone:ConsoleTimeZone;monitor:boolean}){
  const [reading,setReading]=useState<HourlyReading|null>(null)
  const sessions=useMemo(()=>hours.map(hour=>({hour:hour.hour,value:monitor?hour.sessions:hour.completed_sessions??null})),[hours,monitor])
  const turns=useMemo(()=>hours.map(hour=>({hour:hour.hour,value:hour.turns??null})),[hours])
  return <div className="dashboardPair">
    <HourlyChart title="每小时会话数" note="按连接开始小时" zone={zone} series={monitor?'sessions':'completed'} points={sessions} reading={reading} onReadingChange={setReading}/>
    <HourlyChart title="每小时对话轮数" zone={zone} series="turns" points={turns} reading={reading} onReadingChange={setReading}/>
  </div>
}


export function UsageMetrics({data,zone,monitor=false,comparison}:{data:Usage;zone:ConsoleTimeZone;monitor?:boolean;comparison?:Comparison|null}){
  const change=monitor?null:comparison
  const tokenComparisonId=useId()
  const [help,setHelp]=useState<Help>()
  const active=data?.active_sessions, completed=data?.completed_sessions
  const unknown=active==null||completed==null?0:Math.max(0,(data?.sessions??0)-active-completed)
  const tokenInput=data?.input_tokens??null, tokenOutput=data?.output_tokens??null
  const tokenTotal=tokenInput===null&&tokenOutput===null?null:(tokenInput??0)+(tokenOutput??0)
  const tokenDelta=(tokenTotal??0)>0&&change?.total_tokens!=null&&Number.isFinite(change.total_tokens)?change.total_tokens:null
  const tokenItems=[['总量',tokenTotal],['输入',tokenInput],['输出',tokenOutput],['音频',null]] as const
  const info=(key:Help)=><Button type="text" size="small" icon={<Icon name="Info" size={16}/>} aria-label={`${descriptions[key][0]}口径`} onClick={()=>setHelp(key)}/>
  const sessions=<section className="panel dashboardKpi" aria-label="会话数">
            <div className="dashboardMetricTitle"><small>会话数</small>{info('sessions')}</div><strong className="dashboardNumber">{count(data.sessions)}{change&&data.sessions>0&&<ComparisonChange value={change.sessions}/>}</strong>
            <dl className="dashboardSessionSplit"><div><dt>进行中</dt><dd className="dashboardActive">{count(active)}</dd></div>
              <div><dt>已完成</dt><dd className="dashboardCompleted">{count(completed)}</dd></div>{unknown>0&&<div><dt>状态未知</dt><dd>{count(unknown)}</dd></div>}</dl>
          </section>
  const turns=<section className="panel dashboardKpi" aria-label="对话轮数"><div className="dashboardMetricTitle"><small>对话轮数</small>{info('turns')}</div><strong className="dashboardNumber">{count(data.turns)} <small>轮</small>{change&&data.turns>0&&<ComparisonChange value={change.turns}/>}</strong></section>
  const tokens=<section className="panel dashboardKpi dashboardTokens" aria-label="Token 用量"><div className="dashboardMetricTitle"><small>Token 用量</small>{info('token')}{tokenDelta!=null&&<ComparisonChange value={tokenDelta} id={tokenComparisonId}/>}</div>
            <dl>{tokenItems.map(([label,value])=>{
              const display=tokenCount(value)
              return <div key={label}><dt>{label}</dt><dd className="dashboardNumber" title={count(value)} aria-describedby={label==='总量'&&tokenDelta!=null?tokenComparisonId:undefined} aria-label={value===null?`${label} Token 暂无计数`:`${count(value)} Token`}>
                {display.number}{display.unit&&<> <small>{display.unit}</small></>}
              </dd></div>
            })}</dl>
          </section>
  const usage=<section className="panel dashboardKpi dashboardUsage" aria-label="用量分布">
            <div className="dashboardMetricTitle"><small>用量分布</small>{info('usage')}</div>
            <UsagePie compact browser={data.browser_sessions} sdk={data.sdk_sessions}/>
          </section>
  const metric=(key:Help,value:string,unit:string,delta?:number|null,kind?:'latency'|'success')=><section className="panel dashboardKpi" aria-label={descriptions[key][0]}>
    <div className="dashboardMetricTitle"><small>{descriptions[key][0]}</small>{info(key)}</div>
    <strong className="dashboardNumber">{value} {value!=='—'&&<small>{unit}</small>}{change&&value!=='—'&&value!=='0'&&<ComparisonChange value={delta} kind={kind}/>}</strong>
  </section>
  const duration=metric('duration',count(Math.round(data.closed_duration_seconds/60)),'分钟',change?.duration)
  const users=metric('users',count(data.active_users),data.sdk_default_groups?'':'人',change?.active_users)
  const latency=metric('ttfa',count(data.avg_ttfa_ms),'ms',change?.avg_ttfa_ms,'latency')
  const success=metric('success',data.measured_attempts?count(Math.round(100*(data.ready_sessions??0)/data.measured_attempts)):'—','%',change?.connection_success_pp,'success')
  return <>
    {monitor?<><div className="dashboardMiniStats" aria-label="应用核心指标">{duration}{sessions}{turns}{users}</div>
      <div className="monitorPerformance">{tokens}{latency}{success}</div></>:<>
      <div className="dashboardStats" aria-label="平台核心指标">{sessions}{turns}{tokens}{usage}</div>
      <div className="dashboardMiniStats" aria-label="通话表现">{duration}{latency}{success}{users}</div></>}
    <DashboardTrends hours={data.hours} zone={zone} monitor={monitor}/>
    <Dialog open={!!help} title={help?descriptions[help][0]:''} footer={null} onCancel={()=>setHelp(undefined)}>
      {help&&<p>{descriptions[help][1]}</p>}
      {help==='token'&&<dl>{tokenItems.map(([label,value])=><div key={label}><dt>{label}</dt><dd>{count(value)}</dd></div>)}</dl>}
    </Dialog>
  </>
}
